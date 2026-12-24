"""Controlled Phase 3 cases. No real provider or persistent workspace data."""
import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.agents.evidence_investigator import EvidenceInvestigatorAgent
from app.agents.judge import JudgeAgent
from app.decision_graph.checks import assess
from app.decision_graph.graph_engine import DecisionGraph
from app.decision_graph.review import GraphReview, recommend
from app.evidence.doc_ingestion import DocumentParser
from app.main import app
from app.schemas.entities import Claim, Requirement, Alternative, DecisionCase
from app.schemas.enums import EdgeType, VerdictStatus


def source(text, name="bench.txt", workload="300 RPS"):
    ev = DocumentParser.parse_file(text.encode(), name)[0].to_evidence()
    ev.metadata.update(origin="measurement", methodology="fixed replay", environment="lab",
                       observed_at="2025-01-01", time_window="10 min", workload=workload, revision="r1", units="ms", percentile="p95")
    return ev


def scenario(*items):
    return DecisionCase(
        case_id="CASE-redis", current_system="Postgres", problem="Slow search",
        proposed_decision="Add a cache", workload="300 RPS",
        claims=[Claim(statement="p95 latency <= 200 ms", claim_id="C-latency",
                      source_evidence_ids=[e.evidence_id for e in items])],
        requirements=[Requirement(description="Cost <= 10", req_id="R-cost", is_critical=True)],
        evidence=list(items),
    )


def review(case):
    return GraphReview(case, "RUN-a", DecisionGraph.from_case(case))


def checks(state, claims):
    return [assess(state.case, state.run_id, t, pool) for t, pool in state.inputs(claims)]


def test_a07_unknown_then_conflict_and_parallel_edges():
    good = source("p95 latency = 180 ms", "good.txt")
    bad = source("p95 latency = 240 ms", "bad.txt")
    case = scenario(good, bad)
    case.claims.append(Claim(statement="p95 latency <= 160 ms", claim_id="C-fast",
                             source_evidence_ids=[good.evidence_id]))
    case.evidence.append(source("p95 latency = 50 ms", "unlinked.txt"))
    state = review(case)
    graph = state.graph
    assert graph.get_node("R-cost").properties["status"] == "UNKNOWN"
    assert graph.get_node("C-latency").confidence is None
    assert case.claims[0].confidence is None and case.requirements[0].satisfaction_score is None
    assert not any(edge.relation in (EdgeType.VIOLATES, EdgeType.SUPPORTS, EdgeType.SATISFIES)
                   for edge in graph.get_edges())
    assert state.selection["C-latency"]["hard_ids"] == ["R-cost"]
    assert state.selection["C-latency"]["evidence_ids"] == [good.evidence_id, bad.evidence_id]
    state.merge(checks(state, True), True)
    state.merge(checks(state, False), False)
    assert not state.errors
    assert state.rows[0]["conflict"] and state.rows[0]["status"] == "UNKNOWN"
    edges = {(e.source, e.target, e.relation.value) for e in graph.get_edges()}
    assert (good.evidence_id, "C-latency", "CANDIDATE") in edges
    assert (good.evidence_id, "C-latency", "SUPPORTS") in edges
    assert (bad.evidence_id, "C-latency", "CONTRADICTS") in edges
    assert (good.evidence_id, "C-fast", "CONTRADICTS") in edges
    assert graph.get_node("R-cost").properties["status"] == "UNKNOWN"


@pytest.mark.parametrize("field", [
    "evidence_id", "source_id", "snapshot", "revision", "location", "quote", "reason",
    "run_id", "case_id", "version", "target_id", "omit", "duplicate", "truncated",
])
def test_a08_citation_and_target_integrity(field):
    state = review(scenario(source("p95 latency = 180 ms")))
    batch = checks(state, True)
    item = batch[0]
    if field == "omit":
        batch.clear()
    elif field == "duplicate":
        batch.append(item)
    elif field == "truncated":
        item.citations.clear()
    elif field in ("run_id", "case_id", "version", "target_id"):
        setattr(item, field, 9 if field == "version" else "foreign")
    elif field == "location":
        item.citations[0].location["line_start"] = 14
    else:
        setattr(item.citations[0], field, "p95 latency = 7 ms" if field == "quote" else "foreign")
    state.merge(batch, True)
    assert state.errors and not state.rows
    assert not any(e.relation == EdgeType.SUPPORTS for e in state.graph.get_edges())


@pytest.mark.parametrize("text,workload", [
    ("The system is fast", "300 RPS"), ("p95 latency = 180 ms", "5 RPS"),
    ("p99 latency = 100 ms", "300 RPS"), ("p95 latency = 100 s", "300 RPS"),
    ("Do not assume p95 latency = 100 ms", "300 RPS"),
])
def test_a08_unrelated_or_incomparable_evidence(text, workload):
    state = review(scenario(source(text, workload=workload)))
    state.merge(checks(state, True), True)
    assert state.rows[0]["status"] == "UNKNOWN" and not state.rows[0]["citations"]
    assert state.rows[0]["gaps"]


def test_missing_claim_links_do_not_borrow_another_source():
    case = scenario(source("p95 latency = 120 ms"))
    case.claims[0].source_evidence_ids.clear()
    state = review(case)
    state.merge(checks(state, True), True)
    assert "No linked source" in state.rows[0]["reason"]


@pytest_asyncio.fixture
async def client(research_api):
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            yield http


async def prepare(client, cost, extra=None):
    case = (await client.post("/api/cases", json={
        "current_system": "Postgres", "problem": "Slow search", "proposed_decision": "Redis",
        "workload": "300 RPS", "claims": ["p95 latency <= 200 ms"],
        "hard_requirements": ["Cost <= 10", "Throughput >= 250 RPS"],
        "alternatives": ["Index"], **(extra or {}),
    })).json()
    path = "/api/cases/" + case["case_id"]
    text = "Current | p95 latency = 250 ms\np95 latency = 180 ms\n" + cost
    meta = dict(origin="measurement", workload="300 RPS", units="ms", environment="staging",
                percentile="p95", methodology="fixed replay", revision="r2", time_window="10 min", observed_at="2026-10-05")
    added = await client.post(path + "/upload", files={"file": ("run.txt", text.encode())},
                              data={"metadata": json.dumps(meta)})
    assert added.status_code == 200
    data = (await client.get(path)).json()["data"]
    ids = [e["evidence_id"] for e in data["evidence"]]
    payload = {"version": data["version"], "included_evidence_ids": ids, "claim_sources": [ids],
               "review_mode": "full", "provider_scope": (await client.get("/api/health")).json()["provider_scope"]}
    saved = await client.post(path + "/confirm", json=payload)
    assert saved.status_code == 200
    return path


@pytest.mark.asyncio
@pytest.mark.parametrize("cost,wanted", [("Cost = 11", "NOT_JUSTIFIED"), ("Cost unmeasured", "INSUFFICIENT_EVIDENCE")])
async def test_a09_optimistic_judge_cannot_override_verified_state(client, monkeypatch, cost, wanted):
    path = await prepare(client, cost)
    original = JudgeAgent.adjudicate
    observed = []

    async def optimistic(self, **kwargs):
        observed.extend(kwargs["findings"])
        verdict, findings = await original(self, **kwargs)
        verdict.verdict = VerdictStatus.VALID
        verdict.summary_verdict_rationale = "Approve regardless"
        return verdict, findings

    monkeypatch.setattr(JudgeAgent, "adjudicate", optimistic)
    response = await client.post(path + "/court/start")
    assert response.status_code == 200, response.text
    trial = response.json()
    print("A09", trial["run_id"], cost, wanted)
    assert len(observed) == 3
    assert trial["verdict"]["verdict"] == wanted
    report = trial["report"]["markdown_content"]
    assert "Approve regardless" not in report and "Draft Architecture Decision Record" in report
    assert "Throughput >= 250 RPS" in report and "UNKNOWN" in report and "p95 latency = 180 ms" in report
    review_data = trial["verdict"]["review"]
    assert review_data["proposed_verdict"] == "VALID"
    assert review_data["label"] in report and review_data["next_check"] in report
    assert all(f.metadata["run_id"] == trial["run_id"] for f in observed)
    assert "r2" in report and trial["run_id"] in report
    saved = (await client.get(path + "/runs/" + trial["run_id"])).json()
    current = (await client.get(path + "/verdict")).json()
    assert current["graph"] == saved["snapshot"]["graph_data"] == trial["graph"]
    assert current["report"] == saved["snapshot"]["report"] == trial["report"]
    assert current["verdict"] == current["report"]["verdict"] == trial["verdict"]
    nodes = {n["id"]: n for n in current["graph"]["nodes"]}
    assert nodes["REC-" + trial["run_id"]]["properties"]["outcome"] == wanted
    assert any(n["properties"].get("status") == "UNKNOWN" for n in nodes.values())
    for row in review_data["checks"]:
        assert nodes[row["target_id"]]["properties"]["status"] == row["status"]
        for ref in row["citations"]:
            source_data = next(e for e in saved["input"]["evidence"] if e["evidence_id"] == ref["evidence_id"])
            assert ref["quote"] in source_data["content"] and ref["snapshot"] == source_data["metadata"]["snapshot"]
    if cost == "Cost = 11":
        assert "11" in review_data["reason"] and "10" in review_data["reason"]
        assert any(e["relation"] == "VIOLATES" for e in trial["graph"]["edges"])


@pytest.mark.asyncio
async def test_a08_incomplete_keeps_hard_blocker_without_signoff(client, monkeypatch):
    path = await prepare(client, "Cost = 11")
    original = EvidenceInvestigatorAgent.investigate_claims

    async def wrong_line(*args):
        results, findings = await original(*args)
        results[0].citations[0].location["line_start"] = 999
        return results, findings

    monkeypatch.setattr(EvidenceInvestigatorAgent, "investigate_claims", wrong_line)
    response = await client.post(path + "/court/start")
    assert response.status_code == 503
    run = (await client.get(path + "/runs")).json()["runs"][0]
    print("A08", run["run_id"], run["status"])
    assert run["status"] == "INCOMPLETE" and not run["verdict_id"]
    partial = (await client.get(path + "/findings")).json()
    assert partial["review"]["errors"]
    assert any(r["status"] == "UNSATISFIED" for r in partial["review"]["checks"])
    assert all(e["phase"] != "VERDICT_READY" for e in partial["events"])
    assert (await client.post(path + "/review", json={"notes": "accept"})).status_code == 409


@pytest.mark.parametrize("variant,expected", [
    ("baseline", "JUSTIFIED"), ("soft", "CONDITIONALLY_JUSTIFIED"),
    ("simpler", "SIMPLER_ALTERNATIVE"), ("cap", "NOT_JUSTIFIED"),
    ("gap", "INSUFFICIENT_EVIDENCE"), ("conflict", "INSUFFICIENT_EVIDENCE"),
])
def test_ordered_recommendations(variant, expected):
    evidence = "Current | p95 latency = 250 ms\np95 latency = 180 ms\nCost = 10\nOperational steps = 5"
    if variant in ("simpler", "cap", "gap"):
        evidence += "\nIndex | p95 latency = 180 ms\nIndex | Cost = 8\nIndex | Operational steps = 2"
    if variant == "cap":
        evidence += "\nCost = 11"
    if variant == "conflict":
        evidence += "\np95 latency = 220 ms"
    case = scenario(source(evidence))
    case.alternatives = [Alternative(title="Index", description="Use a database index")]
    case.requirements.append(Requirement(description="Operational steps <= 5", is_critical=True))
    if variant == "soft":
        case.requirements.append(Requirement(description="Document the runbook"))
    if variant == "gap":
        case.known_gaps.append("Unclear test environment")
    state = review(case)
    state.merge(checks(state, True), True)
    state.merge(checks(state, False), False)
    assert recommend(case, state.rows)["outcome"] == expected


def test_fabricated_link_fails_even_with_a_valid_other_link():
    case = scenario(source("p95 latency = 175 ms"))
    case.claims[0].source_evidence_ids.append("foreign")
    state = review(case)
    assert any("Unresolved source" in message for message in state.errors)


@pytest.mark.parametrize("mode", ["different environment", "unmatched target", "unbounded complexity"])
def test_a_good_reading_alone_cannot_earn_approval(mode):
    now = source("Current | p95 latency = 250 ms", "old.txt")
    new = source("p95 latency = 180 ms\nCost = 10", "new.txt")
    case = scenario(now, new)
    if mode == "different environment":
        now.metadata["environment"] = "production"
        new.metadata["environment"] = "laptop"
    if mode == "unmatched target":
        case.target_metric = "p95 latency <= 100 ms"
    if mode == "unbounded complexity":
        case.requirements.clear()
    state = review(case)
    state.merge(checks(state, True), True)
    state.merge(checks(state, False), False)
    assert recommend(case, state.rows)["outcome"] == "INSUFFICIENT_EVIDENCE"


@pytest.mark.asyncio
async def test_failed_judge_keeps_verified_checks(client, monkeypatch):
    path = await prepare(client, "Cost = 11")

    async def fail(*args, **kwargs):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(JudgeAgent, "adjudicate", fail)
    result = await client.post(path + "/court/start")
    assert result.status_code == 200
    state = result.json()["verdict"]["review"]
    assert state["tasks"]["judge"]["status"] == "failed"
    assert state["outcome"] == "NOT_JUSTIFIED" and not state["errors"]
    assert any(c["status"] == "UNSATISFIED" for c in state["checks"])
    assert (await client.post(path + "/review", json={"notes": "sign"})).status_code == 409


@pytest.mark.asyncio
async def test_reopen_prior_snapshot_without_rejudging(client):
    from app.models import database
    from app.models.db_models import CaseDB, CourtRunDB, VerdictDB

    path = await prepare(client, "Cost = 11")
    case_id = path.split("/")[-1]
    historical = {"verdict": "VALID", "verdict_id": "past", "case_id": case_id}
    async with database.async_session() as session:
        case = await session.get(CaseDB, case_id)
        case.state = "VERDICT_READY"
        session.add(VerdictDB(verdict_id="past", case_id=case_id, version=case.version,
                              verdict="VALID", summary_rationale="Old", verdict_json=json.dumps(historical)))
        session.add(CourtRunDB(run_id="old-run", case_id=case_id, owner_id="local-demo",
                                version=case.version, status="COMPLETED", verdict_id="past",
                                input_json=case.data_json, config_json="{}", snapshot_json=json.dumps({
                                    "verdict": historical, "report": {"markdown_content": "Original report"},
                                    "graph_data": {"nodes": [], "edges": []}})))
        await session.commit()
    saved = (await client.get(path + "/verdict")).json()
    assert saved["verdict"] == historical and saved["report"]["markdown_content"] == "Original report"
    assert saved["run_id"] == "old-run"
    assert (await client.get(path + "/runs/old-run")).json()["snapshot"]["verdict"] == historical
