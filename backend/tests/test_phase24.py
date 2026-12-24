"""Workload evidence must survive passage selection, checking, graph links and export."""
from copy import deepcopy

import pytest

from app.decision_graph import incremental_engine
from app.orchestration.court_orchestrator import CourtOrchestrator
from evaluation.cases import as_case


LIMIT = "p95 latency < 180 ms"
CURRENT = "Current | p95 latency = 310 ms"
READING = "p95 latency = 120 ms"
HOLD = "INSUFFICIENT_EVIDENCE"


def invoice(*lines, workload="420 RPS", effort=True):
    packet = dict(id="render", version=1, workload=workload, proposal="Streaming renderer",
                  problem="Slow invoice rendering", alternative="Batch", assumptions=[],
                  claims=[LIMIT], hard=[LIMIT], sources={"run": list(lines)},
                  measurement=dict(origin="measurement", workload=workload, units="ms",
                                   environment="Staging", time_window="30 minutes", percentile="p95",
                                   methodology="Same 10-page invoice replay", observed_at="2026-12-01"))
    if effort:
        packet["hard"].append("Operational steps <= 4")
        packet["sources"]["ops"] = ["Operational steps = 3", "Batch | Operational steps = 2"]
    case = as_case(packet)
    case.review_mode = "verified"
    return case


async def execute(case, prior=None, full=False):
    court = CourtOrchestrator()
    court.baseline = prior
    court.force_full = full
    trial = await court.execute_court_session(deepcopy(case), run_id=f"local-{case.version}")
    assert not trial.verdict.review["calls"]
    return trial


def latency(trial):
    rows = [r for r in trial.verdict.review["checks"] if r["label"] == LIMIT]
    assert {r["kind"] for r in rows} == {"claim", "requirement"}
    return rows


@pytest.mark.parametrize("effort", [False, True])
@pytest.mark.parametrize("lines", [
    ["Proposal workload: 42 RPS", READING],
    [READING + " at 42 RPS"],
    ["Load: 42 requests per second", "", "10 pages per invoice", READING],
])
async def test_conflict_is_linked_to_both_checks_and_record(lines, effort):
    case = invoice(CURRENT, *lines, effort=effort)
    trial = await execute(case)
    review = trial.verdict.review
    assert review["outcome"] == HOLD
    for row in latency(trial):
        assert row["status"] == "UNKNOWN"
        assert not any(c["option"] == "Proposal" for c in row["citations"])
        assert "42" in row["reason"] and "420 RPS" in row["reason"]
        refs = [n for n in row["context"] if n.get("purpose") == "excluded"]
        assert {n["line"] for n in refs} == {2, 1 + len(lines)}
        for ref in refs:
            assert ref["quote"] == case.evidence[0].content.splitlines()[ref["line"] - 1]
            assert ref["snapshot"] == case.evidence[0].metadata["snapshot"]
            assert ref["quote"] in trial.report.markdown_content
            assert ref["reason"] in trial.report.markdown_content
            assert any(e["properties"] == ref and e["target"] == "run"
                       and e["source"] == "F-" + review["run_id"] + "-" + row["target_id"]
                       for e in trial.graph_data["edges"])


@pytest.mark.parametrize("lines,expected", [
    ([READING], "JUSTIFIED"),
    (["Proposal workload: 420 RPS", READING], "JUSTIFIED"),
    (["Proposal workload: 420 requests per second", READING], "JUSTIFIED"),
    (["p95 latency = 180 ms"], "NOT_JUSTIFIED"),
    (["Proposal workload: 42 or 420 RPS", READING], HOLD),
])
async def test_controls(lines, expected):
    result = await execute(invoice(CURRENT, *lines))
    assert result.verdict.review["outcome"] == expected


@pytest.mark.parametrize("rate", ["42 RPS", None])
async def test_wrong_or_missing_metadata(rate):
    case = invoice(CURRENT, "Proposal workload: 42 RPS", READING)
    case.evidence[0].metadata["workload"] = rate
    trial = await execute(case)
    assert trial.verdict.review["outcome"] == HOLD
    assert all("420 RPS" in r["reason"] for r in latency(trial))


@pytest.mark.parametrize("reverse", [False, True])
async def test_independent_sections_and_named_options(reverse):
    blocks = [["Current workload: 420 RPS", "p95 latency = 310 ms"],
              ["pRoPoSal workload: 42 RPS", "", "10 pages", READING],
              ["Batch workload: 420 RPS", READING]]
    if reverse:
        blocks.reverse()
    trial = await execute(invoice(*(s for block in blocks for s in block)))
    assert trial.verdict.review["selected_option"] == "Batch"
    for r in latency(trial):
        assert {c["option"] for c in r["citations"]} == {"Current", "Batch"}
        assert "Proposal" in r["rejected_options"]
        assert "42 RPS" in r["reason"]


async def test_mixed_scopes_cannot_hide_opposing_readings_or_hard_failure():
    trial = await execute(invoice(CURRENT, "Workload: 42 RPS", READING,
                                  "Workload: 420 RPS", READING, "p95 latency = 203 ms"))
    assert trial.verdict.review["outcome"] == "NOT_JUSTIFIED"
    for row in latency(trial):
        assert row["conflict"]
        assert [c["location"]["quote_line"] for c in row["citations"] if c["option"] == "Proposal"] == [5, 6]
        assert any(n["line"] == 3 for n in row["context"])


async def test_explicit_inline_match_and_target_distinction():
    result = await execute(invoice("Target workload: 42 RPS", CURRENT, READING + " at 420 requests/sec"))
    assert result.verdict.review["outcome"] == "JUSTIFIED"


async def test_split_approved_excerpts_and_withdrawn_heading():
    case = invoice(CURRENT, "Proposal workload: 42 RPS", READING)
    doc = case.evidence[0]
    tail = deepcopy(doc)
    doc.content = CURRENT + "\nProposal workload: 42 RPS"
    doc.metadata["line_end"] = 2
    tail.evidence_id = "continuation"
    tail.content = READING
    tail.metadata["line_start"] = 3
    case.evidence.append(tail)
    case.included_evidence_ids.append(tail.evidence_id)
    result = await execute(case)
    assert result.verdict.review["outcome"] == HOLD
    for row in latency(result):
        assert {(n["evidence_id"], n["line"]) for n in row["context"]} == {("run", 2), ("continuation", 3)}
    case.included_evidence_ids.remove("run")
    # A real draft confirmation also removes the withdrawn claim link.
    case.claims[0].source_evidence_ids = ["continuation"]
    from app.services.provider_scope import describe, for_review

    case.provider_scope = describe()
    approved, _ = for_review(case)
    assert approved.evidence[-1].metadata["incomplete_scope"]
    hidden = await execute(approved)
    assert hidden.verdict.review["outcome"] == HOLD
    assert "42 RPS" not in hidden.report.markdown_content
    assert not any(r["citations"] for r in latency(hidden))


async def test_context_overflow_never_detaches_a_required_heading(monkeypatch):
    from app.config import settings
    from app.decision_graph.graph_engine import DecisionGraph
    from app.decision_graph.review import GraphReview

    case = invoice(CURRENT, "Proposal workload: 42 RPS" + " " * 1700, READING)
    monkeypatch.setattr(settings, "LLM_CONTEXT_TOKENS", 1450)
    monkeypatch.setattr(settings, "LLM_OUTPUT_TOKENS", 100)
    review = GraphReview(case, "budget", DecisionGraph.from_case(case))
    assert review.errors
    assert all(not any(c.option == "Proposal" for c in row.citations)
               for row in review.assessments(True))
    for key in ("C0", "R0"):
        assert review.selection[key]["gaps"]
        assert any(r.get("line_start") == 2 and r["reason"] == "context budget"
                   for r in review.selection[key]["excluded"])


async def test_heading_only_edit_selective_full_recovery():
    first = await execute(invoice(CURRENT, "Proposal workload: 420 RPS", READING))
    initial = deepcopy(first.verdict.review)
    assert initial["outcome"] == "JUSTIFIED"
    prior = first.verdict.review
    for version, rate, outcome in [(2, 42, HOLD), (3, 420, "JUSTIFIED")]:
        case = invoice(CURRENT, f"Proposal workload: {rate} RPS", READING)
        case.version = version
        updated = (await execute(case, prior)).verdict.review
        full = (await execute(case, prior, True)).verdict.review
        assert updated["outcome"] == outcome
        assert {"C0", "R0"} <= set(updated["impact"]["recomputed"])
        assert updated["impact"]["mode"] == "selective"
        assert "R1" in updated["impact"]["reused"]
        for key in ("outcome", "selected_option", "reason", "checks"):
            assert updated[key] == full[key]
        prior = updated
    assert first.verdict.review == initial


async def test_old_policy_and_different_case():
    case = invoice(CURRENT, "Proposal workload: 75 RPS", READING, workload="750 RPS")
    case.problem = "Search refresh is slow"
    case.proposed_decision = "Add replicas"
    old = (await execute(case)).verdict.review
    old["dependencies"]["rules"]["policy"] = "scoped-observations-6"
    old["signature"] = incremental_engine.signature(old)
    saved = deepcopy(old)
    case.version += 1
    state = (await execute(case, old)).verdict.review
    assert state["outcome"] == HOLD
    assert "75 RPS" in state["reason"] and "750 RPS" in state["reason"]
    assert state["impact"]["mode"] == "full" and not state["impact"]["reused"]
    assert "Policy" in state["impact"]["reason"] and old == saved


async def test_separate_option_headings_and_consecutive_loads():
    result = await execute(invoice("Current", "Load: 420 RPS", "p95 latency = 310 ms",
                                   "Proposal", "Load: 42 RPS", "Load: 420 RPS", READING))
    assert result.verdict.review["outcome"] == HOLD
    for row in latency(result):
        assert [c["option"] for c in row["citations"]] == ["Current"]
        assert "42 RPS" in row["reason"]



async def test_conflicting_header_keeps_a_separate_hard_breach():
    case = invoice(CURRENT, "Proposal workload: 42 RPS", READING)
    case.evidence[1].content = "Operational steps = 7"
    trial = await execute(case)
    assert trial.verdict.review["outcome"] == "NOT_JUSTIFIED"
    assert "42 RPS" in trial.report.markdown_content


async def test_ordinary_measurement_without_metadata_stays_unknown():
    case = invoice(CURRENT, READING)
    case.evidence[0].metadata.pop("workload")
    assert (await execute(case)).verdict.review["outcome"] == HOLD


async def test_throughput_result_is_distinct_from_offered_workload():
    case = invoice("Current | Throughput = 130 RPS", "Batch | Throughput = 145 RPS",
                   "Proposal workload: 42 RPS",
                   "Throughput = 305 RPS")
    case.evidence[0].metadata.update(percentile=None, units="RPS")
    case.claims[0].statement = case.requirements[0].description = "Throughput >= 300 RPS"
    trial = await execute(case)
    assert trial.verdict.review["outcome"] == HOLD
    assert "42 RPS" in trial.verdict.review["reason"]
    case.evidence[0].content = case.evidence[0].content.replace("42 RPS", "420 RPS")
    assert (await execute(case)).verdict.review["outcome"] == "JUSTIFIED"


async def test_workload_what_if_never_rewrites_form_or_original():
    import json

    from httpx import ASGITransport, AsyncClient
    from app.main import app

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/") as http:
            case = invoice(CURRENT, "Proposal workload: 42 RPS", READING)
            created = (await http.post("cases", json=dict(
                problem=case.problem, proposed_decision=case.proposed_decision, workload=case.workload,
                target_metric=LIMIT, claims=[LIMIT], hard_requirements=[LIMIT, "Operational steps <= 4"]
            ))).raise_for_status().json()
            path = "cases/" + created["case_id"]
            for item in case.evidence:
                meta = {k: v for k, v in item.metadata.items() if k in (
                    "workload", "methodology", "percentile", "origin", "units", "environment",
                    "time_window", "observed_at")}
                body = item.content.split("\nBatch")[0]
                (await http.post(path + "/upload", data={"metadata": json.dumps(meta)},
                                 files={"file": (item.evidence_id + ".txt", body)})).raise_for_status()
            draft = (await http.get(path)).json()
            scope = (await http.get("health")).json()["provider_scope"]
            (await http.post(path + "/confirm", json=dict(
                version=draft["version"], provider_scope=scope, claim_sources=[[]],
                included_evidence_ids=[e["evidence_id"] for e in draft["data"]["evidence"]]
            ))).raise_for_status()
            trial = (await http.post(path + "/court/start")).raise_for_status().json()
            review = trial["verdict"]["review"]
            run = path + "/runs/" + review["run_id"]
            assert review["outcome"] == HOLD
            record = (await http.get(run + "/record")).raise_for_status().content
            assert b"42 RPS" in record and b"420 RPS" in record
            options = (await http.get(run + "/scenarios")).json()["targets"]
            change = next(t for t in options if t["kind"] == "workload")
            change.pop("label")
            response = await http.post(path + "/what-if", json=dict(
                **change, version=review["version"], run_id=review["run_id"], proposed="42", confirmed=True))
            result = response.raise_for_status().json()["result"]
            assert result["verdict"]["review"]["outcome"] == HOLD
            assert "420 RPS" in result["report"]["markdown_content"]
            assert "42 RPS" in result["report"]["markdown_content"]
            assert (await http.get(run + "/record")).content == record
            assert (await http.get(run)).json()["snapshot"]["verdict"]["review"] == review
