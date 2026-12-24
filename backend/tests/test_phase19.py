"""Offline regressions derived from the Phase 18 screen, with independent negative controls."""
from copy import deepcopy
from unittest.mock import patch

import pytest

from app.agents.sensitivity_engine import WhatIfRequest, apply_change, scenario_targets
from app.orchestration.court_orchestrator import CourtOrchestrator
from evaluation.benchmark18 import benchmark
from evaluation.cases import as_case, key

PACKETS = {key(p): p for p in benchmark()[0]}
GAP = "INSUFFICIENT_EVIDENCE"
ALT = "SIMPLER_ALTERNATIVE"
NO = "NOT_JUSTIFIED"


def sample(name, **sources):
    packet = deepcopy(PACKETS[name])
    packet["sources"].update(sources)
    return as_case(packet)


def source(case, name="note"):
    return next(e for e in case.evidence if e.evidence_id == name)


async def trial(case, prior=None):
    court = CourtOrchestrator()
    court.baseline = prior
    # The API always runs a copy so derived statuses cannot alter the saved inputs.
    return await court.execute_court_session(case.model_copy(deep=True), run_id="updated" if prior else "initial")


@pytest.mark.parametrize("name,metric,doc,value", [
    ("T03.2", "duplicate charges", "note", "1"),
    ("T06.2", "monthly cost", "bill", "14"),
    ("T08.2", "prior reader failures", "note", "3"),
])
async def test_observed_violation_is_not_a_gap(name, metric, doc, value):
    result = await trial(sample(name))
    review = result.verdict.review
    assert review["outcome"] == NO and not review["selected_option"] and not review["calls"]
    row, = [r for r in review["checks"] if r["hard"] and r["status"] == "UNSATISFIED"]
    ref, = [c for c in row["citations"] if c["relation"] == "VIOLATES"]
    assert (ref["metric"], ref["value"], ref["evidence_id"]) == (metric, value, doc)
    assert ref["location"]["quote_line"] == 2 and ref["snapshot"]
    assert ref["quote"] in result.report.markdown_content
    assert any(doc in (edge["source"], edge["target"]) and row["target_id"] in
               (edge["source"], edge["target"]) for edge in result.graph_data["edges"])


@pytest.mark.parametrize("line", [
    "Duplicate charges = 0.5", "Duplicate charges = 1 USD", "Duplicate charges = -2",
    "Duplicate charges = 0. Replay charged invoice ABC twice.", "Duplicate charges = 1 pending",
    "Hypothetical duplicate charges = 2", "Other | Duplicate charges = 4",
    "Duplicate charges = 3\nTest withdrawn", "Poll | Duplicate charges = 1"
])
async def test_invalid_or_unrelated_count_cannot_decide(line):
    result = await trial(sample("T03.2", note=line.splitlines()))
    assert result.verdict.review["outcome"] == GAP


@pytest.mark.parametrize("meta", [
    {"workload": "unknown"}, {"path": "example.ts"}, {"observed_at": "2999-01-01"},
    {"units": "%"}, {"valid_until": "2000-01-01"}, {"incomplete_scope": True},
])
async def test_stale_or_inapplicable_event_is_excluded(meta):
    case = sample("T08.2")
    source(case).metadata.update(meta)
    result = await trial(case)
    assert result.verdict.review["outcome"] == GAP


@pytest.mark.parametrize("price", [
    "Monthly cost = $8", "Monthly cost = $9 including support", "Monthly cost = $14 excluding transfer",
    "Quoted monthly cost = $14 including transfer", "Mirror | Monthly cost = $15 including transfer",
    "Monthly cost = $8 including transfer (estimated)"
])
async def test_inclusive_limit_requires_matching_actual_amount(price):
    result = await trial(sample("T06.2", bill=[price]))
    assert result.verdict.review["outcome"] == GAP


async def test_explicit_boundary_and_cached_source_change():
    first = sample("T06.2", bill=["Monthly cost = $12 including transfer fees"])
    review = (await trial(first)).verdict.review
    assert review["outcome"] == "JUSTIFIED"
    changed = sample("T06.2")
    changed.version += 1
    cached = (await trial(changed, review)).verdict.review
    full = (await trial(changed)).verdict.review
    assert cached["outcome"] == full["outcome"] == NO
    assert cached["checks"] == [dict(row, run_id=cached["run_id"]) for row in full["checks"]]
    assert cached["impact"]["reused"]
    assert cached["impact"]["recomputed"]


@pytest.mark.parametrize("name,outcome,winner", [
    ("T10.1", "JUSTIFIED", None), ("T10.2", ALT, "ReadPool"),
    ("T11.1", GAP, None), ("T11.2", ALT, "Current")
])
async def test_measured_age_and_replica_lag_require_provenance(name, outcome, winner):
    case = sample(name)
    bare = (await trial(case)).verdict.review
    assert bare["outcome"] == GAP and "measurement origin" in str(bare["checks"])
    source(case).metadata.update(dict(PACKETS[name]["measurement"], percentile=None))
    checked = (await trial(case)).verdict.review
    assert (checked["outcome"], checked["selected_option"]) == (outcome, winner)
    if name == "T11.1":
        assert len(checked["shortlist"]) == 2 and "priority" in checked["next_check"]
    source(case).metadata["workload"] = "wrong load"
    assert (await trial(case)).verdict.review["outcome"] == GAP


async def test_partial_option_only_qualifies_measured_proposal():
    review = (await trial(sample("T09.1"))).verdict.review
    assert review["outcome"] == "JUSTIFIED" and not review["selected_option"]
    assert "Measure FairShare" in review["next_check"]
    missing = sample("T09.1", ops=["Operational steps = 7"])
    assert (await trial(missing)).verdict.review["outcome"] == GAP


@pytest.mark.parametrize("mode,statement,role", [
    ("verified", "Scaling always works", None),
    ("assumptions", "Scaling always works", "assumption_auditor"),
    ("critique", "Scaling always works", "theory_analyst"),
    ("critique", "Caching improves load time", "logic_analyst"),
    ("critique", "No implication", None),
    ("assumptions", "No implication", None),
    ("unknown", "Scaling always works", None)
])
async def test_only_one_relevant_specialist(mode, statement, role):
    case = sample("T03.2")
    case.assumptions = []
    case.claims[0].statement = statement
    case.review_mode = mode
    review = (await trial(case)).verdict.review
    assert review["outcome"] == NO
    # The offline specialists synthesize advice locally without provider attempts.
    assert review["calls"] == []
    roles = ("assumption_auditor", "logic_analyst", "theory_analyst", "sensitivity", "judge")
    assert {r for r in roles if review["tasks"][r]["status"] != "skipped"} == ({role} if role else set())
    if role:
        assert review["tasks"][role]["status"] == "complete"
        assert review["tasks"][role]["elapsed_ms"] >= 0
    assert review["tasks"]["judge"]["status"] == "skipped"


async def test_threshold_switch_and_exact_equality():
    packet = deepcopy(PACKETS["T09.1"])
    packet.update(proposal="Add Redis", alternative="Index", assumptions=[])
    packet["sources"] = dict(run=["Current | p95 latency = 280 ms", "p95 latency = 85 ms",
                                  "Index | p95 latency = 125 ms"],
                             ops=["Current | Operational steps = 3", "Operational steps = 7",
                                  "Index | Operational steps = 4"],
                             bill=["Current | Cost = 4", "Cost = 11", "Index | Cost = 7"])
    case = as_case(packet)
    case.requirements.append(case.requirements[0].model_copy(
        update={"req_id": "threshold", "description": "p95 latency < 150 ms"}))
    previous = (await trial(case)).verdict.review
    assert previous["selected_option"] == "Index"
    item = next(t for t in scenario_targets(case) if t["target_id"] == "threshold")
    item.pop("label")
    for value, expected in [("126", ALT), ("125", "JUSTIFIED"), ("100", "JUSTIFIED"), ("85", NO)]:
        changed = apply_change(case, WhatIfRequest(**item, proposed=value, confirmed=True))
        result = (await trial(changed, previous)).verdict.review
        assert result["outcome"] == expected
        assert result["impact"]["reused"] == ["C0", "R0", "R1"]
        assert result["impact"]["recomputed"] == ["threshold"]
        assert result["outcome"] == (await trial(changed)).verdict.review["outcome"]
    assert case.requirements[-1].description == "p95 latency < 150 ms"


async def test_unavailable_challenge_preserves_local_checks():
    case = sample("T07.2")
    local = (await trial(case)).verdict.review
    case.review_mode = "assumptions"
    with patch("app.orchestration.routing.AssumptionAuditorAgent.audit_assumptions", side_effect=TimeoutError):
        result = await trial(case)
    review = result.verdict.review
    task = review["tasks"]["assumption_auditor"]
    assert task["status"] == "failed" and "unavailable" in task["effect"]
    assert review["checks"] == local["checks"] and review["outcome"] == local["outcome"] == GAP
    assert "Optional advice unavailable" in result.report.markdown_content
