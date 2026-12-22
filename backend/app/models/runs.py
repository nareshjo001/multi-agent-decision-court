"""Local single-worker court storage. All changes to a terminal result commit together."""
import asyncio
import json
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import LOCAL_OWNER, local_cases, require_case
from app.config import settings
from app.models import database
from app.models.db_models import AuditLogDB, CaseDB, CourtRunDB, VerdictDB
from app.schemas.entities import DecisionCase, generate_id
from app.services.provider_scope import require_scope

# Also serialize short claims on SQLite's shared in-memory connection in tests.
_claim_lock = asyncio.Lock()


def runs(case_id):
    return select(CourtRunDB).where(
        CourtRunDB.case_id == case_id, CourtRunDB.owner_id == LOCAL_OWNER
    ).order_by(CourtRunDB.id.desc())


SUMMARY_FIELDS = (
    "case_id", "run_id", "version", "status", "started_at", "finished_at",
    "cause", "verdict_id", "snapshot_version",
)


def summary(run):
    return {field: getattr(run, field) for field in SUMMARY_FIELDS}


def audit(run, event, **details):
    return AuditLogDB(case_id=run.case_id, event_type=event, actor=LOCAL_OWNER,
                      details=json.dumps(dict(run_id=run.run_id, version=run.version, **details)))


async def claim(db: AsyncSession, case_id: str, key: str | None):
    async with _claim_lock:
        case = await require_case(db, case_id)
        if case.state == "ANALYZING":
            raise HTTPException(409, "A trial is already active.")
        require_scope(DecisionCase.model_validate_json(case.data_json))
        run = CourtRunDB(
            case_id=case_id, version=case.version, owner_id=LOCAL_OWNER,
            run_id=generate_id("RUN"), request_key=key, status="RUNNING",
            input_json=case.data_json, config_json=settings.model_dump_json(include={
                "LLM_PROVIDER", "LLM_MODEL", "FALLBACK_LLM_MODEL", "LLM_TIMEOUT_SECONDS",
                "MAX_DEBATE_ROUNDS", "MAX_PARALLEL_CHECKS", "TEMPERATURE", "LLM_MAX_RETRIES", "APP_VERSION",
                "LLM_ALLOW_FALLBACK", "LLM_CONTEXT_TOKENS", "LLM_OUTPUT_TOKENS",
                "LLM_RUN_TOKEN_LIMIT", "LLM_RUN_COST_LIMIT_USD", "LLM_USD_PER_MILLION_TOKENS",
            }),
        )
        changed = await db.execute(
            update(CaseDB).where(CaseDB.case_id == case_id, CaseDB.version == case.version,
                                 CaseDB.state != "ANALYZING").values(state="ANALYZING")
        )
        if not changed.rowcount:
            raise HTTPException(409, "Case changed or trial already active.")
        db.add_all([run, audit(run, "TRIAL_STARTED")])
        try:
            await db.commit()
        except IntegrityError as exc:
            await db.rollback()
            raise HTTPException(409, "Start request already recorded.") from exc
        return run


async def complete(db, run, result):
    verdict = result.verdict
    db.add(VerdictDB(
        verdict_id=verdict.verdict_id, case_id=run.case_id, version=run.version,
        verdict=verdict.verdict.value, confidence=verdict.confidence,
        correctness_status=verdict.decision_correctness.status.value,
        justification_status=verdict.decision_justification.status.value,
        summary_rationale=verdict.summary_verdict_rationale, verdict_json=verdict.model_dump_json(),
    ))
    await db.flush()
    run.verdict_id = verdict.verdict_id
    run.status = "COMPLETED"
    run.finished_at = datetime.now(timezone.utc)
    run.snapshot_json = result.model_dump_json()
    await db.execute(update(CaseDB).where(CaseDB.case_id == run.case_id).values(state="VERDICT_READY"))
    db.add(audit(run, "VERDICT_DELIVERED", verdict_id=run.verdict_id, verdict=verdict.verdict.value,
                 confidence=verdict.confidence, duration=result.duration_seconds))
    await db.commit()


async def stop(db, run, status, cause, snapshot):
    if run.status != "RUNNING":
        return
    run.status = status
    run.finished_at = datetime.now(timezone.utc)
    run.cause = cause
    run.snapshot_json = json.dumps(snapshot)
    await db.execute(update(CaseDB).where(CaseDB.case_id == run.case_id).values(state=status))
    db.add(audit(run, "TRIAL_" + status, cause=cause))


async def recover_abandoned():
    # Only startup of the sole local worker may declare an old attempt abandoned.
    async with database.async_session() as db:
        owned = local_cases().with_only_columns(CaseDB.case_id)
        abandoned = await db.scalars(select(CourtRunDB).where(
            CourtRunDB.case_id.in_(owned), CourtRunDB.owner_id == LOCAL_OWNER,
            CourtRunDB.status == "RUNNING",
        ))
        for run in abandoned.all():
            await stop(db, run, "FAILED", "Worker restarted during the trial.",
                       json.loads(run.snapshot_json))
        # Older builds could leave a case analyzing without any attempt row.
        for case in (await db.scalars(local_cases().where(CaseDB.state == "ANALYZING"))).all():
            case.state = "FAILED"
            db.add(AuditLogDB(case_id=case.case_id, event_type="TRIAL_FAILED",
                              details=json.dumps({"cause": "Interrupted legacy trial"})))
        await db.commit()


async def current_result(db, case):
    """Never substitute a previous success for a newer trial, failure or edit."""
    run = await db.scalar(runs(case.case_id).limit(1))
    if case.state in ("VERDICT_READY", "CLOSED", "HUMAN_REVIEW"):
        if run and run.version == case.version and run.status == "COMPLETED":
            return run, json.loads(run.snapshot_json)
        if not run:
            old = await db.scalar(select(VerdictDB).where(
                VerdictDB.case_id == case.case_id, VerdictDB.version == case.version,
            ).order_by(VerdictDB.created_at.desc(), VerdictDB.verdict_id.desc()).limit(1))
            if old:
                return None, {"verdict": json.loads(old.verdict_json), "verdict_id": old.verdict_id,
                              "historical_details": "Run details unavailable for this legacy verdict."}
    raise HTTPException(404, "No completed verdict for the current trial.")
