"""Phase 6. Only synthetic reviews, local ASGI and disposable SQLite."""
import asyncio
import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agents.case_analyst import CaseAnalystAgent
from app.decision_graph.graph_engine import DecisionGraph
from app.main import app
from app.models import database

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def client():
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            yield http


async def draft(client, title="Measure spending"):
    response = await client.post("/api/cases", json={
        "problem": title, "proposed_decision": "Add a cache", "claims": ["Cost <= 10"],
        "hard_requirements": ["Cost <= 10"]})
    assert response.status_code == 201
    return "/api/cases/" + response.json()["case_id"]


async def confirm(client, path, include=True):
    item = (await client.get(path)).json()
    ids = [e["evidence_id"] for e in item["data"]["evidence"] if "PRIVATE" not in e["content"]]
    result = await client.post(path + "/confirm", json={
        "version": item["version"], "included_evidence_ids": ids if include else [],
        "claim_sources": [ids[:1] if include else []],
        "provider_scope": (await client.get("/api/health")).json()["provider_scope"]})
    assert result.status_code == 200


async def start(client, path):
    response = await client.post(path + "/court/start")
    assert response.status_code == 200, response.text
    return response.json()


async def test_a16_portfolio_uses_summaries(client, monkeypatch):
    assert (await client.get("/api/cases?summary=true")).json()["total"] == 0
    for name in ("One", "Two", "Three"):
        await draft(client, name)
    monkeypatch.setattr(DecisionGraph, "from_case", lambda *args: pytest.fail("rebuilt a graph"))
    pages = [(await client.get(f"/api/cases?summary=true&offset={i}&limit=2")).json() for i in (0, 2)]
    items = pages[0]["items"] + pages[1]["items"]
    assert [len(p["items"]) for p in pages] == [2, 1]
    assert len({i["case_id"] for i in items}) == 3
    assert pages[0]["counts"] == {"DRAFT": 3}
    assert all("data" not in item and "graph" not in item for item in items)
    assert (await client.get("/api/cases?summary=true&limit=101")).status_code == 422


async def subscribe(path, run_id, after):
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    scope = {"type": "websocket", "path": path + "/ws", "scheme": "ws",
             "query_string": f"run_id={run_id}&after={after}".encode(),
             "headers": [(b"origin", b"http://127.0.0.1:5173")]}
    await incoming.put({"type": "websocket.connect"})
    task = asyncio.create_task(app(scope, incoming.get, outgoing.put))
    reply = await asyncio.wait_for(outgoing.get(), 3)
    return task, incoming, outgoing, reply


async def test_a16_active_replay_and_case_isolation(client, monkeypatch):
    path, other = await draft(client), await draft(client, "Another case")
    await confirm(client, path)
    entered, release = asyncio.Event(), asyncio.Event()
    original = CaseAnalystAgent.analyze

    async def pause(*args):
        entered.set()
        await release.wait()
        return await original(*args)

    monkeypatch.setattr(CaseAnalystAgent, "analyze", pause)
    pending = asyncio.create_task(start(client, path))
    await asyncio.wait_for(entered.wait(), 4)
    try:
        run = (await client.get(path + "/runs")).json()["runs"][0]["run_id"]
        for _ in range(50):
            data = (await client.get(path + "/runs/" + run)).json()
            if data["snapshot"].get("events"):
                break
            await asyncio.sleep(.02)
        assert data["snapshot"]["events"][1]["data"]["roles"]["case_analyst"] == "running"
        bad, _, _, reply = await subscribe(other, run, 1)
        assert reply["type"] == "websocket.close"
        await bad
        task, inbox, outbox, reply = await subscribe(path, run, 1)
        assert reply["type"] == "websocket.accept"
        first = json.loads((await asyncio.wait_for(outbox.get(), 3))["text"])
        assert first["sequence"] == 2
    finally:
        release.set()
    await pending
    await inbox.put({"type": "websocket.disconnect", "code": 1000})
    await task
    received = [first]
    while not outbox.empty():
        received.append(json.loads(outbox.get_nowait()["text"]))
    snapshot = (await client.get(path + "/runs/" + run)).json()["snapshot"]
    assert received == snapshot["events"][1:]
    assert [e["sequence"] for e in received] == list(range(2, len(received) + 2))
    assert all(e["run_id"] == run and e["case_id"] == path.split("/")[-1] for e in received)
    assert received[-1]["data"]["roles"] == {k: v["status"] for k, v in snapshot["verdict"]["review"]["tasks"].items()}


async def test_a16_failed_role(client, monkeypatch):
    path = await draft(client)
    await confirm(client, path)

    async def fail(*args):
        raise RuntimeError("PRIVATE")

    monkeypatch.setattr(CaseAnalystAgent, "analyze", fail)
    assert (await client.post(path + "/court/start")).status_code == 503
    info = (await client.get(path + "/findings")).json()
    assert info["events"][-1]["data"]["roles"]["case_analyst"] == "failed"
    assert "PRIVATE" not in str(info)
    assert (await client.get(path + "/runs/" + info["run_id"] + "/record")).status_code == 409


@pytest.mark.parametrize("action", ["ACCEPT", "MODIFY", "REJECT"])
async def test_a17_explicit_current_decision_and_new_version(client, action):
    path = await draft(client)
    body = dict(action=action, notes="PRIVATE notes", reviewer_id="spoofed")
    assert (await client.post(path + "/review", json=body)).status_code == 409
    await confirm(client, path)
    first, latest = await start(client, path), await start(client, path)
    key = latest["run_id"]
    for stale in ({}, {"run_id": first["run_id"]}, {"run_id": key, "version": 1},
                  {"run_id": key, "verdict_id": first["verdict_id"]}):
        assert (await client.post(path + "/review", json={**body, **stale})).status_code == 409
    body["run_id"] = key
    assert (await client.post(path + "/review", json={"notes": "ok", "run_id": key})).status_code == 422
    if action != "ACCEPT":
        assert (await client.post(path + "/review", json={**body, "override_reason": " "})).status_code == 422
        body["override_reason"] = "PRIVATE reason"
    result = (await client.post(path + "/review", json=body)).json()
    assert result["reviewer_id"] == "local-demo" and result["simulated"] and result["reviewed_at"]
    assert result["action"] == action and result["run_id"] == key
    if action == "ACCEPT":
        assert "No technical approval" in result["meaning"]
    assert (await client.post(path + "/review", json=body)).status_code == 409
    upload = await client.post(path + "/upload", files={"file": ("new.txt", b"Cost = 4")})
    assert upload.status_code == 200
    assert (await client.get(path)).json()["state"] == "DRAFT"
    assert (await client.post(path + "/review", json=body)).status_code == 409
    prior = (await client.get(path + "/runs/" + key)).json()
    assert prior["snapshot"]["verdict"] == latest["verdict"]
    assert prior["human_review"]["review_id"] == result["review_id"]
    assert not prior["input"]["evidence"]
    audit = (await client.get("/api/audit/" + latest["case_id"])).text
    assert "PRIVATE" not in audit and "spoofed" not in audit and "TRIAL_REPEATED" in audit


async def test_a17_correct_link_in_new_version(client):
    path = await draft(client)
    await client.post(path + "/upload", files={"file": ("one.txt", b"Cost = 15")})
    await confirm(client, path)
    result = await start(client, path)
    prior = path + "/runs/" + result["run_id"]
    original = (await client.get(prior)).json()
    item = original["input"]
    claim = item["claims"][0]
    source = claim["source_evidence_ids"][0]
    payload = dict(version=item["version"], claim_sources=[[]], included_evidence_ids=[source],
                   provider_scope=item["provider_scope"])
    saved = (await client.post(path + "/confirm", json=payload)).json()
    assert saved["version"] == item["version"] + 1 and not saved["data"]["claims"][0]["source_evidence_ids"]
    assert (await client.post(path + "/confirm", json=payload)).status_code == 409
    history = (await client.get("/api/audit/" + item["case_id"])).json()
    link = next(e["details"] for e in history if e["event_type"] == "LINK_REMOVED")
    assert link == {"version": saved["version"], "target_id": claim["claim_id"], "evidence_id": source}
    assert (await client.get(prior)).json() == original


async def test_a18_reopen_two_records_in_fresh_worker(tmp_path, monkeypatch):
    url = "sqlite+aiosqlite:///" + (tmp_path / "records.db").as_posix()
    for i in range(2):
        engine = create_async_engine(url)
        monkeypatch.setattr(database, "engine", engine)
        monkeypatch.setattr(database, "async_session", async_sessionmaker(engine, expire_on_commit=False))
        try:
            async with app.router.lifespan_context(app):
                async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
                    if i == 0:
                        path = await draft(http)
                        other = await draft(http)
                        for name, data in [("a", b"Cost = 8"), ("b", b"Cost = 15"), ("c", b"PRIVATE")]:
                            assert (await http.post(path + "/upload", files={"file": (name + ".txt", data)})).status_code == 200
                        await confirm(http, path)
                        before = await start(http, path)
                        first = path + "/runs/" + before["run_id"]
                        assert (await http.post(path + "/review", json=dict(
                            run_id=before["run_id"], action="REJECT", notes="First review",
                            override_reason="Check scope"))).status_code == 200
                        record = (await http.get(first + "/record")).text
                        await confirm(http, path, False)
                        after = await start(http, path)
                    else:
                        for trial in (before, after):
                            key = trial["run_id"]
                            item = await http.get(path + "/runs/" + key)
                            assert "PRIVATE" not in item.text
                            data = item.json()
                            saved = data["snapshot"]
                            exported = await http.get(path + "/runs/" + key + "/record")
                            assert "attachment" in exported.headers["content-disposition"]
                            assert exported.text == data["record"] and key in exported.text
                            assert saved["verdict"] == trial["verdict"] and saved["findings"] and saved["arguments"]
                            assert "PRIVATE" not in exported.text and "DEMO" in exported.text
                            assert (await http.get(other + "/runs/" + key + "/record")).status_code == 404
                            if trial == before:
                                assert record == exported.text and "First review" in record and "UNRESOLVED" in record
                                assert "Cost = 15" in record and "Check scope" in record
                            else:
                                assert "First review" not in exported.text and "Cost = 15" not in exported.text
                        events = (await http.get("/api/audit/" + before["case_id"])).json()
                        assert {"TARGET_CHECKED", "DISPUTE_EXAMINED", "RECORD_EXPORTED"} <= {e["event_type"] for e in events}
        finally:
            await engine.dispose()
