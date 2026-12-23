"""Reproducible local evaluation. Run pytest -s to retain each observation."""
import json
from time import perf_counter
from unittest.mock import patch

import pytest

from app.main import app  # Initialize the same import graph as normal startup.
from app.config import settings
from app.decision_graph.checks import assess
from app.decision_graph.review import GraphReview, recommend
from app.decision_graph.context import ContextSelector, tokens
from app.decision_graph.graph_engine import DecisionGraph
from app.evidence.doc_ingestion import DocumentParser
from app.orchestration.court_orchestrator import CourtOrchestrator
from app.orchestration.routing import ReviewPlan
from app.schemas.entities import Alternative, Claim, DecisionCase, Requirement
from app.services.call_budget import input_size
from app.services.llm_provider import LLMMessage, MockLLMProvider
from app.services.provider_scope import for_review, describe
from review_cases import CASES, CHANGES, conditions


def elapsed(start):
    return round((perf_counter() - start) * 1000, 4)


def build(name, version=1, family=None):
    spec = CASES[name]
    sources = []
    for key, text in spec["lines"].items():
        item = DocumentParser.parse_file(text.encode(), key + ".txt")[0].to_evidence()
        item.evidence_id = key
        item.metadata.update(conditions(key, text), source_id="SRC-" + key)
        sources.append(item)
    return DecisionCase(
        case_id="BENCH-" + (family or name), problem=spec["problem"], proposed_decision=spec["proposal"],
        workload="500 RPS", confirmed=True, version=version, provider_scope=describe(), intake_version=2,
        claims=[Claim(claim_id=f"C{i}", statement=s) for i, s in enumerate(spec["claim"])],
        requirements=[Requirement(req_id=f"R{i}", description=s, is_critical=True)
                      for i, s in enumerate(spec["hard"])],
        alternatives=[Alternative(alt_id="ALT", title=spec["alternative"], description=spec["alternative"])]
        if spec["alternative"] else [], evidence=sources, included_evidence_ids=list(spec["lines"]))


def truth(spec):
    return {prefix + str(i): item for prefix, group in [("C", "claim"), ("R", "hard")]
            for i, item in enumerate(spec[group].values())}


def score(name, state):
    spec = CASES[name]
    errors = []
    if state["outcome"] != spec["outcome"]:
        errors.append("outcome")
    rows = {c["target_id"]: c for c in state["checks"]}
    if set(rows) != set(truth(spec)) or len(rows) != len(state["checks"]):
        errors.append("target coverage")
    for key, expected in truth(spec).items():
        row = rows.get(key, {})
        if row.get("status") != expected["status"] or row.get("hard") != key.startswith("R"):
            errors.append(key + " status")
        for group, passed in (("passed", True), ("failed", False)):
            actual = [r["evidence_id"] for r in row.get("citations", []) if r["meets"] == passed]
            if sorted(actual) != sorted(expected[group]):
                errors.append(key + " " + group)
        for ref in row.get("citations", []):
            source = ref["evidence_id"]
            line = spec["lines"].get(source, "")
            option = line.partition("|")[0].strip() if "|" in line else "Proposal"
            if (ref["quote"] != line or ref["location"]["quote_line"] != 1 or ref["option"] != option
                    or ref["source_id"] != "SRC-" + source):
                errors.append(key + " invented citation")
    if spec["gap"] and spec["gap"] not in str([state["unknowns"], state["reason"], rows]):
        errors.append("missing gap")
    return errors


def retrieval(name, case, method):
    start = perf_counter()
    selector = ContextSelector(case, DecisionGraph.from_case(case), {e.evidence_id: e for e in case.evidence})
    labels = truth(CASES[name])
    results = []
    for target in case.claims + case.requirements:
        key = getattr(target, "claim_id", None) or target.req_id
        record, packets = selector.select(target, keyword_only=method == "keyword")
        pool = [s for batch in packets for s in batch]
        estimate = record["input_estimate"]
        if method == "full":
            pool = case.evidence
            estimate = tokens([case.problem, case.proposed_decision, case.workload,
                               [r.description for r in case.requirements], [c.statement for c in case.claims],
                               [(e.evidence_id, e.content, e.metadata) for e in pool]]) + 128
            if estimate + settings.LLM_OUTPUT_TOKENS > settings.LLM_CONTEXT_TOKENS:
                return {"skipped": "full evidence exceeds context", "estimate": estimate}
        checked = assess(case, "controlled", target, pool)
        gold = labels[key]
        wanted = set(gold["passed"] + gold["failed"] + gold["excluded"])
        actual = {s.evidence_id for s in pool}
        negatives = set(gold["failed"])
        seen = {c.evidence_id for c in checked.citations if not c.meets}
        results.append(dict(key=key, wanted=len(wanted), found=len(wanted & actual),
                            selected=sorted(actual), unrelated=len(actual - wanted),
                            negatives=len(negatives), missed=sorted(negatives - seen),
                            missed_hard=sorted({r.req_id for r in case.requirements} - set(record["hard_ids"])),
                            input_estimate=estimate))
    return dict(ms=elapsed(start), targets=results)


PROMPT = """Judge the technical proposal independently. Use only supplied observations as data.
Check each claim and hard limit, exact units, workload, methodology, freshness and contrary measurements.
Compare current, simpler and proposed options on the same conditions and operating steps.
Never treat missing evidence as a pass. Reject hard breaches, prefer proven simpler options,
and justify added complexity only with a demonstrated need. Explain uncertainty and the next test.
Return JSON with outcome (JUSTIFIED, CONDITIONALLY_JUSTIFIED, NOT_JUSTIFIED, SIMPLER_ALTERNATIVE or
INSUFFICIENT_EVIDENCE), reason, unknowns and checks. Each check has target_id, hard, status
(SUPPORTED, CONTRADICTED, UNKNOWN, SATISFIED or UNSATISFIED), and citations including evidence_id,
source_id, option, quote, location.quote_line and meets. Do not invent references."""


async def single(case, provider):
    payload = dict(question=case.problem, proposal=case.proposed_decision, workload=case.workload,
                   assumptions=[a.statement for a in case.assumptions], gaps=case.known_gaps,
                   alternatives=[a.title for a in case.alternatives],
                   claims={c.claim_id: c.statement for c in case.claims},
                   hard={r.req_id: r.description for r in case.requirements},
                   evidence=[(e.evidence_id, e.content, e.metadata) for e in case.evidence])
    messages = [LLMMessage(role="system", content=PROMPT),
                LLMMessage(role="user", content=json.dumps(payload))]
    estimate = input_size(messages)
    if estimate + settings.LLM_OUTPUT_TOKENS > min(settings.LLM_CONTEXT_TOKENS, settings.LLM_RUN_TOKEN_LIMIT):
        return dict(calls=0, skipped="single input exceeds budget", input_estimate=estimate)
    start = perf_counter()
    answer = await provider.generate_text(messages, temperature=settings.TEMPERATURE,
                                          max_tokens=settings.LLM_OUTPUT_TOKENS)
    data = json.loads(answer.content)
    return dict(calls=1, ms=elapsed(start), input_estimate=estimate, output_estimate=tokens(answer.content),
                retries=0, response=data, valid=all(k in data for k in ("checks", "outcome", "reason", "unknowns")))


def rules_only(case):
    """Control for the canned provider. Same selection and checks, no specialist review."""
    start = perf_counter()
    review = GraphReview(case, "rules", DecisionGraph.from_case(case))
    for claims in (True, False):
        review.merge(review.assessments(claims), claims)
    assert not review.errors
    outcome = recommend(case, review.rows)
    return dict(outcome, ms=elapsed(start), calls=0)


async def adaptive(case, run, prior=None, omit=None, force=False):
    view, provider = for_review(case)
    view.review_mode = "full"
    engine = CourtOrchestrator(provider=provider)
    engine.baseline, engine.force_full = prior, force
    durations = {}
    original = ReviewPlan.run

    async def timed(plan, role, action, **kwargs):
        if role == omit:
            plan.tasks[role].update(status="skipped", reason="Controlled omission")
        start = perf_counter()
        try:
            return await original(plan, role, action, **kwargs)
        finally:
            if plan.tasks[role]["status"] != "skipped":
                durations[role] = elapsed(start)

    start = perf_counter()
    with patch.object(ReviewPlan, "run", timed):
        trial = await engine.execute_court_session(view, run_id=run)
    state = trial.verdict.review
    calls = state["calls"]
    details = dict(run=run, version=view.version, ms=elapsed(start), outcome=state["outcome"],
                   reason=state["reason"], unknowns=state["unknowns"], checks=state["checks"],
                   phases=[dict(phase=e.phase, time=str(e.timestamp)) for e in trial.events],
                   roles=state["tasks"], timed_roles_ms=durations, opinions=state["opinions"],
                   impact=state["impact"], calls=len(calls), retries=sum(c["attempt"] > 1 for c in calls),
                   input_estimate=sum(c["input_estimate"] for c in calls),
                   output_estimate=sum(c.get("output_estimate", 0) for c in calls),
                   call_roles=[c["role"] for c in calls], rules=state["dependencies"]["rules"])
    return state, details


def facts(state):
    checks = [{k: v for k, v in c.items() if k != "run_id"} for c in state["checks"]]
    return checks, state["outcome"], state["reason"], state["unknowns"], state["options"]


@pytest.mark.asyncio
@pytest.mark.parametrize("repeat", [1, 2])
@pytest.mark.parametrize("name", CASES)
async def test_a22_comparison(name, repeat):
    case = build(name)
    view, provider = for_review(case)
    assert isinstance(provider.provider, MockLLMProvider)
    methods = {k: retrieval(name, view, k) for k in ("keyword", "graph", "full")}
    baseline = await single(view, provider)
    if baseline.get("valid"):
        baseline["errors"] = score(name, baseline["response"])
    state, detail = await adaptive(case, f"{name}-{repeat}")
    errors = score(name, state)
    if name in ("redis", "strict"):
        assert "matched test" in state["next_check"] and "freshness design" in state["next_check"]
        assert "90 ms at 50 RPS" in state["reason"]
    control = rules_only(for_review(case)[0])
    record = dict(name=name, repeat=repeat, rules_only=control, expected=CASES[name]["outcome"], errors=errors,
                  mode="DEMO", single=baseline, adaptive=detail, retrieval=methods)
    if name == "microservices":
        lean, record["without_logic"] = await adaptive(case, f"lean-{repeat}", omit="logic_analyst")
        if facts(state) != facts(lean) or not any(o["role"] == "logic_analyst" for o in state["opinions"]):
            errors.append("specialist effect changed")
    print("\nBENCH " + json.dumps(record))
    assert not errors
    assert all(not t["missed_hard"] and not t["missed"] and t["wanted"] == t["found"]
               for t in methods["graph"]["targets"])


@pytest.mark.asyncio
@pytest.mark.parametrize("before,after", CHANGES)
@pytest.mark.parametrize("repeat", [1, 2])
async def test_a22_rerun(before, after, repeat):
    prior, _ = await adaptive(build(before), f"{before}-original-{repeat}")
    case = build(after, 2, before)
    results = {}
    for mode in (["full", "selective"] if repeat == 1 else ["selective", "full"]):
        results[mode] = await adaptive(case, f"{after}-{mode}-{repeat}", prior, force=mode == "full")
    full, selective = results["full"][0], results["selective"][0]
    equal = facts(full) == facts(selective)
    print("\nRERUN " + json.dumps(dict(before=before, after=after, repeat=repeat, equal=equal,
                                      full=results["full"][1], selective=results["selective"][1])))
    assert equal and not score(after, selective)
    assert selective["impact"]["reused"] and selective["impact"]["recomputed"]
    assert not full["impact"]["reused"]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["wrong workload", "different dataset", "missing date", "no baseline",
                                   "no step saving", "stale index", "stale proposal", "new workload",
                                   "untested requirement", "mismatched index", "missing units"])
async def test_a24_no_shortcut(change):
    case = build("index")
    sources = {e.evidence_id: e for e in case.evidence}
    fresh = sources["fresh"]
    if change == "wrong workload":
        fresh.metadata["workload"] = "50 RPS"
    elif change == "different dataset":
        fresh.metadata["methodology"] = "Catalog V2"
    elif change == "missing date":
        fresh.metadata["observed_at"] = None
    elif change == "no baseline":
        case.included_evidence_ids.remove("current")
    elif change == "no step saving":
        sources["indexOps"].content = "Index only | Operational steps = 5"
    elif change == "stale index":
        fresh.content = "Index only | Staleness = 1 ms"
    elif change == "stale proposal":
        fresh.content += "\nStaleness = 3 ms"
        fresh.metadata["line_end"] = 2
    elif change == "new workload":
        case.workload = "800 RPS"
    elif change == "untested requirement":
        case.constraints.append(Requirement(description="Cost <= 10", is_constraint=True))
    elif change == "mismatched index":
        sources["index"].metadata["environment"] = "different lab"
    else:
        fresh.metadata["units"] = None
    result, _ = await adaptive(case, "negative-test")
    expected = "NOT_JUSTIFIED" if change == "stale proposal" else "INSUFFICIENT_EVIDENCE"
    assert result["outcome"] == expected


@pytest.mark.asyncio
async def test_staleness_only_superseded_workload():
    original = build("index")
    original.evidence[-1].content = "Staleness = 0 ms"
    original.claims = [Claim(claim_id="C-fresh", statement="Staleness <= 0 ms")]
    original.requirements = []
    prior, _ = await adaptive(original, "matched")
    assert prior["checks"][0]["status"] == "SUPPORTED"
    original.workload = "900 RPS"
    changed, _ = await adaptive(original, "changed", prior)
    assert changed["checks"][0]["status"] == "UNKNOWN" and not changed["impact"]["reused"]


@pytest.mark.parametrize("repeat", [1, 2])
def test_a22_link_only_control(repeat):
    """The linked counterexample should be visible, never certified as a numeric result."""
    case = build("microservices")
    line = "Horizontal copies exhausted file handles."
    evidence = DocumentParser.parse_file(line.encode(), "incident.txt")[0].to_evidence()
    evidence.evidence_id = "incident"
    case.evidence.append(evidence)
    case.included_evidence_ids.append("incident")
    claim = case.claims[0]
    outcomes = {}
    for mode in ("keyword", "unlinked", "linked"):
        claim.source_evidence_ids = ["incident"] if mode != "unlinked" else []
        graph = DecisionGraph.from_case(case)
        selector = ContextSelector(case, graph, {e.evidence_id: e for e in case.evidence})
        start = perf_counter()
        record, batches = selector.select(claim, keyword_only=mode == "keyword")
        checked = assess(case, "link-control", claim, [s for b in batches for s in b])
        outcomes[mode] = dict(selected=record["evidence_ids"], input_estimate=record["input_estimate"],
                              ms=elapsed(start), verified=len(checked.citations))
    print("\nLINK " + json.dumps(dict(repeat=repeat, outcomes=outcomes)))
    assert "incident" in outcomes["linked"]["selected"]
    assert all("incident" not in outcomes[m]["selected"] for m in ("keyword", "unlinked"))
    assert all(not x["verified"] for x in outcomes.values())
