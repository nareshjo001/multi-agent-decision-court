"""Court proceedings and durable attempt reads for the local demo."""
import asyncio
import json
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from fastapi.responses import Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.api.auth import require_case
from app.config import DEMO_ORIGINS
from app.models import database, runs
from app.models.database import get_db
from app.models.db_models import CourtRunDB, VerdictDB
from app.schemas.entities import DecisionCase
from app.services import decision_record
from app.schemas.enums import HumanReviewAction
from app.schemas.court import Verdict
from app.orchestration.court_orchestrator import CourtOrchestrator, CourtEvent, IncompleteCourt
from app.services.provider_scope import for_review
from app.agents.sensitivity_engine import SensitivityEngine

router = APIRouter(prefix="/api/cases", tags=["Court"])

# Active WebSocket connections per case
_connections: Dict[str, List[WebSocket]] = {}


class HumanReviewRequest(BaseModel):
    verdict_id: Optional[str] = None
    run_id: Optional[str] = None
    version: Optional[int] = None
    action: Optional[HumanReviewAction] = None
    notes: str
    override_reason: Optional[str] = None


class WhatIfRequest(BaseModel):
    condition: str
    variable_changed: Optional[str] = None


async def deliver(ws, payload):
    if ws.state.run_id and ws.state.run_id != payload["run_id"]:
        return
    if ws.state.run_id and payload["sequence"] <= ws.state.cursor:
        return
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


@router.websocket("/{case_id}/ws")
async def court_websocket(websocket: WebSocket, case_id: str, run_id: str | None = None, after: int = 0):
    if websocket.headers.get("origin") not in DEMO_ORIGINS or after < 0:
        await websocket.close(code=1008)
        return
    async with database.async_session() as db:
        try:
            if run_id:
                await decision_record.find_run(db, case_id, run_id)
            else:
                await require_case(db, case_id)
        except HTTPException:
            await websocket.close(code=1008)
            return
    websocket.state.lock = asyncio.Lock()
    websocket.state.run_id = run_id
    websocket.state.cursor = after
    try:
        # Subscribe before loading the snapshot. The same lock orders replay and live sends.
        async with websocket.state.lock:
            await websocket.accept()
            _connections.setdefault(case_id, []).append(websocket)
            if run_id:
                async with database.async_session() as db:
                    run = await decision_record.find_run(db, case_id, run_id)
                    saved = json.loads(run.snapshot_json).get("events", [])
                for n, event in enumerate(saved, 1):
                    await deliver(websocket, {**event, "sequence": n})
        while True:
            await websocket.receive_text()
    except (WebSocketDisconnect, TimeoutError, OSError):
        pass
    finally:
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
):
    run = await runs.claim(db, case_id, idempotency_key)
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
async def list_runs(case_id: str, db: AsyncSession = Depends(get_db)):
    case = await require_case(db, case_id)
    columns = [getattr(CourtRunDB, key) for key in runs.SUMMARY_FIELDS]
    records = (await db.scalars(runs.runs(case_id).options(load_only(*columns)))).all()
    # Descending insertion sequence breaks timestamp ties. At most one trial can run.
    latest = next((r.run_id for r in records if r.status == "COMPLETED"), None)
    legacy = (await db.scalars(select(VerdictDB).where(
        VerdictDB.case_id == case_id,
        ~VerdictDB.verdict_id.in_(select(CourtRunDB.verdict_id).where(CourtRunDB.verdict_id.is_not(None))),
    ).order_by(VerdictDB.created_at.desc(), VerdictDB.verdict_id.desc()))).all()
    return {"version": case.version, "state": case.state,
            "runs": [runs.summary(r) for r in records], "latest_completed_run_id": latest,
            "legacy_verdicts": [{"verdict_id": v.verdict_id, "version": v.version,
                                 "verdict": json.loads(v.verdict_json),
                                 "historical_details": "Run details unavailable."} for v in legacy]}


@router.get("/{case_id}/runs/{run_id}")
async def get_run(case_id: str, run_id: str, db: AsyncSession = Depends(get_db)):
    run = await decision_record.find_run(db, case_id, run_id)
    human = await decision_record.human_decision(db, run)
    snapshot = json.loads(run.snapshot_json)
    record = decision_record.markdown(run, snapshot, human) if snapshot.get("report") else None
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


@router.post("/{case_id}/review")
async def submit_human_review(case_id: str, req: HumanReviewRequest, db: AsyncSession = Depends(get_db)):
    return await decision_record.submit(db, case_id, req)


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
