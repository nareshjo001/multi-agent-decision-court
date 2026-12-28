"""Owner-scoped trials, event subscriptions and assigned decisions."""
import asyncio
import json
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.api.auth import require_case
from app.api import auth
from app.models import database, runs
from app.models.database import get_db
from app.models.db_models import CaseAccessDB, CaseDB, CourtRunDB, VerdictDB, ScenarioDB
from app.schemas.entities import DecisionCase, generate_id
from app.services import decision_record
from app.schemas.enums import HumanReviewAction
from app.orchestration.court_orchestrator import CourtOrchestrator, CourtEvent, IncompleteCourt
from app.services.provider_scope import for_review, require_scope
from app.agents.sensitivity_engine import WhatIfRequest, apply_change, scenario_targets

router = APIRouter(prefix="/api/cases", tags=["Court"])

# Active WebSocket connections per case
_connections: Dict[str, List[WebSocket]] = {}


class HumanReviewRequest(BaseModel):
    verdict_id: Optional[str] = None
    run_id: Optional[str] = None
    version: Optional[int] = None
    action: Optional[HumanReviewAction] = None
    notes: str = Field(max_length=4000)
    override_reason: Optional[str] = Field(None, max_length=4000)


def baseline_review(run):
    try:
        review = json.loads(run.snapshot_json)["verdict"]["review"]
        if review["run_id"] == run.run_id and review["version"] == run.version:
            return review
    except (KeyError, TypeError, ValueError):
        pass
    return None


async def authorize_stream(ws):
    """Check the subscriber's own session, even when called by another task."""
    if not auth.shared():
        return
    account = auth.authenticate(ws).account
    token = auth.current.set(account)
    try:
        async with database.async_session() as db:
            await require_case(db, ws.state.case_id)
    finally:
        auth.current.reset(token)


async def deliver(ws, payload):
    if ws.state.run_id and ws.state.run_id != payload["run_id"]:
        return
    if ws.state.run_id and payload["sequence"] <= ws.state.cursor:
        return
    await authorize_stream(ws)
    await asyncio.wait_for(ws.send_json(payload), timeout=2)
    ws.state.cursor = payload["sequence"]


async def broadcast_event(case_id: str, event: CourtEvent):
    for ws in list(_connections.get(case_id, [])):
        try:
            async with ws.state.lock:
                await deliver(ws, event.model_dump(mode="json"))
        except Exception:
            if ws in _connections.get(case_id, []):
                _connections[case_id].remove(ws)
                if auth.shared():
                    await deny_stream(ws)


async def deny_stream(ws):
    auth.log.info("operation=stream status=denied")
    try:
        await ws.close(code=1008)
    except (RuntimeError, OSError):
        pass


@router.websocket("/{case_id}/ws")
async def court_websocket(websocket: WebSocket, case_id: str, run_id: str | None = None, after: int = 0):
    if not auth.trusted(websocket) or after < 0:
        return await deny_stream(websocket)
    context = None
    websocket.state.lock = asyncio.Lock()
    websocket.state.case_id = case_id
    websocket.state.run_id = run_id
    websocket.state.cursor = after
    try:
        if auth.shared():
            account = auth.authenticate(websocket).account
            context = auth.current.set(account)
        # Subscribe before loading events. The same lock orders replay and live sends.
        async with websocket.state.lock:
            async with database.async_session() as db:
                if run_id:
                    await decision_record.find_run(db, case_id, run_id)
                else:
                    await require_case(db, case_id)
            if auth.shared() and (len(_connections.get(case_id, [])) >= 4
                                  or sum(map(len, _connections.values())) >= 32):
                raise HTTPException(429)
            _connections.setdefault(case_id, []).append(websocket)
            await websocket.accept()
            auth.log.info("operation=stream actor=%s org=%s status=accepted",
                          auth.actor().user_id, auth.actor().organization_id)
            if run_id:
                async with database.async_session() as db:
                    run = await decision_record.find_run(db, case_id, run_id)
                    saved = json.loads(run.snapshot_json).get("events", [])
                for n, event in enumerate(saved, 1):
                    await deliver(websocket, {**event, "sequence": n})
        while True:
            if not auth.shared():
                await websocket.receive_text()
                continue
            try:
                message = await asyncio.wait_for(websocket.receive(), timeout=5)
                if message["type"] == "websocket.disconnect":
                    break
                raise HTTPException(403)  # Shared streams are receive-only for clients.
            except TimeoutError:
                await authorize_stream(websocket)
    except HTTPException:
        await deny_stream(websocket)
    except (WebSocketDisconnect, TimeoutError, OSError):
        pass
    finally:
        if context is not None:
            auth.current.reset(context)
        connections = _connections.get(case_id, [])
        if websocket in connections:
            connections.remove(websocket)
        if not connections:
            _connections.pop(case_id, None)


async def publish_progress(case_id, run_id, queue):
    """One ordered writer per active run. Store each batch before sending it."""
    saved = []
    while True:
        event = await queue.get()
        if event is None:
            return
        batch = [event]
        done = False
        while not queue.empty():
            item = queue.get_nowait()
            if item is None:
                done = True
                break
            batch.append(item)
        saved.extend(e.model_dump(mode="json") for e in batch)
        async with database.async_session() as session:
            await session.execute(update(CourtRunDB).where(
                CourtRunDB.run_id == run_id, CourtRunDB.case_id == case_id, CourtRunDB.status == "RUNNING"
            ).values(snapshot_json=json.dumps({"events": saved})))
            await session.commit()
        for item in batch:
            await broadcast_event(case_id, item)
        if done:
            return


@router.post("/{case_id}/court/start")
async def start_court_session(
    case_id: str, db: AsyncSession = Depends(get_db),
    idempotency_key: str | None = Header(None, min_length=1, max_length=128),
    full: bool = False, challenge_version: int | None = None,
):
    run = await runs.claim(db, case_id, idempotency_key, challenge_version=challenge_version)
    run_id = run.run_id
    events = []
    queue = asyncio.Queue()
    writer = asyncio.create_task(publish_progress(case_id, run_id, queue))

    def on_event(event: CourtEvent):
        event.run_id = run_id
        event.sequence = len(events) + 1
        if event.phase != "VERDICT_READY":
            events.append(event)
            queue.put_nowait(event)

    saving = False
    orchestrator = None
    try:
        decision = DecisionCase.model_validate_json(run.input_json)
        decision, provider = for_review(decision)
        orchestrator = CourtOrchestrator(provider=provider, event_callback=on_event)
        async with database.async_session() as history:
            previous = await history.scalar(runs.runs(case_id).where(CourtRunDB.status == "COMPLETED").limit(1))
            if previous:
                orchestrator.baseline = baseline_review(previous)
        orchestrator.force_full = full
        result = await orchestrator.execute_court_session(decision, run_id=run_id)
        queue.put_nowait(None)
        await asyncio.shield(writer)
        saving = True
        await runs.complete(db, run, result)
    except (Exception, asyncio.CancelledError) as exc:
        queue.put_nowait(None)
        await asyncio.gather(writer, return_exceptions=True)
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
        tasks = orchestrator.review.court.get("tasks", {}) if orchestrator and orchestrator.review else {}
        for task in tasks.values():
            if task["status"] in ("planned", "running"):
                task["status"] = "failed" if task["status"] == "running" else "blocked"
        terminal = CourtEvent(case_id=case_id, run_id=run_id, phase=state, message=cause,
                              sequence=len(events) + 1, data={"roles": {k: t["status"] for k, t in tasks.items()}})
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
async def list_runs(case_id: str, db: AsyncSession = Depends(get_db),
                    limit: int | None = Query(None, ge=1, le=100), offset: int = Query(0, ge=0)):
    case = await require_case(db, case_id)
    columns = [getattr(CourtRunDB, key) for key in runs.SUMMARY_FIELDS]
    query = runs.runs(case_id).options(load_only(*columns)).offset(offset)
    records = (await db.scalars(query.limit(limit + 1) if limit else query)).all()
    more = bool(limit and len(records) > limit)
    if more:
        records = records[:limit]
    # Descending insertion sequence breaks timestamp ties. At most one trial can run.
    latest = next((r.run_id for r in records if r.status == "COMPLETED"), None)
    if offset or (not latest and more):
        latest = await db.scalar(runs.runs(case_id).with_only_columns(CourtRunDB.run_id)
                                 .where(CourtRunDB.status == "COMPLETED").limit(1))
    legacy = [] if auth.shared() or offset else (await db.scalars(select(VerdictDB).where(
        VerdictDB.case_id == case_id,
        ~VerdictDB.verdict_id.in_(select(CourtRunDB.verdict_id).where(CourtRunDB.verdict_id.is_not(None))),
    ).order_by(VerdictDB.created_at.desc(), VerdictDB.verdict_id.desc()))).all()
    return {"version": case.version, "state": case.state,
            **({"has_more": more} if limit else {}),
            "runs": [runs.summary(r) for r in records], "latest_completed_run_id": latest,
            "legacy_verdicts": [{"verdict_id": v.verdict_id, "version": v.version,
                                 "verdict": json.loads(v.verdict_json),
                                 "historical_details": "Run details unavailable."} for v in legacy]}


@router.get("/{case_id}/runs/{run_id}")
async def get_run(case_id: str, run_id: str, db: AsyncSession = Depends(get_db), compact: bool = False):
    run = await decision_record.find_run(db, case_id, run_id)
    human = await decision_record.human_decision(db, run)
    snapshot = json.loads(run.snapshot_json)
    record = decision_record.markdown(run, snapshot, human) if snapshot.get("report") else None
    if compact:
        # The workspace renders the assembled record and verified rows in verdict.review.
        # Avoid also transmitting duplicate Markdown and internal findings.
        snapshot.pop("report", None)
        snapshot.pop("findings", None)
    return {**runs.summary(run), "input": decision_record.approved_input(run),
            "configuration": json.loads(run.config_json), "snapshot": snapshot,
            "human_review": human, "record": record}


@router.get("/{case_id}/runs/{run_id}/record")
async def download_record(case_id: str, run_id: str, db: AsyncSession = Depends(get_db)):
    run = await decision_record.find_run(db, case_id, run_id)
    human = await decision_record.human_decision(db, run)
    content = decision_record.markdown(run, json.loads(run.snapshot_json), human)
    db.add(runs.audit(run, "RECORD_EXPORTED", verdict_id=run.verdict_id))
    await db.commit()
    return Response(content, media_type="text/markdown", headers={
        "Content-Disposition": f'attachment; filename="ADR-v{run.version}-{run.run_id}.md"',
        "Cache-Control": "no-store",
    })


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


@router.get("/{case_id}/runs/{run_id}/review-preview")
async def preview_evidence(case_id: str, run_id: str, db: AsyncSession = Depends(get_db)):
    run = await decision_record.find_run(db, case_id, run_id)
    if run.status != "COMPLETED":
        raise HTTPException(409, "No completed review.")
    return decision_record.evidence_view(run)


class Assignment(BaseModel):
    share_evidence: bool = False
    reviewer_id: str | None = Field(pattern=auth.IDENTIFIER)


@router.post("/{case_id}/runs/{run_id}/reviewer")
async def assign_reviewer(case_id: str, run_id: str, req: Assignment, db: AsyncSession = Depends(get_db)):
    if not auth.shared():
        raise HTTPException(404)
    case = await require_case(db, case_id)
    run, _ = await runs.current_result(db, case)
    if case.state != "VERDICT_READY" or not run or run.run_id != run_id:
        raise HTTPException(409, "Select the current unreviewed result.")
    if req.reviewer_id is not None:
        if req.share_evidence and not decision_record.evidence_view(run):
            raise HTTPException(409, "Recheck this version before granting access.")
        reviewer = auth.directory().get(req.reviewer_id)
        if not reviewer or reviewer.organization_id != case.organization_id or reviewer.role != "REVIEWER":
            raise HTTPException(404, "Reviewer unavailable.")
    # Check the latest attempt at write time, including a concurrent same-version rerun.
    latest = runs.runs(case_id).with_only_columns(CourtRunDB.run_id).limit(1).scalar_subquery()
    ready = select(CaseDB.case_id).where(CaseDB.case_id == case_id, CaseDB.version == run.version,
                                       CaseDB.state == "VERDICT_READY").exists()
    changed = await db.execute(update(CaseAccessDB).where(
        CaseAccessDB.case_id == case_id, CaseAccessDB.owner_id == auth.actor().user_id,
        ready, latest == run_id).values(reviewer_id=req.reviewer_id, run_id=run_id if req.reviewer_id else None)
        .execution_options(synchronize_session=False))
    if not changed.rowcount:
        raise HTTPException(409, "Refresh the current review.")
    db.add(runs.audit(run, "REVIEW_ASSIGNED" if req.reviewer_id else "REVIEW_REVOKED",
                      reviewer_id=req.reviewer_id, share_evidence=bool(req.reviewer_id and req.share_evidence)))
    await db.commit()
    return {"reviewer_id": req.reviewer_id}


@router.get("/reviews/pending")
async def pending_reviews(db: AsyncSession = Depends(get_db)):
    """Summary by default. Evidence requires a current explicit grant."""
    if not auth.shared():
        raise HTTPException(404)
    query = auth.case_scope(review=True).join(CourtRunDB, CourtRunDB.run_id == CaseAccessDB.run_id).where(
        CourtRunDB.case_id == CaseDB.case_id, CourtRunDB.owner_id == CaseDB.created_by,
        CourtRunDB.status == "COMPLETED", CourtRunDB.version == CaseDB.version
    ).with_only_columns(CaseDB.title, CourtRunDB).order_by(CourtRunDB.id).limit(20)
    items = []
    for title, run in await db.execute(query):
        verdict = json.loads(run.snapshot_json)["verdict"]
        decision = json.loads(run.input_json)
        items.append(dict(title=title, case_id=run.case_id, run_id=run.run_id, version=run.version,
                          problem=decision["problem"], proposal=decision["proposed_decision"],
                          verdict_id=run.verdict_id, recommendation=verdict["verdict"],
                          rationale="Review the recommendation with its owner or request evidence."))
        if await decision_record.evidence_grant(db, run):
            items[-1].update(evidence=decision_record.evidence_view(run),
                             rationale=verdict["summary_verdict_rationale"])
    return items


@router.post("/{case_id}/review")
async def submit_human_review(case_id: str, req: HumanReviewRequest, db: AsyncSession = Depends(get_db)):
    return await decision_record.submit(db, case_id, req)


@router.get("/{case_id}/runs/{run_id}/scenarios")
async def list_scenarios(case_id: str, run_id: str, db: AsyncSession = Depends(get_db)):
    run = await decision_record.find_run(db, case_id, run_id)
    case = DecisionCase.model_validate_json(run.input_json)
    records = await db.scalars(select(ScenarioDB).filter_by(run_id=run_id)
                               .options(load_only(ScenarioDB.scenario_id, ScenarioDB.change_json))
                               .order_by(ScenarioDB.created_at.desc()))
    return {"targets": list(scenario_targets(case)) if case.confirmed and run.status == "COMPLETED" else [],
            "scenarios": [{"scenario_id": item.scenario_id, "change": json.loads(item.change_json)}
                          for item in records]}


async def saved_scenario(db, run, scenario_id):
    row = await db.scalar(select(ScenarioDB).filter_by(run_id=run.run_id, scenario_id=scenario_id))
    if not row:
        raise HTTPException(404, "Scenario not found for this trial.")
    return row


@router.get("/{case_id}/runs/{run_id}/scenarios/{scenario_id}")
async def read_scenario(case_id: str, run_id: str, scenario_id: str, db: AsyncSession = Depends(get_db)):
    run = await decision_record.find_run(db, case_id, run_id)
    row = await saved_scenario(db, run, scenario_id)
    return json.loads(row.snapshot_json)


@router.post("/{case_id}/what-if")
async def run_what_if_scenario(case_id: str, req: WhatIfRequest, db: AsyncSession = Depends(get_db)):
    case = await require_case(db, case_id)
    run, data = await runs.current_result(db, case)
    if not run:
        raise HTTPException(409, "Review the current case before running a scenario.")
    original = DecisionCase.model_validate_json(run.input_json)
    require_scope(original)
    if req.condition or req.variable_changed or not req.confirmed:
        return JSONResponse(status_code=422, content={
            "run_id": run.run_id,
            "detail": "Choose one target, specify its new value and confirm the change before running.",
        })
    if not original.confirmed or (req.run_id, req.version) != (run.run_id, run.version):
        raise HTTPException(409, "Select the latest completed review of a confirmed draft.")
    try:
        changed = apply_change(original, req)
        if req.allow_live:
            raise HTTPException(422, "What-If runs locally. Request advice on a confirmed review.")
        changed.review_mode = "verified"
        changed.challenge = None
        decision, provider = for_review(changed)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    scenario_id = generate_id("SCENARIO")
    change = req.model_dump(exclude={"condition", "variable_changed", "confirmed", "allow_live"})
    label = next(t["label"] for t in scenario_targets(original) if t["target_id"] == req.target_id)
    snapshot = dict(scenario_id=scenario_id, change=change, original_label=label,
                    input=decision.model_dump(mode="json"),
                    baseline=data["verdict"]["verdict"], baseline_reason=data["verdict"]["summary_verdict_rationale"],
                    baseline_investigation=(data["verdict"].get("review") or {}).get("investigation"),
                    baseline_option=(data["verdict"].get("review") or {}).get("selected_option"))
    await db.commit()
    court = CourtOrchestrator(provider=provider)
    court.baseline = baseline_review(run)
    try:
        result = await court.execute_court_session(decision, run_id=scenario_id)
    except Exception as exc:
        raise HTTPException(503, "Scenario review failed. No decision was changed.") from exc
    result.report.markdown_content = (
        f"# Hypothetical only · {scenario_id} · baseline {run.run_id}\n\n"
        f"{req.kind} {req.target_id} — {req.original} → {req.proposed} ({req.units})\n\n"
        + result.report.markdown_content)
    if req.kind == "requirement":
        old_pilot = (snapshot.get("baseline_investigation") or {}).get("option")
        option = snapshot["baseline_option"] or old_pilot or "Proposal"
        snapshot["failed_limit"] = failed_limit(result.verdict.review, req.target_id, option)
    snapshot["result"] = result.model_dump(mode="json")
    db.add(ScenarioDB(scenario_id=scenario_id, run_id=run.run_id, change_json=json.dumps(change),
                      snapshot_json=json.dumps(snapshot)))
    db.add(runs.audit(run, "SCENARIO_COMPLETED", scenario_id=scenario_id, target_id=req.target_id))
    await db.commit()
    return snapshot


def failed_limit(review, target_id, option):
    """Explain a lost option using the verifier's normalized values."""
    from decimal import Decimal
    from app.decision_graph.review import equivalent_limit

    row = next((r for r in review["checks"] if r["target_id"] == target_id), None)
    if not row or row["conflict"]:
        return
    limit = equivalent_limit(row["label"])
    if isinstance(limit, str):
        return
    (_, unit, threshold), op, *_ = limit
    refs = [c for c in row["citations"] if c["option"] == option]
    if not refs or any(c["meets"] for c in refs):
        return
    actual = Decimal(refs[0]["value"])
    if unit == "s" and row["label"].lower().endswith(" min") and actual % 60 == threshold % 60 == 0:
        unit, actual, threshold = "min", actual / 60, threshold / 60

    def display(value):
        return f"${value:,f}" if unit == "usd" else f"{value:f} {unit}".strip()

    why = (f"must be strictly {op} {display(threshold)}" if actual == threshold else
           f"{display(abs(actual - threshold))} {'above' if actual > threshold else 'below'} the limit")
    return f"{option} measured {display(actual)}, {why}."


@router.post("/{case_id}/runs/{run_id}/scenarios/{scenario_id}/adopt")
async def adopt_scenario(case_id: str, run_id: str, scenario_id: str, db: AsyncSession = Depends(get_db)):
    from app.api.cases import save, response

    current = await require_case(db, case_id)
    run = await db.scalar(runs.runs(case_id).limit(1))
    if not run or run.run_id != run_id or run.status != "COMPLETED" or current.version != run.version:
        raise HTTPException(409, "The baseline is no longer current. Review the latest draft.")
    row = await saved_scenario(db, run, scenario_id)
    change = WhatIfRequest.model_validate_json(row.change_json)
    draft = apply_change(DecisionCase.model_validate_json(run.input_json), change)
    draft.confirmed = False
    draft.review_mode = "verified"
    draft.challenge = None
    draft.provider_scope = {}
    draft.exclusions = []
    await save(db, draft, "SCENARIO_ADOPTED", run_id=run_id, scenario_id=scenario_id)
    return response(await require_case(db, case_id))
