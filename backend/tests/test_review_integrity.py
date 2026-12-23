"""A26–A41. Paired synthetic decisions. Labels stay outside the model inputs."""
import json
from datetime import date, timedelta
from time import perf_counter
from unittest.mock import patch

import pytest

from app.main import app  # initialize the same application imports as a real run
from app.config import settings
from app.decision_graph.checks import assess
from app.decision_graph.context import ContextSelector
from app.decision_graph.graph_engine import DecisionGraph
from app.orchestration.court_orchestrator import CourtOrchestrator
from app.orchestration.routing import ReviewPlan
from app.schemas.entities import Alternative, Assumption
from app.services.provider_scope import for_review, describe
from test_adaptive_review import make_case, source
from test_local_evaluation import single

YES = "JUSTIFIED"
NO = "NOT_JUSTIFIED"
GAP = "INSUFFICIENT_EVIDENCE"
ALT = "SIMPLER_ALTERNATIVE"
META = dict(origin="measurement", workload="300 RPS", units="ms", percentile="p95",
            environment="replay", time_window="8 min", methodology="recorded transactions",
            observed_at="2025-09-01")
# Independent workloads, paired revisions. Cost is a synthetic unit unless stated.
FAMILIES = [
    ("receipt persistence", "restart", YES, GAP),
    ("invoice delivery", "restart", YES, GAP),
    ("thumbnail rendering", "simpler", ALT, YES),
    ("catalog sorting", "simpler", ALT, YES),
    ("batch processing", "support", YES, NO),
    ("log indexing", "support", YES, NO),
    ("profile loading", "withdraw", YES, GAP),
    ("periodic reports", "withdraw", YES, GAP),
    ("image filters", "dependency", GAP, YES),
    ("inventory lookup", "dependency", GAP, YES),
    ("text completion", "baseline", GAP, YES),
    ("document search", "baseline", GAP, YES),
]


def fixture(family, revised=False):
    title, kind, *_ = FAMILIES[family]
    limit = "p95 latency < 150 ms"
    hard = ["Cost <= 12"]
    price = "Cost = 7"
    base = 120 if kind == "baseline" and not revised else 260 + family
    timing = f"Current | p95 latency = {base} ms\np95 latency = {83 + family} ms"
    meta = META.copy()
    options = []
    if kind in ("restart", "simpler"):
        options = [Alternative(alt_id="stable", title="Local", description="Reuse the current process")]
        hard.append("Operational steps <= 7")
        price += "\nLocal | Cost = 4\nOperational steps = 5\nLocal | Operational steps = 2"
    if kind == "restart":
        limit = "Restart survival >= 100%"
        timing = "Current | Restart survival = 0%\nLocal | Restart survival = 20%"
        if not revised:
            timing += "\nRestart survival = 100%"
        meta.update(units="%", percentile=None, methodology="restart during delivery")
        hard.append(limit)
    if kind == "simpler":
        timing += "\nLocal | p95 latency = 130 ms"
        if revised:
            limit = "p95 latency < 100 ms"
    if kind == "support":
        hard = ["Monthly cost " + ("including" if revised else "excluding") + " support <= $12"]
        price = "Monthly cost = $7\nMonthly cost = $17 including support"
    sources = [source("timing", timing, **meta), source("bill", price)]
    if kind == "withdraw" and revised:
        sources.append(source("notice", "Discard these results. The test rig was misconfigured."))
    case = make_case("Persist jobs in a queue" if kind == "restart" else "Tune " + title,
                     [limit], sources, hard)
    case.case_id = "paired-" + str(family)
    case.problem = "Unreliable " + title
    case.alternatives = options
    case.review_mode = "verified"
    case.provider_scope = describe()
    case.version = 1 + int(revised)
    case.claims[0].source_evidence_ids = ["timing"]
    if kind == "dependency" and not revised:
        case.assumptions = [Assumption(statement="Required working set fits in memory")]
    return case


async def run(case, mode="verified", prior=None, omit=None):
    view, provider = for_review(case)
    view.review_mode = mode
    engine = CourtOrchestrator(provider)
    engine.baseline = prior
    original = ReviewPlan.run

    async def ablate(plan, role, action, **kwargs):
        if role == omit:
            plan.tasks[role].update(status="skipped", reason="Controlled omission")
        return await original(plan, role, action, **kwargs)

    with patch.object(ReviewPlan, "run", ablate):
        trial = await engine.execute_court_session(view, run_id=f"R-{case.version}-{mode}-{omit}")
    return trial.verdict.review


def signature(state):
    return [state["outcome"], state.get("selected_option_id"),
            sorted((r["target_id"], r["status"], r["citations"], r["context"]) for r in state["checks"])]


def supported_response(raw, base):
    """A single prompt earns credit only for exact, supported findings."""
    def facts(row):
        return sorted((c["source_id"], c["evidence_id"], c["location"]["quote_line"], c["quote"],
                       c["option"], c["meets"]) for c in row["citations"])

    try:
        expected = {row["target_id"]: row for row in base["checks"]}
        return (len(raw["checks"]) == len(expected) and {r["target_id"] for r in raw["checks"]} == expected.keys()
                and all(row["status"] == expected[row["target_id"]]["status"]
                        and row["hard"] == expected[row["target_id"]]["hard"]
                        and facts(row) == facts(expected[row["target_id"]]) for row in raw["checks"]))
    except (KeyError, TypeError, ValueError):
        return False


@pytest.mark.asyncio
@pytest.mark.parametrize("family", range(len(FAMILIES)))
async def test_paired_routes(family):
    prior = None
    for rev in (False, True):
        case = fixture(family, rev)
        expected = FAMILIES[family][2 + int(rev)]
        start = perf_counter()
        with patch("app.orchestration.routing.priorities", return_value=[]):
            base = await run(case)
        assert base["outcome"] == expected and not base["calls"]
        assert base["selected_option_id"] == ("stable" if expected == ALT else None)
        if prior:
            assert signature(await run(case, prior=prior)) == signature(base)
        prior = base
        frame = dict(family=family, revision=int(rev), expected=expected, routes={})
        frame["routes"]["R0"] = dict(outcome=base["outcome"], calls=0, ms=(perf_counter()-start)*1000)
        view, provider = for_review(case)
        # R1 and R2 consume the SAME response. Verify proposed citations against
        # the independently recomputed approved rows. Never fabricate a mock win.
        answer = await single(view, provider)
        raw = answer.pop("response", {})
        frame["routes"]["R1"] = dict(answer, outcome=raw.get("outcome"))
        assert not answer.get("skipped")
        accepted = answer["valid"] and supported_response(raw, base)
        frame["routes"]["R2"] = dict(outcome=base["outcome"], verified=accepted,
                                      reason="checked" if accepted else "unverified response, local policy", calls=0)
        for route, mode in (("R3", "targeted"), ("R4", "full")):
            start = perf_counter()
            state = await run(case, mode)
            assert signature(state) == signature(base)
            assert state["tasks"]["policy"]["status"] == "complete"
            frame["routes"][route] = dict(outcome=state["outcome"], ms=(perf_counter()-start)*1000,
                calls=len(state["calls"]), attempts=[(c["role"], c["status"], c["input_estimate"],
                    c.get("output_estimate")) for c in state["calls"]], tasks=state["tasks"])
            for role in ("assumption_auditor", "logic_analyst", "theory_analyst", "judge", "sensitivity"):
                if state["tasks"][role]["status"] == "complete":
                    removed = await run(case, mode, omit=role)
                    assert signature(removed) == signature(state)
                    frame.setdefault("omitted", []).append([mode, role, removed["outcome"]])
        print("PAIR", json.dumps(frame))


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["observed_at", "methodology", "environment", "time_window",
                                   "units", "percentile", "workload", "origin"])
async def test_observation_fields(field):
    case = fixture(6)
    case.evidence[0].metadata.pop(field)
    assert (await run(case))["outcome"] == GAP


@pytest.mark.asyncio
async def test_expiry_and_corrections():
    case = fixture(6)
    for days, expected in ((0, YES), (-1, GAP)):
        case.evidence[0].metadata["valid_until"] = str(date.today() + timedelta(days=days))
        assert (await run(case))["outcome"] == expected
    case = fixture(4)
    case.requirements[0].description = "Monthly cost <= $12"
    result = await run(case, "full")
    assert result["outcome"] == GAP and "support" in result["next_check"]
    for text, expected in [("Cost = 7\nCorrection after invoice, actual cost was 19 and exceeded the cap.", NO),
                           ("Cost = 7\nOther | Cost = 19", YES), ("Budget estimate only\nCost = 7", GAP)]:
        case = fixture(6)
        case.evidence[1] = source("bill", text)
        assert (await run(case))["outcome"] == expected


@pytest.mark.asyncio
async def test_boundary_and_names():
    case = fixture(6)
    for limit, expected in (("p95 latency < 89 ms", GAP), ("p95 latency <= 0.089 s", YES),
                            ("Keep the 95th percentile response time below 150 milliseconds", YES)):
        case.claims[0].statement = limit
        assert (await run(case))["outcome"] == expected
    for extra, price, expected in ((130, 4, GAP), (115, 9, GAP), (122, 3, ALT), (112, 14, ALT)):
        for name in ("A", "ZZ"):
            case = fixture(2)
            case.alternatives.insert(0, Alternative(alt_id="second", title=name, description="Other"))
            if name == "ZZ":
                case.alternatives.reverse()
            case.evidence.extend([source("alt", f"{name} | p95 latency = {extra} ms", **META),
                                  source("ops", f"{name} | Operational steps = 2\n{name} | Cost = {price}")])
            case.included_evidence_ids.extend(["alt", "ops"])
            result = await run(case)
            assert result["outcome"] == expected
            assert result["selected_option_id"] == (None if expected == GAP else "stable" if price > 12 else "second")
            if price == 9:
                for priority, identity in (("latency", "second"), ("cost", "stable")):
                    case.comparison_priority = priority
                    assert (await run(case))["selected_option_id"] == identity


@pytest.mark.asyncio
async def test_large_packet_and_failed_advice(monkeypatch):
    case = fixture(6)
    for tail, expected in (("", YES), ("\np95 latency = 500 ms", GAP)):
        case.evidence[0] = source("timing", "Current | p95 latency = 310 ms\n" +
                                  "\n".join(f"p95 latency = {90+i} ms" for i in range(30)) + tail, **META)
        state = await run(case, "full")
        assert state["outcome"] == expected
        assert len(next(r for r in state["checks"] if r["kind"] == "claim")["citations"]) >= 31
        assert all(c["input_estimate"] + c["output_reserve"] <= settings.LLM_CONTEXT_TOKENS
                   for c in state["calls"] if c["status"] == "complete")
    monkeypatch.setattr(settings, "LLM_RUN_TOKEN_LIMIT", 1)
    failed = await run(case, "full")
    assert failed["outcome"] == GAP and failed["tasks"]["judge"]["status"] == "failed"


@pytest.mark.parametrize("fraction", [1, 2])
def test_graph_contribution(fraction, monkeypatch):
    monkeypatch.setattr(settings, "LLM_CONTEXT_TOKENS", settings.LLM_CONTEXT_TOKENS // fraction)
    for links in ([], ["timing"], ["noise"], ["timing", "notice"]):
        case = fixture(6, True)
        case.claims[0].source_evidence_ids = links
        case.evidence.append(source("noise", "Other | p95 latency = 89 ms", **META))
        case.included_evidence_ids.append("noise")
        for method in ("keyword", "metric", "combined", "graph", "reference"):
            start = perf_counter()
            selector = ContextSelector(case, DecisionGraph.from_case(case), {e.evidence_id:e for e in case.evidence})
            if method != "graph":
                selector.edges = {}
            target = case.claims[0]
            record, batches = selector.select(target, keyword_only=method == "keyword", metric_only=method == "metric")
            pool = case.evidence if method == "reference" else [e for batch in batches for e in batch]
            result = assess(case, "bench", target, pool)
            found = {e.evidence_id for e in pool}
            wanted = {"timing", "notice"}
            if method in ("combined", "graph", "reference"):
                assert wanted <= found and not result.citations
            print("GRAPH", json.dumps(dict(method=method, divisor=fraction, links=links,
                ms=(perf_counter()-start)*1000, required=2, found=len(wanted & found), extra=len(found-wanted),
                missing=sorted(wanted-found), bytes=sum(len(e.content.encode()) for e in pool),
                misleading=bool(result.citations), incomplete=bool(record["gaps"]))))


@pytest.mark.asyncio
async def test_partial_source_and_both_price_lines():
    case = fixture(4)
    case.requirements[0].description = "Monthly cost <= $12"
    result = await run(case)
    bill = next(r for r in result["checks"] if r["hard"])
    assert {entry["line"] for entry in bill["context"]} == {1, 2}
    case = fixture(6)
    private = source("hidden", "PRIVATE CANARY")
    private.metadata["source_id"] = case.evidence[0].metadata["source_id"]
    case.evidence.append(private)
    state = await run(case, "full")
    assert state["outcome"] == GAP and "PRIVATE CANARY" not in json.dumps(state)
    private.metadata["source_id"] = "other"
    assert (await run(case))["outcome"] == YES


@pytest.mark.asyncio
async def test_explicit_scope_cannot_imply_all_in_cost():
    case = fixture(4, True)
    case.evidence[1] = source("bill", "Monthly cost = $7")
    assert (await run(case))["outcome"] == GAP
    case.evidence[1] = source("bill", "Monthly cost = $7 including support")
    assert (await run(case))["outcome"] == YES


@pytest.mark.asyncio
async def test_late_retraction_separate_chunk_and_replacement():
    case = fixture(6)
    later = source("second-chunk", "Discard the test results. The rig was misconfigured.")
    later.metadata.update(source_id=case.evidence[0].metadata["source_id"], line_start=300, line_end=300)
    case.evidence.append(later)
    case.included_evidence_ids.append("second-chunk")
    prior = await run(case)
    assert prior["outcome"] == GAP
    assert any(n["line"] == 300 for row in prior["checks"] for n in row["context"])
    fresh = fixture(6)
    fresh.version += 1
    assert signature(await run(fresh, prior=prior)) == signature(await run(fresh))
    assert (await run(fresh))["outcome"] == YES


@pytest.mark.asyncio
async def test_unknown_memory_and_information_note():
    from app.intake import Submission, build_case
    text = "The working set must fit into memory"
    for field in ("assumptions", "known_gaps"):
        for sentence, expected in ((text, GAP), ("Informational: " + text + " because disk fallback is tested", YES)):
            draft = build_case(Submission(problem="A", proposed_decision="B", **{field:[sentence]}))
            case = fixture(6)
            case.assumptions, case.known_gaps = draft.assumptions, draft.known_gaps
            assert (await run(case))["outcome"] == expected


@pytest.mark.asyncio
async def test_quote_is_distinct_from_spend():
    case = fixture(4)
    case.evidence[1] = source("bill", "Quoted monthly cost = $8")
    case.requirements[0].description = "Monthly cost <= $12"
    assert (await run(case))["outcome"] == GAP
    case.requirements[0].description = "Quoted monthly cost <= $12"
    assert (await run(case))["outcome"] == YES
    case.evidence[1] = source("bill", "Monthly cost = $8")
    assert (await run(case))["outcome"] == GAP
