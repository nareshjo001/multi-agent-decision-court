"""A25. Synthetic identities, in-process ASGI and disposable SQLite only."""
import asyncio
import json
import logging
from pathlib import Path
import secrets
import shutil
import sqlite3
from time import perf_counter

import pytest
import pytest_asyncio
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import auth, court
from app.config import settings
from app.main import app
from app.memory.memory_manager import memory_manager
from app.models import database
from app.models.db_models import Base, CaseAccessDB, CaseDB, CourtRunDB
from app.services import provider_scope
from app.tools.tool_layer import tool_layer

pytestmark = pytest.mark.asyncio
ORIGIN = "https://court.test"
INBOX = "/api/cases/reviews/pending"
USERS = {"owner": ("A", "ANALYST"), "peer": ("A", "ANALYST"), "reviewer": ("A", "REVIEWER"),
         "other": ("B", "ANALYST"), "outside": ("B", "REVIEWER")}


def configure(monkeypatch, tmp_path):
    keys = {user: secrets.token_urlsafe(32) for user in USERS}
    rows = [dict(user_id=user, organization_id=org, role=role, key_digest=auth.digest(keys[user]))
            for user, (org, role) in USERS.items()]
    path = tmp_path / "directory.json"
    path.write_text(json.dumps(rows))
    monkeypatch.setattr(settings, "ACCESS_MODE", "shared")
    monkeypatch.setattr(settings, "COURT_ORIGIN", ORIGIN)
    monkeypatch.setattr(settings, "COURT_DIRECTORY", str(path))
    return keys


def client():
    return AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN})


async def login(http, user, key):
    result = await http.post("/api/auth/login", json={"user_id": user, "access_key": key})
    assert result.status_code == 200
    cookie = result.headers["set-cookie"].lower()
    assert all(item in cookie for item in ("httponly", "secure", "samesite=strict", "path=/"))
    profile = (await http.get("/api/auth/me")).json()
    assert (profile["organization_id"], profile["role"]) == USERS[user]
    assert profile["authenticated"] and "key_digest" not in profile
    http.headers["X-Court-Context"] = profile["context"]


@pytest_asyncio.fixture
async def people(monkeypatch, tmp_path):
    keys = configure(monkeypatch, tmp_path)
    async with app.router.lifespan_context(app):
        clients = {}
        for user, key in keys.items():
            clients[user] = client()
            await login(clients[user], user, key)
        yield clients
        for http in clients.values():
            await http.aclose()


async def draft(http, title="Review A"):
    result = await http.post("/api/cases", json=dict(problem=title, proposed_decision="Add Redis",
                             claims=["Cost <= 10"], hard_requirements=["Cost <= 10"], workload="300 RPS"))
    assert result.status_code == 201
    return "/api/cases/" + result.json()["case_id"]


async def trial(http, title="Review A", mode="verified"):
    path = await draft(http, title)
    for content in (b"Cost = 4", b"WITHHELD_VALUE"):
        res = await http.post(path + "/upload", files={"file": ("measure.txt", content)})
        assert res.status_code == 200, res.text
    case = (await http.get(path)).json()
    ids = [case["data"]["evidence"][0]["evidence_id"]]
    confirmation = dict(review_mode=mode, version=case["version"], included_evidence_ids=ids, claim_sources=[ids],
                        provider_scope=(await http.get("/api/health")).json()["provider_scope"])
    assert (await http.post(path + "/confirm", json=confirmation)).status_code == 200
    result = await http.post(path + "/court/start")
    assert result.status_code == 200, result.text
    return path, path + "/runs/" + result.json()["run_id"]


async def test_organization_case_and_scenario_boundaries(people, caplog):
    caplog.set_level(logging.INFO, logger="court.access")
    owner = people["owner"]
    path, run = await trial(owner, "ONLY_A")
    other, foreign = await trial(people["other"], "ONLY_B")
    key = path.split("/")[-1]
    change = dict(run_id=run.split("/")[-1], version=4, kind="workload", target_id="workload",
                  original="300", proposed="600", units="RPS", confirmed=True)
    result = await owner.post(path + "/what-if", json=change)
    assert result.status_code == 200, result.text
    scenario = run + "/scenarios/" + result.json()["scenario_id"]
    paths = [path, path + "/versions/2", path + "/findings", path + "/runs", run, run + "/record",
             path + "/verdict", run + "/scenarios", scenario, "/api/audit/" + key]
    for url in paths:
        result = await owner.get(url)
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        assert "ONLY_B" not in result.text
    for name in ("peer", "other", "reviewer", "outside"):
        user = people[name]
        for url in paths:
            result = await user.get(url)
            assert result.status_code in {403, 404}
            assert "ONLY_A" not in result.text
        assert "ONLY_A" not in (await user.get("/api/cases?summary=true")).text
        assert "ONLY_A" not in (await user.get("/api/cases")).text
        for url, args in [
            (path + "/court/start", {}), (path + "/what-if", dict(json=change)),
            (path + "/upload", dict(files={"file": ("new.txt", b"abc")})),
            (path + "/confirm", dict(json={"version": 4, "provider_scope": {}, "included_evidence_ids": [],
                                           "claim_sources": [[]]})), (scenario + "/adopt", {}),
            (run + "/reviewer", dict(json={"reviewer_id": "reviewer"}))]:
            assert (await user.post(url, **args)).status_code in {403, 404}
    assert (await owner.get(foreign.replace(other, path))).status_code == 404
    assert (await people["other"].get(foreign + "/scenarios/" + scenario.split("/")[-1])).status_code == 404
    assert (await owner.get("/api/cases?summary=true")).json()["total"] == 1
    assert "RECORD_EXPORTED" in (await owner.get(paths[-1])).text
    assert "actor=owner org=A operation=download_record status=200" in caplog.text
    assert "ONLY_A" not in caplog.text and "WITHHELD_VALUE" not in caplog.text


async def test_reviewer_grant_and_explicit_export(people):
    owner, reviewer = people["owner"], people["reviewer"]
    path, run = await trial(owner)
    body = dict(action="ACCEPT", notes="PRIVATE notes", reviewer_id="spoofed", run_id=run.split("/")[-1])
    assert (await owner.post(path + "/review", json=body)).status_code == 403
    assert (await reviewer.post(path + "/review", json=body)).status_code == 404
    assert (await reviewer.post("/api/cases", json={"problem": "new", "proposed_decision": "test"})).status_code == 403
    for user in ("outside", "peer", "owner", "unknown"):
        assert (await owner.post(run + "/reviewer", json={"reviewer_id": user})).status_code == 404
    for user in ("reviewer", None, "reviewer"):
        assert (await owner.post(run + "/reviewer", json={"reviewer_id": user})).status_code == 200
        rows = (await reviewer.get(INBOX)).json()
        assert len(rows) == int(bool(user))
        assert (await people["outside"].get(INBOX)).json() == []
        if not user:
            assert (await reviewer.post(path + "/review", json=body)).status_code == 404
    assert set(rows[0]) == {"title", "case_id", "run_id", "version", "problem", "proposal",
                            "verdict_id", "recommendation", "rationale"}
    assert "WITHHELD_VALUE" not in str(rows)
    for url in (path, path + "/runs", run, run + "/record", path + "/verdict", path + "/findings"):
        assert (await reviewer.get(url)).status_code == 403
    assert (await owner.post(path + "/court/start")).status_code == 200
    assert (await reviewer.get(INBOX)).json() == []
    assert (await owner.post(run + "/reviewer", json={"reviewer_id": "reviewer"})).status_code == 409
    body["run_id"] = (await owner.get(path + "/runs")).json()["latest_completed_run_id"]
    run = path + "/runs/" + body["run_id"]
    assert (await reviewer.post(path + "/review", json=body)).status_code == 404
    await owner.post(run + "/reviewer", json={"reviewer_id": "reviewer"})
    assert (await reviewer.post(path + "/review", json=body)).status_code == 403
    preview = (await owner.get(run + "/review-preview")).json()
    assert preview and "WITHHELD_VALUE" not in str(preview)
    assert (await reviewer.get(run + "/review-preview")).status_code == 403
    for share in (True, False, True):
        assert (await owner.post(run + "/reviewer", json={"reviewer_id": "reviewer",
                                                         "share_evidence": share})).status_code == 200
        row = (await reviewer.get(INBOX)).json()[0]
        if share:
            assert row["evidence"] == preview
        else:
            assert "evidence" not in row
            assert (await reviewer.post(path + "/review", json=body)).status_code == 403
    decision = (await reviewer.post(path + "/review", json=body)).json()
    assert decision["reviewer_id"] == "reviewer" and not decision["simulated"]
    assert (await reviewer.get(INBOX)).json() == []
    adr = await owner.get(run + "/record")
    assert "Reviewer reviewer" in adr.text and "PRIVATE notes" in adr.text and "WITHHELD_VALUE" not in adr.text
    audit = (await owner.get("/api/audit/" + path.split("/")[-1])).text
    assert "PRIVATE notes" not in audit and "measure.txt" not in audit and "spoofed" not in audit


async def test_summary_acknowledgement_has_no_approval(people):
    owner, reviewer = people["owner"], people["reviewer"]
    path, run = await trial(owner)
    assert (await owner.post(run + "/reviewer", json={"reviewer_id": "reviewer"})).is_success
    body = dict(action="ACKNOWLEDGE", notes="Request additional measurements", run_id=run.split("/")[-1])
    response = await reviewer.post(path + "/review", json=body)
    assert response.is_success and "No technical approval" in response.json()["meaning"]
    portfolio = (await owner.get("/api/cases", params={"summary": True})).json()
    assert portfolio["items"][0]["meaning"] == response.json()["meaning"]


async def test_authentication_expiry_changes_and_redaction(people, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="court.access")
    async with client() as anon:
        assert (await anon.get("/api/cases")).status_code == 401
        for data in (dict(user_id="owner", access_key="x"*43),
                     dict(user_id="owner", access_key="x"*43, role="ADMIN")):
            result = await anon.post("/api/auth/login", json=data)
            assert result.status_code in {401, 422} and "x"*43 not in result.text + caplog.text
        for _ in range(26):
            result = await anon.post("/api/auth/login", json={"user_id": "owner", "access_key": "x"*43})
        assert result.status_code == 429
    owner = people["owner"]
    path, run = await trial(owner)
    assert (await owner.post(path + "/court/start", headers={"X-Court-Context": "old-tab"})).status_code == 401
    peer = people["peer"]
    assert (await peer.post("/api/auth/logout")).status_code == 200
    assert (await peer.get("/api/auth/me")).status_code == 401
    file = Path(settings.COURT_DIRECTORY)
    rows = json.loads(file.read_text())
    rows[0]["role"] = "REVIEWER"
    file.write_text(json.dumps(rows))
    assert (await owner.get(run + "/record")).status_code == 401
    rows[0]["role"] = "ANALYST"
    file.write_text(json.dumps(rows))
    assert (await owner.get(path)).status_code == 401
    monkeypatch.setattr(auth, "monotonic", lambda: float("inf"))
    assert (await people["other"].get("/api/cases")).status_code == 401


async def test_origin_limits_and_fail_closed_configuration(people, monkeypatch):
    owner = people["owner"]
    for headers in ({"origin": "http://localhost:5173"}, {"host": "wrong.test"}, {"origin": "null"}):
        assert (await owner.get("/api/cases", headers=headers)).status_code == 403
    no_origin = owner.build_request("POST", "/api/cases")
    del no_origin.headers["origin"]
    assert (await owner.send(no_origin)).status_code == 403
    assert (await owner.get("http://court.test/api/cases")).status_code == 403
    async def large():
        for _ in range(10):
            yield b"x" * 262144
    assert (await owner.post("/api/cases", content=large())).status_code == 413
    path = await draft(owner)
    too_big = {"file": ("huge.txt", b"x" * (2**21 + 1))}
    assert (await owner.post(path + "/upload", files=too_big)).status_code == 422
    for name, value in (("COURT_ORIGIN", "http://court.test"), ("LLM_PROVIDER", "openai"),
                        ("LLM_ALLOW_FALLBACK", True), ("DEBUG", True), ("COURT_DIRECTORY", "")):
        with monkeypatch.context() as changes:
            changes.setattr(settings, name, value)
            with pytest.raises((RuntimeError, HTTPException)):
                auth.validate_setup()
    Path(settings.COURT_DIRECTORY).write_text("[]")
    assert (await owner.get(path)).status_code == 503


async def subscribe(http, run, origin=ORIGIN):
    path, run_id = run.split("/runs/")
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    headers = [(b"host", b"court.test"), (b"origin", origin.encode())]
    if auth.COOKIE in http.cookies:
        headers.append((b"cookie", (auth.COOKIE + "=" + http.cookies[auth.COOKIE]).encode()))
    scope = {"type": "websocket", "scheme": "wss", "headers": headers, "path": path + "/ws",
             "query_string": ("run_id=" + run_id).encode()}
    await incoming.put({"type": "websocket.connect"})
    task = asyncio.create_task(app(scope, incoming.get, outgoing.put))
    first = await asyncio.wait_for(outgoing.get(), 3)
    return task, incoming, outgoing, first


async def test_stream_replay_denials_and_revoked_live_delivery(people):
    owner = people["owner"]
    path, run = await trial(owner)
    await owner.post(run + "/reviewer", json={"reviewer_id": "reviewer"})
    async with client() as anon:
        for user, origin in ((anon, ORIGIN), (owner, "https://other.test"), (people["other"], ORIGIN),
                             (people["peer"], ORIGIN), (people["reviewer"], ORIGIN)):
            task, _, _, reply = await subscribe(user, run, origin)
            assert reply["type"] == "websocket.close" and reply["code"] == 1008
            await task
    task, incoming, outgoing, first = await subscribe(owner, run)
    try:
        assert first["type"] == "websocket.accept"
        events = (await owner.get(run)).json()["snapshot"]["events"]
        for seq in range(len(events)):
            msg = json.loads((await asyncio.wait_for(outgoing.get(), 3))["text"])
            assert msg["sequence"] == seq + 1 and msg["run_id"] == run.split("/")[-1]
        await owner.post("/api/auth/logout")
        event = court.CourtEvent(case_id=path.split("/")[-1], run_id=msg["run_id"],
                                 phase="FAILED", sequence=len(events)+1, message="NEVER_SEND")
        await court.broadcast_event(event.case_id, event)
        close = await asyncio.wait_for(outgoing.get(), 3)
        assert close["type"] == "websocket.close" and close["code"] == 1008
    finally:
        await incoming.put({"type": "websocket.disconnect", "code": 1000})
        await task
    assert not court._connections


async def test_no_cross_scope_prompts_or_fallback(people, monkeypatch):
    owner = people["owner"]
    foreign, _ = await trial(people["other"], "OTHER_ORG_CANARY")
    messages = []
    original = provider_scope.MockLLMProvider.generate_text

    async def capture(self, *args, **kwargs):
        messages.extend(m.content for m in kwargs["messages"])
        assert not kwargs.get("model_override")
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(provider_scope.MockLLMProvider, "generate_text", capture)
    assert (await owner.post(foreign + "/court/start")).status_code == 404
    assert not messages
    path, run = await trial(owner, "PERMITTED_QUESTION")
    case = (await owner.get(path)).json()["data"]
    denied = dict(review_mode="full", version=case["version"], provider_scope=case["provider_scope"],
                  included_evidence_ids=case["included_evidence_ids"])
    assert (await owner.post(path + "/confirm", json=denied)).status_code == 409
    assert not messages
    # Exercise the shared provider boundary independently of disabled research routes.
    from app.schemas.entities import DecisionCase
    scoped, mock = provider_scope.for_review(DecisionCase.model_validate(case))
    await mock.generate_text([provider_scope.LLMMessage(role="user", content=scoped.model_dump_json())])
    assert "PERMITTED_QUESTION" in str(messages)
    assert "OTHER_ORG_CANARY" not in str(messages) and "WITHHELD_VALUE" not in str(messages)
    count = len(messages)
    for name, value in (("LLM_PROVIDER", "custom"), ("LLM_ALLOW_FALLBACK", True)):
        with monkeypatch.context() as change:
            change.setattr(settings, name, value)
            change.setattr(provider_scope, "get_llm_provider", lambda: pytest.fail("unexpected destination"))
            assert (await owner.post(path + "/court/start")).status_code == 409
            assert (await owner.post(path + "/what-if", json={})).status_code == 409
    provider = provider_scope.ScopedProvider(provider_scope.get_llm_provider(), provider_scope.describe())
    with pytest.raises(ValueError):
        await provider.generate_text([], model_override="unapproved")
    assert len(messages) == count
    with pytest.raises(PermissionError):
        memory_manager.search_knowledge("anything")
    with pytest.raises(PermissionError):
        memory_manager.get_or_create_case_memory(path)
    with pytest.raises(PermissionError):
        tool_layer.calculate("2+2")


async def test_upgrade_rollback_restore_and_storage(tmp_path, monkeypatch):
    keys = configure(monkeypatch, tmp_path)
    working, rollback, backup, restored = [tmp_path / name for name in
                                             ("working.db", "before.db", "after.db", "restored.db")]

    def use(path):
        engine = create_async_engine("sqlite+aiosqlite:///" + path.as_posix())
        monkeypatch.setattr(database, "engine", engine)
        monkeypatch.setattr(database, "async_session", async_sessionmaker(engine, expire_on_commit=False))
        return engine

    engine = use(working)
    async with engine.begin() as conn:
        old = [table for table in Base.metadata.sorted_tables if table != CaseAccessDB.__table__]
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=old))
        for owner, org in (("owner", "A"), ("anonymous", "default_org")):
            await conn.execute(CaseDB.__table__.insert().values(case_id=owner, title="legacy", problem="legacy",
                               proposed_decision="legacy", created_by=owner, organization_id=org))
    await engine.dispose()
    shutil.copyfile(working, rollback)
    async with app.router.lifespan_context(app), client() as http, client() as other:
        await login(http, "owner", keys["owner"])
        await login(other, "other", keys["other"])
        assert (await http.get("/api/cases")).json() == []
        for name in ("owner", "anonymous"):
            assert (await http.get("/api/cases/" + name)).status_code == 404
        before = perf_counter()
        (path, run), (_, foreign) = await asyncio.gather(trial(http, "ORG_A"), trial(other, "ORG_B"))
        elapsed = perf_counter() - before
        assert "ORG_B" not in (await http.get(run)).text and "ORG_A" not in (await other.get(foreign)).text
        for index in range(18):
            await draft(http, "synthetic " + str(index))
        times = []
        for _ in range(30):
            start = perf_counter()
            response = await http.get("/api/cases?summary=true&limit=20")
            times.append((perf_counter() - start) * 1000)
            assert response.json()["total"] == 19
        record = (await http.get(run + "/record")).content
        assert b"ORG_A" in record
        assert (await http.post(run + "/reviewer", json={"reviewer_id": "reviewer"})).status_code == 200
        async with database.async_session() as db:
            row = await db.get(CaseDB, foreign.split("/")[3])
            row.state = "ANALYZING"
            db.add(CourtRunDB(case_id=row.case_id, owner_id="other", run_id="interrupted",
                              version=row.version, status="RUNNING", input_json=row.data_json, config_json="{}"))
            await db.commit()
    await engine.dispose()
    shutil.copyfile(working, backup)
    rollback_target = tmp_path / "rollback.db"
    shutil.copyfile(rollback, rollback_target)
    assert rollback_target.read_bytes() == rollback.read_bytes()
    with sqlite3.connect(rollback_target) as db:
        assert db.execute("pragma integrity_check").fetchone() == ("ok",)
        assert db.execute("select count(*) from cases").fetchone() == (2,)
        assert not db.execute("select name from sqlite_master where name='case_access'").fetchone()
    db.close()
    shutil.copyfile(backup, restored)
    assert restored.read_bytes() == backup.read_bytes()
    engine = use(restored)
    async with app.router.lifespan_context(app), client() as http, client() as other, client() as reviewer:
        assert not auth.sessions
        await login(http, "owner", keys["owner"])
        await login(other, "other", keys["other"])
        await login(reviewer, "reviewer", keys["reviewer"])
        assert (await http.get(run + "/record")).content == record
        assert (await other.get(run + "/record")).status_code == 404
        assert (await reviewer.get(INBOX)).json()[0]["run_id"] == run.split("/")[-1]
        assert (await other.get(foreign.split("/runs/")[0] + "/runs")).json()["runs"][0]["status"] == "FAILED"
        assert (await http.get("/api/cases/owner")).status_code == 404
    await engine.dispose()
    with sqlite3.connect(restored) as db:
        assert db.execute("pragma integrity_check").fetchone() == ("ok",)
        assert not db.execute("pragma foreign_key_check").fetchall()
    db.close()
    print(f"A25 SQLite bytes={backup.stat().st_size} concurrent_pair_seconds={elapsed:.3f} "
          f"summary_ms_n30_p50={sorted(times)[14]:.2f} p95={sorted(times)[28]:.2f}")


async def test_capacity_and_revocation_during_upload(people, monkeypatch):
    from app import main

    owner = people["owner"]
    path = await draft(owner)
    with monkeypatch.context() as changes:
        changes.setattr(main, "active_reviews", 2)
        assert (await owner.post(path + "/court/start")).status_code == 429
        assert (await owner.post(path + "/what-if", json={})).status_code == 429
        assert (await owner.get(path)).status_code == 200
    assert (await owner.get(path, headers={"X-Court-Context": "stale-tab"})).status_code == 401

    async def stream():
        yield b'{"problem":"delayed",'
        rows = json.loads(Path(settings.COURT_DIRECTORY).read_text())
        Path(settings.COURT_DIRECTORY).write_text(json.dumps(rows[1:]))
        yield b'"proposed_decision":"proposal"}'

    response = await owner.post("/api/cases", content=stream(), headers={"Content-Type": "application/json"})
    assert response.status_code == 401
    async with database.async_session() as db:
        from sqlalchemy import select
        assert len((await db.scalars(select(CaseDB))).all()) == 1
