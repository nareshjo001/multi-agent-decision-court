"""Phase 7 controlled reviews with real selection, checks, policy and disposable storage."""
import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.decision_graph import incremental_engine as engine, review

pytestmark = pytest.mark.asyncio
LATENCY = "p95 latency <= 100 ms"


@pytest_asyncio.fixture
async def client():
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            yield http


async def upload(http, path, value, replace=None):
    options = {}
    if replace:
        options.update(replace_id=replace, version=(await http.get(path)).json()["version"])
    latency = "latency" in value
    meta = dict(origin="measurement", revision="v2" if replace else "v1",
                environment="test", methodology="fixed replay", observed_at="2025-12-01",
                time_window="10 min", workload="300 RPS", units="ms", percentile="p95") if latency else {}
    args = dict(files={"file": ("bench.txt", value)}, data={"metadata": json.dumps(meta)})
    preview = await http.post(path + "/upload", params={**options, "preview": True}, **args)
    assert preview.status_code == 200, preview.text
    options.update(snapshot=preview.json()["snapshot"], version=preview.json()["version"])
    result = await http.post(path + "/upload", params=options, **args)
    assert result.status_code == 200, result.text
    item = (await http.get(path)).json()
    return item["data"]["evidence"][-1]["evidence_id"]


async def confirm(http, path, link=None, omit=()):
    item = (await http.get(path)).json()
    ids = [e["evidence_id"] for e in item["data"]["evidence"] if e["evidence_id"] not in omit]
    links = [[link]] if link else [[]]
    response = await http.post(path + "/confirm", json={
        "version": item["version"], "included_evidence_ids": ids,
        "claim_sources": links, "provider_scope": (await http.get("/api/health")).json()["provider_scope"]})
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def trial(http, path, full=False):
    res = await http.post(path + "/court/start", params={"full": full})
    assert res.status_code == 200, res.text
    result = res.json()
    state = result["verdict"]["review"]
    assert "Recomputed" in result["report"]["markdown_content"]
    assert state["run_id"] == result["run_id"]
    return state


async def baseline(http, measured=True):
    response = await http.post("/api/cases", json=dict(
        problem="Slow reads", proposed_decision="Add Redis", workload="300 RPS",
        claims=[LATENCY], hard_requirements=[LATENCY, "Cost <= 10"], target_metric=LATENCY,
        assumptions=["Cache fits in RAM"]))
    path = "/api/cases/" + response.json()["case_id"]
    await upload(http, path, "Cost = 8")
    src = await upload(http, path, "p95 latency = 90 ms") if measured else None
    case = await confirm(http, path, src)
    return path, case, src, await trial(http, path)


def facts(state):
    checks = [{k: v for k, v in r.items() if k not in ("version", "run_id")} for r in state["checks"]]
    return checks, state["outcome"], state["reason"], state["unknowns"], state["options"]


@pytest.mark.parametrize("edit", ["contradiction", "replace", "remove", "new_support", "unrelated"])
async def test_a19_a21(client, edit, monkeypatch):
    path, case, src, first = await baseline(client, edit != "new_support")
    cost = case["requirements"][1]["req_id"]
    key = case["claims"][0]["claim_id"]
    if edit == "remove":
        await confirm(client, path, omit=[src])
    else:
        value = {"new_support": "p95 latency = 90 ms", "unrelated": "Theme color green"}.get(
            edit, "p95 latency = 140 ms")
        added = await upload(client, path, value, src if edit == "replace" else None)
        if edit == "replace":
            assert (await client.get(path)).json()["data"]["claims"][0]["source_evidence_ids"] == [added]
        await confirm(client, path, added if edit == "replace" else src)

    seen = []
    assess = review.assess

    def observe(*args):
        result = assess(*args)
        seen.append(result.target_id)
        return result

    monkeypatch.setattr(review, "assess", observe)
    result = await trial(client, path)
    impact = result["impact"]
    assert impact["baseline"] == first["run_id"]
    assert cost in impact["reused"] and cost not in seen, impact
    row = next(r for r in result["checks"] if r["target_id"] == key)
    if edit == "unrelated":
        assert not seen and facts(first) == facts(result)
    else:
        assert key in seen and "policy" in impact["affected"] and impact["findings"]
        assert row["status"] == {"contradiction": "UNKNOWN", "remove": "UNKNOWN",
                                 "replace": "CONTRADICTED", "new_support": "SUPPORTED"}[edit]
        if edit == "remove":
            assert not row["citations"] and [src, key] in impact["paths"]
        if edit == "contradiction":
            assert row["conflict"] and [added, key] in impact["paths"] and result["disputes"]
    seen.clear()
    full = await trial(client, path, True)
    assert cost in seen and key in seen and not full["impact"]["reused"]
    assert facts(result) == facts(full)


async def test_a21_fallback_and_cycle(client, monkeypatch):
    assert engine.downstream(["a"], {"a": ["b"]}, {"b": ["a", "c"]}) == {"a", "b", "c"}
    path, case, src, first = await baseline(client)
    assert all(c["prompt_hash"] for c in first["calls"] if c["status"] == "complete")
    monkeypatch.setattr(engine, "POLICY_VERSION", "different")
    changed = await trial(client, path)
    assert changed["impact"]["mode"] == "full" and not changed["impact"]["reused"]
    assert facts(first) == facts(changed)
    from app.api import court
    changed["checks"][0]["citations"].clear()
    monkeypatch.setattr(court, "baseline_review", lambda run: changed)
    assert (await trial(client, path))["impact"]["mode"] == "full"


async def test_a20_isolation(client):
    path, case, src, first = await baseline(client)
    run = path + "/runs/" + first["run_id"]
    before = (await client.get(run)).json()
    targets = (await client.get(run + "/scenarios")).json()["targets"]
    changes = {}
    for kind, value in [("requirement", "80"), ("workload", "600"), ("assumption", "Cache is remote"),
                        ("evidence", "unavailable")]:
        target = next(t.copy() for t in targets if t["kind"] == kind and
                      (kind != "evidence" or t["target_id"] == src))
        target.pop("label")
        proposal = dict(**target, version=first["version"], run_id=first["run_id"], proposed=value, confirmed=True)
        response = await client.post(path + "/what-if", json=proposal)
        assert response.status_code == 200, response.text
        item = changes[kind] = response.json()
        state = item["result"]["verdict"]["review"]
        assert item["scenario_id"] == state["run_id"] != first["run_id"]
        assert state["impact"]["baseline"] == first["run_id"]
        assert "Hypothetical only" in item["result"]["report"]["markdown_content"]
        assert (await client.get(run + "/scenarios/" + item["scenario_id"])).json() == item
        if kind == "requirement":
            assert state["outcome"] == "NOT_JUSTIFIED" and "80" in state["reason"]
            assert item["original_label"] == LATENCY == item["input"]["claims"][0]["statement"]
            assert item["input"]["target_metric"] == "p95 latency <= 80 ms"
        elif kind == "workload":
            assert item["input"]["workload"] == "600 RPS"
            assert state["selection"][case["claims"][0]["claim_id"]]["conditions"]["workload"] == "600 RPS"
            assert state["outcome"] == "INSUFFICIENT_EVIDENCE" and state["impact"]["reused"]
            assert any("workload" in gap for gap in state["unknowns"])
        elif kind == "assumption":
            assert value in state["open_assumptions"]
        else:
            assert src not in item["input"]["included_evidence_ids"]
            assert not item["input"]["claims"][0]["source_evidence_ids"]
    assert len((await client.get(run + "/scenarios")).json()["scenarios"]) == 4
    assert len((await client.get(path + "/runs")).json()["runs"]) == 1
    assert (await client.get(run)).json() == before
    adopt = run + "/scenarios/" + changes["workload"]["scenario_id"] + "/adopt"
    draft = (await client.post(adopt)).json()
    assert draft["version"] == case["version"] + 1 and not draft["data"]["confirmed"]
    assert draft["data"]["workload"] == "600 RPS" and draft["state"] == "DRAFT"
    assert (await client.post(adopt)).status_code == 409
    assert (await client.get(run)).json() == before


async def test_a20_clarification(client):
    path, case, src, first = await baseline(client)
    run = path + "/runs/" + first["run_id"]
    base = dict(run_id=first["run_id"], version=first["version"], kind="workload", target_id="workload",
                original="300", proposed="600", units="RPS", confirmed=True)
    for invalid in [dict(condition="double traffic"), dict(confirmed=False), dict(units="ms"), dict(original="200"),
                    dict(target_id="missing"), dict(proposed="-4"), dict(proposed="600 s"), dict(proposed="0")]:
        res = await client.post(path + "/what-if", json={**base, **invalid})
        assert res.status_code == 422 and res.json()["detail"]
    assert (await client.post(path + "/what-if", json={**base, "version": 1})).status_code == 409
    assert not (await client.get(run + "/scenarios")).json()["scenarios"]


async def test_a21_unverified_inputs_force_full_review(client, monkeypatch):
    from app.api import court
    path, _, _, old = await baseline(client)
    old["dependencies"]["covered"] = False
    old["signature"] = engine.signature(old)
    monkeypatch.setattr(court, "baseline_review", lambda run: old)
    result = await trial(client, path)
    assert "coverage" in result["impact"]["reason"]
    assert not result["impact"]["reused"]
    old["dependencies"]["covered"] = True
    old["tasks"]["requirement_validator"]["status"] = "failed"
    old["signature"] = engine.signature(old)
    result = await trial(client, path)
    assert not result["impact"]["reused"]
    assert "verified" in result["impact"]["reason"]


async def test_a20_withheld_source_and_scope(client, monkeypatch):
    from app.api import court
    path, _, src, _ = await baseline(client)
    hidden = await upload(client, path, "DO NOT SHARE")
    await confirm(client, path, src, [hidden])
    first = await trial(client, path)
    run = path + "/runs/" + first["run_id"]
    review_result = await client.post(path + "/review", json=dict(
        action="ACCEPT", notes="Keep this record", run_id=first["run_id"]))
    assert review_result.status_code == 200
    saved = (await client.get(run)).json()
    args = dict(run_id=first["run_id"], version=first["version"], kind="evidence", target_id=hidden,
                original="available", proposed="unavailable", units="availability", confirmed=True)
    assert (await client.post(path + "/what-if", json=args)).status_code == 422
    args["target_id"] = src
    response = await client.post(path + "/what-if", json=args)
    assert response.status_code == 200 and "DO NOT SHARE" not in response.text
    item = response.json()
    other = path + "/runs/" + first["impact"]["baseline"] + "/scenarios/" + item["scenario_id"]
    assert (await client.get(other)).status_code == 404

    async def fail(*args, **kwargs):
        raise RuntimeError("secret provider error")

    monkeypatch.setattr(court.CourtOrchestrator, "execute_court_session", fail)
    res = await client.post(path + "/what-if", json=args)
    assert res.status_code == 503 and "secret" not in res.text
    assert len((await client.get(run + "/scenarios")).json()["scenarios"]) == 1
    assert (await client.get(run)).json() == saved
    assert saved["human_review"] and "Keep this record" in saved["record"]


async def test_a19_stale_replacement_rejected(client):
    path, case, src, _ = await baseline(client)
    for params in ({"replace_id": src}, {"replace_id": src, "version": case["version"] - 1},
                   {"replace_id": "absent", "version": case["version"]}):
        result = await client.post(path + "/upload", files={"file": ("new.txt", "Cost = 5")},
                                   params={**params, "preview": True})
        assert result.status_code in (409, 422)
    assert (await client.get(path)).json()["data"] == case
