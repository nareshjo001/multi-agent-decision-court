"""Phase 1 acceptance checks. All inputs are synthetic."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agents.case_analyst import CaseAnalystAgent
from app.agents.evidence_investigator import EvidenceInvestigatorAgent
from app.api import court
from app.config import settings
from app.main import app
from app.memory.memory_manager import memory_manager
from app.models import database, runs
from app.models.db_models import Base, CaseDB, CaseVersionDB, CourtRunDB, VerdictDB
from app.schemas.entities import DecisionCase


@pytest.mark.parametrize("key,value", [
    ("DATABASE_URL", "sqlite+aiosqlite:///unsafe.db"), ("LLM_PROVIDER", "openrouter"),
])
def test_unsafe_collection_stops(key, value, tmp_path):
    backend = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "--collect-only",
         str(backend / "tests/test_api_integration.py")],
        cwd=tmp_path, env={**os.environ, key: value, "PYTHONPATH": str(backend)},
        text=True, capture_output=True, timeout=30,
    )
    assert proc.returncode and f"Unsafe test configuration for {key}" in proc.stderr
    assert not (tmp_path / "unsafe.db").exists()


@pytest_asyncio.fixture
async def client():
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            yield http


async def create(client):
    response = await client.post("/api/cases", json={
        "raw_text": "Adopt a distributed cache to reduce checkout latency by 40%.",
    })
    assert response.status_code == 201
    case_id = response.json()["case_id"]
    assert len(case_id.split("-")[1]) == 32
    path = "/api/cases/" + case_id
    await confirm_current(client, path)
    return path


async def confirm_current(client, path):
    draft = (await client.get(path)).json()
    response = await client.post(path + "/confirm", json={
        "version": draft["version"],
        "provider_scope": (await client.get("/api/health")).json()["provider_scope"],
        "included_evidence_ids": [e["evidence_id"] for e in draft["data"]["evidence"]],
    })
    assert response.status_code == 200, response.text


async def start(client, path, key=None):
    headers = {"Idempotency-Key": key} if key else {}
    result = await client.post(path + "/court/start", headers=headers)
    assert result.status_code == 200, result.text
    return result.json()


@pytest.mark.asyncio
async def test_concurrent_start_repeat_and_memory_loss(client, monkeypatch):
    path = await create(client)
    entered, release = asyncio.Event(), asyncio.Event()
    original = CaseAnalystAgent.analyze

    async def paused(*args):
        entered.set()
        await release.wait()
        return await original(*args)

    monkeypatch.setattr(CaseAnalystAgent, "analyze", paused)
    first = asyncio.create_task(start(client, path, "same"))
    await asyncio.wait_for(entered.wait(), timeout=5)
    try:
        assert (await client.post(path + "/court/start", headers={"Idempotency-Key": "same"})).status_code == 409
        assert (await client.post(path + "/upload", files={"file": ("x.txt", b"test")})).status_code == 409
        records = (await client.get(path + "/runs")).json()["runs"]
        assert len(records) == 1 and records[0]["status"] == "RUNNING"
        async with database.async_session() as db:
            db.add(CourtRunDB(case_id=records[0]["case_id"], owner_id="local-demo",
                              version=1, status="RUNNING", run_id="extra", input_json="{}", config_json="{}"))
            with pytest.raises(IntegrityError, match="court_runs.case_id"):
                await db.commit()
    finally:
        release.set()
    a = await first
    assert (await client.post(path + "/court/start", headers={"Idempotency-Key": "same"})).status_code == 409
    b = await start(client, path, "deliberate")
    print("A02", a["run_id"], b["run_id"])
    assert a["version"] == b["version"] == 2 and a["run_id"] != b["run_id"]
    # Equal finish times must never make a newer result ambiguous.
    async with database.async_session() as db:
        latest, prior = (await db.scalars(runs.runs(a["case_id"]))).all()
        latest.finished_at = prior.finished_at
        await db.commit()
    memory_manager._case_stores.clear()
    assert (await client.get(path + "/verdict")).json()["verdict"] == b["verdict"]
    history = (await client.get(path + "/runs")).json()
    assert history["latest_completed_run_id"] == b["run_id"] and len(history["runs"]) == 2
    for trial in (a, b):
        detail = (await client.get(path + "/runs/" + trial["run_id"])).json()
        assert detail["configuration"]["LLM_PROVIDER"] == "mock"
        assert "DATABASE_URL" not in detail["configuration"]
        snap = detail["snapshot"]
        assert snap["verdict"] == trial["verdict"] and snap["report"]["markdown_content"]
        assert snap["graph_data"] == trial["graph"] and snap["arguments"] and snap["cross_examinations"]
        assert all(e["run_id"] == trial["run_id"] for e in snap["events"])
        assert len(snap["findings"]) == trial["findings_count"]
    findings = (await client.get(path + "/findings")).json()
    assert findings["findings"] == snap["findings"]
    assert findings["arguments"] == snap["arguments"]
    assert (await client.post(path + "/what-if", json={"condition": "Load doubles"})).json()["run_id"] == b["run_id"]
    stale = await client.post(path + "/review", json={"verdict_id": a["verdict_id"], "notes": "stale"})
    assert stale.status_code == 409
    review = (await client.post(path + "/review", json={"verdict_id": b["verdict_id"], "action": "ACCEPT", "notes": "ok"})).json()
    assert review["run_id"] == b["run_id"] and review["review_id"].startswith("REV-")
    assert (await client.post(path + "/upload", files={"file": ("test.txt", b"More data.")})).status_code == 200
    assert (await client.get(path + "/verdict")).status_code == 404
    await confirm_current(client, path)
    changed = await start(client, path)
    assert changed["version"] == 4
    async with database.async_session() as db:
        versions = (await db.scalars(select(CaseVersionDB).order_by(CaseVersionDB.version))).all()
        assert len(versions) == 4
        assert json.loads(versions[1].snapshot_json) == detail["input"]
        assert len(json.loads(versions[3].snapshot_json)["evidence"]) > len(detail["input"]["evidence"])


@pytest.mark.asyncio
@pytest.mark.parametrize("fault,status", [
    ("analyst", "FAILED"), ("timeout", "INCOMPLETE"), ("commit", "FAILED"), ("cancel", "CANCELLED"),
])
async def test_failed_trial_and_retry(client, monkeypatch, fault, status):
    path = await create(client)
    before = await start(client, path)
    emitted = []

    async def observe(case_id, event):
        emitted.append(event.phase)
        if event.phase == "VERDICT_READY":
            async with database.async_session() as db:
                record = await db.scalar(runs.runs(case_id).limit(1))
                assert record.status == "COMPLETED" and record.run_id == event.run_id

    async def fail(*args):
        if fault == "cancel":
            raise asyncio.CancelledError()
        raise RuntimeError("secret error detail")

    async def slow(*args):
        await asyncio.sleep(10)

    monkeypatch.setattr(court, "broadcast_event", observe)
    with monkeypatch.context() as patch:
        if fault == "timeout":
            patch.setattr(settings, "LLM_TIMEOUT_SECONDS", 0.05)
            patch.setattr(EvidenceInvestigatorAgent, "investigate_claims", slow)
        elif fault == "commit":
            original = database.AsyncSession.commit

            async def interrupt(session):
                if any(isinstance(obj, CourtRunDB) and obj.status == "COMPLETED"
                       for obj in session.identity_map.values()):
                    raise RuntimeError("simulated write error")
                await original(session)

            patch.setattr(database.AsyncSession, "commit", interrupt)
        else:
            patch.setattr(CaseAnalystAgent, "analyze", fail)
        if fault == "cancel":
            with pytest.raises(asyncio.CancelledError):
                async with database.async_session() as db:
                    await court.start_court_session(before["case_id"], db, None)
        else:
            response = await client.post(path + "/court/start")
            assert response.status_code == 503 and "secret" not in response.text
    assert "VERDICT_READY" not in emitted and status in emitted
    assert (await client.get(path)).json()["state"] == status
    assert (await client.get(path + "/verdict")).status_code == 404
    assert (await client.post(path + "/review", json={"notes": "wrong"})).status_code == 409
    history = (await client.get(path + "/runs")).json()
    attempt = history["runs"][0]
    assert attempt["status"] == status and attempt["cause"] and not attempt["verdict_id"]
    assert history["latest_completed_run_id"] == before["run_id"]
    if fault == "timeout":
        assert "evidence_investigator timed out" in attempt["cause"]
    async with database.async_session() as db:
        assert await db.scalar(select(func.count()).select_from(VerdictDB)) == 1
    retry = await start(client, path)
    print("A03", fault, before["run_id"], attempt["run_id"], retry["run_id"])
    assert retry["run_id"] != attempt["run_id"] and emitted[-1] == "VERDICT_READY"
    assert (await client.get(path + "/runs/" + before["run_id"])).json()["snapshot"]["verdict"] == before["verdict"]


@pytest.mark.asyncio
async def test_disposable_legacy_upgrade_and_worker_restart(monkeypatch, tmp_path):
    file = tmp_path / "synthetic.sqlite"
    assert not file.exists()
    url = "sqlite+aiosqlite:///" + file.as_posix()

    def fresh_worker():
        engine = create_async_engine(url)
        monkeypatch.setattr(database, "engine", engine)
        monkeypatch.setattr(database, "async_session", async_sessionmaker(engine, expire_on_commit=False))
        return engine

    engine = fresh_worker()
    case = DecisionCase(case_id="CASE-old", title="Legacy", problem="Slow", proposed_decision="Cache")
    path = "/api/cases/CASE-old"
    try:
        async with engine.begin() as conn:
            old = [table for table in Base.metadata.sorted_tables if table.name not in {"court_runs", "review_scenarios"}]
            await conn.run_sync(Base.metadata.create_all, tables=old)
        async with database.async_session() as db:
            db.add(CaseDB(case_id=case.case_id, title=case.title, problem=case.problem,
                          state="VERDICT_READY", proposed_decision=case.proposed_decision,
                          data_json=case.model_dump_json()))
            db.add(VerdictDB(case_id=case.case_id, verdict_id="old", verdict="VALID",
                             summary_rationale="prior", verdict_json='{"verdict":"VALID"}'))
            await db.commit()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            async with app.router.lifespan_context(app):
                assert (await http.get(path)).json()["case_id"] == "CASE-old"
                assert "unavailable" in (await http.get(path + "/verdict")).json()["historical_details"]
                a, b = await start(http, path), await start(http, path)
                scenarios = await http.get(path + "/runs/" + a["run_id"] + "/scenarios")
                assert scenarios.status_code == 200 and not scenarios.json()["scenarios"]
                async with database.async_session() as db:
                    abandoned = await runs.claim(db, case.case_id, None)
            await engine.dispose()
            memory_manager._case_stores.clear()
            engine = fresh_worker()
            async with app.router.lifespan_context(app):
                history = (await http.get(path + "/runs")).json()
                print("A03 restart", a["run_id"], b["run_id"], abandoned.run_id)
                assert history["legacy_verdicts"][0]["verdict_id"] == "old"
                assert history["latest_completed_run_id"] == b["run_id"]
                assert history["runs"][0]["status"] == "FAILED"
                assert "restarted" in history["runs"][0]["cause"]
                assert (await http.get(path + "/verdict")).status_code == 404
                for trial in (a, b):
                    item = (await http.get(path + "/runs/" + trial["run_id"])).json()
                    assert item["snapshot"]["report"] == trial["report"]
                assert (await start(http, path))["status"] == "COMPLETED"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_local_scope_and_origins(client):
    path = await create(client)
    trial = await start(client, path)
    other = await create(client)
    assert (await client.get(other + "/runs/" + trial["run_id"])).status_code == 404
    async with database.async_session() as db:
        case = await db.get(CaseDB, trial["case_id"])
        case.created_by = "another-owner"
        await db.commit()
    for endpoint in ("", "/runs", "/findings", "/verdict", "/runs/" + trial["run_id"]):
        for base in (path, "/api/cases/absent"):
            assert (await client.get(base + endpoint)).status_code == 404
    assert (await client.get("/api/audit/" + trial["case_id"])).status_code == 404
    assert (await client.post(path + "/court/start")).status_code == 404
    assert len((await client.get("/api/cases")).json()) == 1
    assert (await client.get(other, headers={"Origin": "https://example.invalid"})).status_code == 403
    origin = "http://localhost:5173"
    assert (await client.get(other, headers={"Origin": origin})).headers["access-control-allow-origin"] == origin


@pytest.mark.asyncio
async def test_websocket_scope_and_persisted_ready(client):
    path = await create(client)
    local = b"http://127.0.0.1:5173"

    async def connect(target, origin):
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()
        scope = {"type": "websocket", "path": target + "/ws", "query_string": b"",
                 "headers": [(b"origin", origin)], "scheme": "ws"}
        await incoming.put({"type": "websocket.connect"})
        task = asyncio.create_task(app(scope, incoming.get, outgoing.put))
        return task, incoming, outgoing

    for target, origin in ((path, b"https://example.invalid"), ("/api/cases/missing", local)):
        task, _, replies = await connect(target, origin)
        await asyncio.wait_for(task, 3)
        denied = replies.get_nowait()
        assert denied["type"] == "websocket.close" and denied["code"] == 1008

    task, incoming, replies = await connect(path, local)
    try:
        assert (await asyncio.wait_for(replies.get(), 3))["type"] == "websocket.accept"
        result = await start(client, path)
        stored = (await client.get(path + "/runs/" + result["run_id"])).json()
        received = []
        while not replies.empty():
            received.append(json.loads(replies.get_nowait()["text"]))
        assert received == stored["snapshot"]["events"]
        assert received[-1]["phase"] == "VERDICT_READY"
        assert stored["status"] == "COMPLETED"
    finally:
        await incoming.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, 3)
