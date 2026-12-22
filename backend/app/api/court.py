"""Court proceedings and durable attempt reads for the local demo."""
import asyncio
import json
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.api.auth import require_case
from app.config import DEMO_ORIGINS
from app.models import database, runs
from app.models.database import get_db
from app.models.db_models import CaseDB, CourtRunDB, VerdictDB, HumanReviewDB, AuditLogDB
from app.schemas.entities import DecisionCase, generate_id
from app.schemas.enums import CaseState, HumanReviewAction
from app.schemas.court import Verdict
from app.orchestration.court_orchestrator import CourtOrchestrator, CourtEvent, IncompleteCourt
from app.services.provider_scope import for_review
from app.agents.sensitivity_engine import SensitivityEngine

router = APIRouter(prefix="/api/cases", tags=["Court"])

# Active WebSocket connections per case
_connections: Dict[str, List[WebSocket]] = {}


class HumanReviewRequest(BaseModel):
    verdict_id: Optional[str] = None
    reviewer_id: str = "human_evaluator"
    action: HumanReviewAction = HumanReviewAction.ACCEPT
    notes: str
    override_reason: Optional[str] = None


class WhatIfRequest(BaseModel):
    condition: str
    variable_changed: Optional[str] = None


async def broadcast_event(case_id: str, event: CourtEvent):
    if case_id in _connections:
        dead_sockets = []
        payload = event.model_dump(mode="json")
        for ws in list(_connections[case_id]):
            try:
                await asyncio.wait_for(ws.send_json(payload), timeout=2)
            except Exception:
                dead_sockets.append(ws)
        for ws in dead_sockets:
            if ws in _connections.get(case_id, []):
                _connections[case_id].remove(ws)


@router.websocket("/{case_id}/ws")
async def court_websocket(websocket: WebSocket, case_id: str):
    if websocket.headers.get("origin") not in DEMO_ORIGINS:
        await websocket.close(code=1008)
        return
    async with database.async_session() as db:
        try:
            await require_case(db, case_id)
        except HTTPException:
            await websocket.close(code=1008)
            return
    await websocket.accept()
    if case_id not in _connections:
        _connections[case_id] = []
    _connections[case_id].append(websocket)
    try:
        while True:
            # Keep socket alive and receive any client messages
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        connections = _connections.get(case_id, [])
        if websocket in connections:
            connections.remove(websocket)
        if not connections:
            _connections.pop(case_id, None)


@router.post("/{case_id}/court/start")
async def start_court_session(
    case_id: str, db: AsyncSession = Depends(get_db),
    idempotency_key: str | None = Header(None, min_length=1, max_length=128),
):
    run = await runs.claim(db, case_id, idempotency_key)
    run_id = run.run_id
    events = []
    pending = []

    def on_event(event: CourtEvent):
        event.run_id = run_id
        if event.phase != "VERDICT_READY":
            events.append(event)
            pending.append(asyncio.create_task(broadcast_event(case_id, event)))

    saving = False
    orchestrator = None
    try:
        decision = DecisionCase.model_validate_json(run.input_json)
        decision, provider = for_review(decision)
        orchestrator = CourtOrchestrator(provider=provider, event_callback=on_event)
        result = await orchestrator.execute_court_session(decision, run_id=run_id)
        await asyncio.gather(*pending)
        saving = True
        await runs.complete(db, run, result)
    except (Exception, asyncio.CancelledError) as exc:
        await db.rollback()
        failed = await db.scalar(runs.runs(case_id).where(CourtRunDB.run_id == run_id))
        findings = []
        if isinstance(exc, asyncio.CancelledError):
            state, cause = "CANCELLED", "Trial cancelled."
        elif isinstance(exc, IncompleteCourt):
            state, cause = "INCOMPLETE", str(exc)
            findings = [f.model_dump(mode="json") for f in exc.findings]
        else:
            phase = events[-1].phase if events else "START"
            cause = "Result save failed." if saving else f"{phase} failed ({type(exc).__name__})."
            state = "FAILED"
        terminal = CourtEvent(case_id=case_id, run_id=run_id, phase=state, message=cause)
        review = exc.review if isinstance(exc, IncompleteCourt) else None
        if not review and orchestrator and not saving and orchestrator.review:
            partial = orchestrator.review
            if (partial.rows or partial.calls) and not partial.graph.get_node("REC-" + run_id):
                partial.errors.append(cause)
                review = partial
                findings = [f.model_dump(mode="json") for f in partial.findings]
        await runs.stop(db, failed, state, cause, {
            "graph_data": review.graph.to_data().model_dump(mode="json") if review else None,
            "review": review.state() if review else None,
            "events": [e.model_dump(mode="json") for e in [*events, terminal]],
            "findings": findings,
        })
        await db.commit()
        await broadcast_event(case_id, terminal)
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise HTTPException(503, f"{cause} Retry as a new trial.") from exc

    await broadcast_event(case_id, result.events[-1])
    return {**runs.summary(run), "state": result.state, "verdict": result.verdict,
            "report": result.report, "graph": result.graph_data,
            "findings_count": len(result.findings), "duration_seconds": result.duration_seconds}


@router.get("/{case_id}/runs")
async def list_runs(case_id: str, db: AsyncSession = Depends(get_db)):
    await require_case(db, case_id)
    columns = [getattr(CourtRunDB, key) for key in runs.SUMMARY_FIELDS]
    records = (await db.scalars(runs.runs(case_id).options(load_only(*columns)))).all()
    # Descending insertion sequence breaks timestamp ties. At most one trial can run.
    latest = next((r.run_id for r in records if r.status == "COMPLETED"), None)
    legacy = (await db.scalars(select(VerdictDB).where(
        VerdictDB.case_id == case_id,
        ~VerdictDB.verdict_id.in_(select(CourtRunDB.verdict_id).where(CourtRunDB.verdict_id.is_not(None))),
    ).order_by(VerdictDB.created_at.desc(), VerdictDB.verdict_id.desc()))).all()
    return {"runs": [runs.summary(r) for r in records], "latest_completed_run_id": latest,
            "legacy_verdicts": [{"verdict_id": v.verdict_id, "version": v.version,
                                 "verdict": json.loads(v.verdict_json),
                                 "historical_details": "Run details unavailable."} for v in legacy]}


@router.get("/{case_id}/runs/{run_id}")
async def get_run(case_id: str, run_id: str, db: AsyncSession = Depends(get_db)):
    await require_case(db, case_id)
    run = await db.scalar(runs.runs(case_id).where(CourtRunDB.run_id == run_id))
    if not run:
        raise HTTPException(404, "Run not found.")
    return {**runs.summary(run), "input": json.loads(run.input_json),
            "configuration": json.loads(run.config_json), "snapshot": json.loads(run.snapshot_json)}


@router.get("/{case_id}/findings")
async def get_findings(case_id: str, db: AsyncSession = Depends(get_db)):
    case = await require_case(db, case_id)
    run = await db.scalar(runs.runs(case_id).limit(1))
    if run and run.version != case.version:
        run = None
    data = json.loads(run.snapshot_json) if run else {}
    return {"case_id": case_id, "run_id": run.run_id if run else None,
            "graph": data.get("graph_data") if data.get("review") else None,
            "review": data.get("review"),
            "events": data.get("events", []), "cause": run.cause if run else None,
            "historical_details": None if run else "No saved run details for this version.",
            **{key: data.get(key, []) for key in ("findings", "arguments", "cross_examinations")}}


@router.get("/{case_id}/verdict")
async def get_verdict(case_id: str, db: AsyncSession = Depends(get_db)):
    case = await require_case(db, case_id)
    run, data = await runs.current_result(db, case)
    return {"case_id": case_id, "run_id": run.run_id if run else None,
            "verdict_id": run.verdict_id if run else data["verdict_id"],
            "graph": data.get("graph_data"), "report": data.get("report"),
            "verdict": data["verdict"], "historical_details": data.get("historical_details")}


@router.post("/{case_id}/review")
async def submit_human_review(case_id: str, req: HumanReviewRequest, db: AsyncSession = Depends(get_db)):
    case = await require_case(db, case_id)
    state = CaseState.CLOSED if req.action == HumanReviewAction.ACCEPT else CaseState.HUMAN_REVIEW
    changed = await db.execute(update(CaseDB).where(
        CaseDB.case_id == case_id, CaseDB.version == case.version,
        CaseDB.state.in_(("VERDICT_READY", "CLOSED", "HUMAN_REVIEW")),
    ).values(state=state.value))
    if not changed.rowcount:
        raise HTTPException(409, "No current result to review.")
    run, data = await runs.current_result(db, case)
    verdict_id = run.verdict_id if run else data["verdict_id"]
    if req.verdict_id and req.verdict_id != verdict_id:
        raise HTTPException(409, "Result changed. Reload before reviewing.")
    review = HumanReviewDB(review_id=generate_id("REV"), case_id=case_id,
                           reviewer_id=req.reviewer_id, action=req.action.value,
                           notes=req.notes, override_reason=req.override_reason)
    link = {"review_id": review.review_id, "run_id": run.run_id if run else None,
            "verdict_id": verdict_id, "version": case.version}
    db.add(review)
    db.add(AuditLogDB(case_id=case_id, event_type=f"HUMAN_REVIEW_{req.action.value}",
                      actor=req.reviewer_id, details=json.dumps({
                          **link, "notes": req.notes, "override": req.override_reason})))
    await db.commit()
    return {**link, "message": f"Human review submitted: {req.action.value}",
            "case_id": case_id, "new_state": state.value}


@router.post("/{case_id}/what-if")
async def run_what_if_scenario(case_id: str, req: WhatIfRequest, db: AsyncSession = Depends(get_db)):
    case = await require_case(db, case_id)
    run, data = await runs.current_result(db, case)
    decision = DecisionCase.model_validate_json(run.input_json if run else case.data_json)
    verdict = Verdict.model_validate(data["verdict"])
    await db.commit()
    decision, provider = for_review(decision)
    engine = SensitivityEngine(provider)
    sensitivity, _ = await engine.run_sensitivity_analysis(decision, verdict)
    return {"case_id": case_id, "run_id": run.run_id if run else None,
            "condition_tested": req.condition, "sensitivity_analysis": sensitivity}
