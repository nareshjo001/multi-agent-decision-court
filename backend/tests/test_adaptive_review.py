"""Phase 5 acceptance cases. Synthetic records, local models and in-memory API only."""
import asyncio
import json

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents.assumption_auditor import AssumptionAuditorAgent
from app.agents.evidence_investigator import EvidenceInvestigatorAgent
from app.agents.defense import DefenseAgent
from app.agents.logic_analyst import LogicAnalystAgent
from app.agents.prosecution import ProsecutionAgent
from app.agents.requirement_validator import RequirementValidatorAgent
from app.config import settings
from app.evidence.doc_ingestion import DocumentParser
from app.main import app
from app.orchestration.court_orchestrator import CourtOrchestrator, IncompleteCourt
from app.schemas.entities import Alternative, Assumption, Claim, DecisionCase, Requirement
from app.services.llm_provider import MockLLMProvider


def source(key, text, **meta):
    source = DocumentParser.parse_file(text.encode(), key + ".txt")[0].to_evidence()
    source.evidence_id = key
    source.metadata.update(meta)
    return source


def make_case(proposal, claims, evidence=(), hard=()):
    return DecisionCase(review_mode="full", case_id="CASE-5", version=7, intake_version=2, confirmed=True,
                        problem="Keep the service dependable", current_system="In-process worker",
                        proposed_decision=proposal, workload="300 RPS",
                        claims=[Claim(claim_id=f"C-{i:02}", statement=s) for i, s in enumerate(claims)],
                        requirements=[Requirement(req_id=f"R-{i}", description=s, is_critical=True)
                                      for i, s in enumerate(hard)],
                        evidence=list(evidence), included_evidence_ids=[e.evidence_id for e in evidence])


def routine():
    return make_case("Patch the current runtime", ["Cost <= 10"],
                     [source("E-cost", "Current | Cost = 12\nCost = 8")])


def disputed():
    meta = dict(origin="measurement", workload="300 RPS", percentile="p95", units="ms", time_window="5 min")
    yes = source("E-good", "p95 latency = 120 ms", **meta, revision="v2", environment="lab",
                 observed_at="2026-01-02", methodology="warm")
    no = source("E-bad", "p95 latency = 250 ms", **meta, revision="v1", environment="staging",
                observed_at="2026-01-01", methodology="cold")
    cost = source("E-cost", "Cost = 4")
    case = make_case("Deploy a distributed cache",
                     [f"Cost <= {i}" for i in range(10, 21)] + ["p95 latency <= 200 ms"],
                     [yes, no, cost])
    case.claims[-1].source_evidence_ids = [yes.evidence_id]
    case.claims[-1].is_core_decision_claim = True
    return case


def restart_case(simple=0, proposed=100):
    measured = source("E-restart", "\n".join([
        "Current | Restart survival = 0%", f"Local retry | Restart survival = {simple}%",
        f"Proposal | Restart survival = {proposed}%"]), origin="measurement", units="%",
        workload="300 RPS", environment="staging", time_window="10 min", observed_at="2026-01-01",
        methodology="count completed jobs after process restart")
    ops = source("E-ops", "Operational steps = 5\nLocal retry | Operational steps = 2\n"
                 "Cost = 9\nLocal retry | Cost = 3\nCurrent | Cost = 1")
    case = make_case("Add a durable queue", ["Restart survival >= 100%"], [measured, ops],
                     ["Restart survival >= 100%", "Operational steps <= 6", "Cost <= 10"])
    case.alternatives = [Alternative(title="Local retry", description="Keep jobs in process")]
    return case


async def execute(case, name="test"):
    return await CourtOrchestrator(MockLLMProvider("offline")).execute_court_session(case, "RUN-" + name)


@pytest.mark.asyncio
async def test_a13_graph_routes_and_order():
    basic = await execute(routine(), "routine")
    tasks = basic.verdict.review["tasks"]
    assert not basic.arguments and not basic.cross_examinations
    assert [call["role"] for call in basic.verdict.review["calls"]] == ["judge"]
    for role in ("prosecution", "defense", "cross_examiner", "reconciliation", "theory_analyst", "decomposer"):
        assert tasks[role]["status"] == "skipped" and tasks[role]["reason"]
    assert all(t["status"] in {"skipped", "complete"} for t in tasks.values())
    assert all(not t["required"] or t["status"] == "complete" for t in tasks.values())
    assert not any(e.phase == "DEBATING" for e in basic.events)
    case = disputed()
    first = await execute(case.model_copy(deep=True), "twelve")
    case.claims.reverse()
    case.evidence.reverse()
    second = await execute(case, "reversed")
    for trial in (first, second):
        review = trial.verdict.review
        assert len(review["checks"]) == 12 and review["disputes"][0]["target_id"] == "C-11"
        assert review["tasks"]["cross_examiner"]["requires"] == ["reconciliation"]
        assert all(t["version"] == 7 and t["reason"] for t in review["tasks"].values())
        assert {t.target_claim_id for t in trial.cross_examinations} == {"C-11"}
        assert review["checks"][-1]["conflict"] and review["outcome"] == "INSUFFICIENT_EVIDENCE"
        assert "E-good" in trial.report.markdown_content and "E-bad" in trial.report.markdown_content
        assert any(edge["source"] == "E-bad" and edge["target"] == "C-11"
                   and edge["relation"] == "CONTRADICTS" for edge in trial.graph_data["edges"])
        assert all(f.metadata["version"] == 7 and f.metadata["run_id"] == review["run_id"]
                   for f in trial.findings)
    assert first.verdict.review["disputes"] == second.verdict.review["disputes"]
    print("A13 RUN-routine", len(basic.verdict.review["calls"]), "calls, RUN-twelve and RUN-reversed",
          len(first.verdict.review["calls"]), "calls, all 12 targets checked, C-11 first")


@pytest.mark.asyncio
@pytest.mark.parametrize("limit, expected", [(1, "round limit"), (3, "no new evidence")])
async def test_a14_scoped_benchmarks_and_repetition(monkeypatch, limit, expected):
    monkeypatch.setattr(settings, "MAX_DEBATE_ROUNDS", limit)
    case = disputed()
    case.claims = case.claims[-1:]
    trial = await execute(case, "repeat")
    issue = trial.verdict.review["disputes"][0]
    assert issue["rounds"] == len(trial.cross_examinations) == 1
    assert issue["stop"] == expected and issue["uncertainty"]
    assert issue["objection_sources"] == ["E-bad"] and issue["response_sources"] == ["E-good"]
    assert "E-bad line 1" in issue["objection"] and "E-good line 1" in issue["response"]
    comparison = issue["reconciliation"]
    assert comparison["status"] == "UNRESOLVED" and "Concede" in issue["response"]
    for word in ("measurement", "v1", "v2", "2026-01-02", "warm", "cold", "lab", "staging", "300 RPS"):
        assert word in str(comparison)
    assert all(t.resolution_state == "UNRESOLVED" for t in trial.cross_examinations)
    assert trial.verdict.review["outcome"] == "INSUFFICIENT_EVIDENCE"
    assert "Suggested only, not tested" in trial.report.markdown_content
    print("A14", issue["rounds"], expected, issue["objection_sources"], issue["response_sources"])


@pytest.mark.asyncio
@pytest.mark.parametrize("simple, proposed, result", [
    (100, 100, "SIMPLER_ALTERNATIVE"), (0, 100, "JUSTIFIED"), (0, 95, "NOT_JUSTIFIED")])
async def test_a15_overengineering_and_restart(simple, proposed, result):
    trial = await execute(restart_case(simple, proposed), result)
    review = trial.verdict.review
    assert review["outcome"] == result
    assert [o["option"] for o in review["options"]] == ["Current", "Local retry", "Proposal"]
    for item in review["options"]:
        assert all(item[k] for k in ("need", "maintenance", "cost", "test", "evidence_ids", "failure", "reversal"))
    assert "backlog" in review["consequences"] and "Drain" in review["reversal"]
    assert "E-restart" in trial.report.markdown_content
    if result == "JUSTIFIED":
        assert "Local retry misses" in review["reason"]
        assert all(issue["stop"].startswith("resolved") for issue in review["disputes"])
    if result == "SIMPLER_ALTERNATIVE":
        assert "Local retry" in review["reason"]
    print("A15", review["run_id"], "simple", simple, "proposal", proposed, review["outcome"])


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("units", "items"), ("environment", None),
                                          ("observed_at", None), ("observed_at", "2026-02-31"),
                                          ("workload", "1 RPS"), ("origin", "file")])
async def test_a15_requires_observed_restart_data(field, value):
    case = restart_case()
    case.evidence[0].metadata[field] = value
    trial = await execute(case)
    assert trial.verdict.review["outcome"] == "INSUFFICIENT_EVIDENCE"
    assert "dated restart test" in trial.report.markdown_content


@pytest.mark.asyncio
async def test_restart_comparison_requires_matching_method():
    case = restart_case()
    prior, ops = case.evidence
    meta = {k: prior.metadata[k] for k in ("origin", "units", "environment", "workload",
                                           "time_window", "observed_at", "methodology")}
    baseline = source("E-current", "Current | Restart survival = 0%", **meta)
    local = source("E-local", "Local retry | Restart survival = 0%", **meta)
    local.metadata["methodology"] = "forced power loss"
    proposal = source("E-queue", "Proposal | Restart survival = 100%", **meta)
    case.evidence = [baseline, local, proposal, ops]
    case.included_evidence_ids = [e.evidence_id for e in case.evidence]
    verdict = (await execute(case)).verdict.review
    assert verdict["outcome"] == "INSUFFICIENT_EVIDENCE"
    assert "Compare Local retry" in verdict["reason"]
    assert "Different methodology" in str(verdict["selection"]["C-00"]["flags"])


@pytest.mark.asyncio
async def test_code_only_and_unmeasured_option():
    case = routine()
    case.evidence[0].metadata["path"] = "settings.py"
    record = (await execute(case)).verdict.review
    assert record["outcome"] == "INSUFFICIENT_EVIDENCE"
    assert "structure only" in record["checks"][0]["reason"] and not record["checks"][0]["citations"]
    case = restart_case()
    case.alternatives.clear()
    record = (await execute(case)).verdict.review
    assert record["outcome"] == "INSUFFICIENT_EVIDENCE" and "simpler option" in record["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ceiling", [1, 2])
async def test_grouped_checks_obey_concurrency(ceiling, monkeypatch):
    monkeypatch.setattr(settings, "MAX_PARALLEL_CHECKS", ceiling)
    active = peak = 0

    def track(fn):
        async def wrapped(*args):
            nonlocal active, peak
            active += 1
            peak = max(active, peak)
            try:
                await asyncio.sleep(.025)
                return await fn(*args)
            finally:
                active -= 1
        return wrapped

    for agent, method in ((EvidenceInvestigatorAgent, "investigate_claims"),
                          (RequirementValidatorAgent, "validate_requirements")):
        monkeypatch.setattr(agent, method, track(getattr(agent, method)))
    await execute(restart_case())
    assert peak == ceiling


@pytest.mark.asyncio
async def test_optional_advice_failure_does_not_become_a_fact(monkeypatch):
    case = routine()
    case.assumptions = [Assumption(statement="The workload stays constant", criticality=.9)]

    async def fail(*args):
        raise RuntimeError("secret-provider-text")

    monkeypatch.setattr(AssumptionAuditorAgent, "audit_assumptions", fail)
    result = await execute(case)
    review = result.verdict.review
    assert review["tasks"]["assumption_auditor"]["status"] == "failed"
    assert "Optional advice unavailable" in result.report.markdown_content
    assert "secret-provider-text" not in result.model_dump_json()
    assert "The workload stays constant" in review["open_assumptions"]
    assert review["outcome"] == "INSUFFICIENT_EVIDENCE"
    assert review["checks"][0]["status"] == "SUPPORTED"


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["version", "run_id", "target_id", "evidence_ids"])
async def test_corrupt_opinion_is_not_reused(monkeypatch, field):
    case = make_case("Patch runtime", ["Throughput scales linearly because cores double"])
    original = LogicAnalystAgent.analyze_logic

    async def corrupt(*args):
        data, findings = await original(*args)
        finding = findings[0]
        if field in {"version", "run_id"}:
            finding.metadata[field] = "foreign"
        else:
            setattr(finding, field, "foreign" if field == "target_id" else ["foreign"])
        return data, findings

    monkeypatch.setattr(LogicAnalystAgent, "analyze_logic", corrupt)
    trial = await execute(case)
    review = trial.verdict.review
    assert review["tasks"]["logic_analyst"]["status"] == "failed"
    assert review["tasks"]["theory_analyst"]["status"] == "complete"
    assert review["tasks"]["assumption_auditor"]["status"] == "complete"
    assert all(o["status"] == "UNVERIFIED" and o["role"] != "logic_analyst" for o in review["opinions"])
    assert "foreign" not in trial.model_dump_json() and review["outcome"] == "INSUFFICIENT_EVIDENCE"


@pytest.mark.asyncio
async def test_invalid_required_source_blocks_final_result(monkeypatch):
    original = ProsecutionAgent.challenge

    def corrupt(*args):
        argument = original(*args)
        argument.supporting_evidence_ids = ["foreign"]
        return argument

    monkeypatch.setattr(ProsecutionAgent, "challenge", staticmethod(corrupt))
    with pytest.raises(IncompleteCourt) as error:
        await execute(restart_case(0, 95))
    partial = error.value.review
    assert partial.court["tasks"]["prosecution"]["status"] == "failed"
    assert partial.errors and not partial.graph.get_node("REC-RUN-test")
    assert any(r["status"] == "UNSATISFIED" for r in partial.rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [["E-bad"], []])
async def test_debate_rejects_wrong_side_or_missing_citation(monkeypatch, invalid):
    original = DefenseAgent.answer

    def corrupt(*args):
        response = original(*args)
        response.supporting_evidence_ids = invalid
        return response

    monkeypatch.setattr(DefenseAgent, "answer", staticmethod(corrupt))
    with pytest.raises(IncompleteCourt) as error:
        await execute(disputed())
    review = error.value.review
    assert review.court["tasks"]["defense"]["status"] == "failed"
    assert review.court["tasks"]["reconciliation"]["status"] == "blocked"
    assert review.court["tasks"]["judge"]["status"] == "blocked"
    assert not review.court["disputes"] and not review.graph.get_node("REC-RUN-test")


@pytest.mark.asyncio
async def test_a15_api_reopens_saved_plan_and_disputes(research_api):
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            case = restart_case()
            resp = await client.post("/api/cases", json=dict(
                current_system=case.current_system, problem=case.problem, proposed_decision=case.proposed_decision,
                claims=[c.statement for c in case.claims], workload=case.workload,
                hard_requirements=[r.description for r in case.requirements], alternatives=["Local retry"]))
            path = "/api/cases/" + resp.json()["case_id"]
            for e in case.evidence:
                fields = {k: e.metadata[k] for k in ("origin", "methodology", "workload", "environment", "units",
                          "observed_at", "time_window") if k in e.metadata}
                upload = await client.post(path + "/upload", files={"file": (e.metadata["path"], e.content.encode())},
                                           data={"metadata": json.dumps(fields)})
                assert upload.status_code == 200, upload.text
            draft = (await client.get(path)).json()["data"]
            ids = [e["evidence_id"] for e in draft["evidence"]]
            consent = await client.post(path + "/confirm", json=dict(
                version=draft["version"], review_mode="full", included_evidence_ids=ids, claim_sources=[ids[:1]],
                provider_scope=(await client.get("/api/health")).json()["provider_scope"]))
            assert consent.status_code == 200
            start = await client.post(path + "/court/start")
            assert start.status_code == 200, start.text
            trial = start.json()
            saved = (await client.get(path + "/runs/" + trial["run_id"])).json()["snapshot"]
            assert saved["verdict"]["review"]["outcome"] == "JUSTIFIED"
            assert saved["verdict"] == trial["verdict"] and saved["report"] == trial["report"]
            assert saved["cross_examinations"] and saved["arguments"]
            assert (await client.get(path + "/verdict")).json()["verdict"]["review"] == trial["verdict"]["review"]
            print("A15 persisted", trial["run_id"], "JUSTIFIED")
