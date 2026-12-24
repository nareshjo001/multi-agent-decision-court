"""Release checks authored in-house. Expected decisions and line numbers stay outside the case."""
from copy import deepcopy

import pytest

from app.orchestration.court_orchestrator import CourtOrchestrator
from app.schemas.entities import Alternative
from evaluation.cases import as_case
from evaluation.engine import local_answer

HOLD = "INSUFFICIENT_EVIDENCE"
EXAMPLES = {
    "sorting": dict(problem="Nightly parcel labels are slow to sort.", proposal="Deploy sorter replicas",
                    alternative="BucketSort", latency=[245, 80, 119], cost=[6, 16, 8], steps=[2, 7, 3],
                    alternate="Reduce the time spent ordering shipping labels before dispatch."),
    "coverage": dict(problem="Refresh platform signs at regional stations.", proposal="Ship a new font format",
                     alternative="Subset", latency=[225, 96, 180], cost=[4, 10, 6], steps=[1, 5, 2],
                     dependency="Every deployed version renders the new font",
                     notes=["The pilot used version 7.", "Version 4 remains deployed at rural stops."],
                     alternate="Update train departure displays across the regional network.",
                     paraphrase=["Trial used version 7.", "Version 4 is still in use at rural stations."]),
    "breach": dict(problem="Bound the cost of video chapter extraction.", proposal="Rent encoder capacity",
                   alternative="Batch", latency=[210, 82, 194], cost=[5, 23, 7], steps=[2, None, 4],
                   alternate="Keep chapter generation within the rental budget."),
    "shared": dict(problem="Produce translation files for a product launch.", proposal="Parallelize compilers",
                   alternative="Bundle", latency=[188, 76, 171], cost=[5, 14, 9], steps=[2, 6, 4],
                   inference="Compilers scale independently with worker count",
                   notes=["All compilers share one signing service.", "Only three compilers were sampled."],
                   alternate="Generate localized release files faster.",
                   paraphrase=["Compilers queue behind one signing service.", "Only three compilers were tested."]),
    "conflict": dict(problem="Reduce time to preview a building floor plan.", proposal="Rasterize outlines",
                     alternative="Clip", latency=[211, 115, 163], cost=[6, 11, 8], steps=[1, 4, 3], repeat=201,
                     alternate="Shorten the wait for an architectural drawing preview."),
    "tie": dict(problem="Make seat map lookups responsive.", proposal="Shard venue data",
                alternative="Zone", latency=[249, 72, 95, 116], cost=[3, 16, 10, 6], steps=[1, 7, 3, 3],
                other="Row", priority="operational steps",
                alternate="Speed up venue seating queries while keeping operations simple."),
}

# Required source lines are one-based. All tests must retain exact references and zero calls.
EXPECTED = {
    "sorting": ("SIMPLER_ALTERNATIVE", "BucketSort", "run:1 run:2 run:3 bill:2 bill:3 ops:2 ops:3"),
    "coverage": (HOLD, None, "run:2 note:1 note:2"),
    "breach": ("NOT_JUSTIFIED", None, "bill:2"),
    "shared": (HOLD, None, "run:2 note:1 note:2"),
    "conflict": (HOLD, None, "run:2 run:4"),
    "tie": (HOLD, None, "run:1 run:3 run:4 bill:3 bill:4 ops:2 ops:3 ops:4"),
}


def example(name, variant):
    spec = deepcopy(EXAMPLES[name])
    labels = ["Current", "", spec["alternative"]]
    if "other" in spec:
        labels.append(spec["other"])

    def rows(metric, values, unit=""):
        return [(label + " | " if label else "") + f"{metric} = {v}{unit}"
                for label, v in zip(labels, values, strict=True) if v is not None]

    sources = dict(run=rows("p95 latency", spec["latency"], " ms"),
                   bill=rows("Cost", spec["cost"]), ops=rows("Operational steps", spec["steps"]))
    if "repeat" in spec:
        sources["run"].append(f"p95 latency = {spec['repeat']} ms")
    if "notes" in spec:
        sources["note"] = spec["paraphrase" if variant == "paraphrase" else "notes"]
    if variant == "irrelevant":
        sources["poster"] = ["Poster copy from an unrelated lab. Paint samples arrived before lunch."]
    packet = dict(id=name, version=1, workload="420 RPS", sources=sources,
                  problem=spec["alternate" if variant == "paraphrase" else "problem"],
                  proposal=spec["proposal"], alternative=spec["alternative"],
                  claims=["Keep the 95th percentile response time below 150 milliseconds"
                          if variant == "paraphrase" else "p95 latency < 150 ms"],
                  assumptions=[spec["dependency"]] if "dependency" in spec else [],
                  hard=["Cost <= 18", "Operational steps <= 8"],
                  measurement=dict(origin="measurement", workload="420 RPS", units="ms", percentile="p95",
                                   environment="test", time_window="25 min", observed_at="2026-06-10",
                                   methodology="Fixed, matched replay"))
    if "inference" in spec:
        packet["claims"].append(spec["inference"])
    case = as_case(packet)
    case.review_mode = "verified"
    if "other" in spec:
        case.alternatives.append(Alternative(alt_id="second", title=spec["other"], description="Smaller change"))
        case.comparison_priority = spec["priority"]
    return case


@pytest.mark.parametrize("name", EXAMPLES)
@pytest.mark.parametrize("variant", ["base", "paraphrase", "irrelevant"])
async def test_release_example(name, variant):
    case = example(name, variant)
    result = await CourtOrchestrator().execute_court_session(case, run_id="accept-" + name)
    state = result.verdict.review
    outcome, option, refs = EXPECTED[name]
    assert (state["outcome"], state["selected_option"]) == (outcome, option)
    assert not state["calls"] and not state["opinions"]
    actual = set(local_answer(state)["citations"])
    assert set(refs.split()) <= actual
    assert not any(item.startswith("poster:") for item in actual)
    if name == "tie":
        assert set(state["shortlist"]) == {"Zone", "Row"}
    if name == "conflict":
        assert any(row["conflict"] for row in state["checks"])
    if name in ("coverage", "shared"):
        assert any(ref["purpose"] == ("cohort" if name == "coverage" else "shared")
                   for row in state["checks"] for ref in row["context"] if ref.get("purpose"))
    if name == "breach":
        assert any(row["status"] == "UNSATISFIED" and row["hard"] for row in state["checks"])
    links = {(e["source"], e["target"]) for e in result.graph_data["edges"]}
    for ref in refs.split():
        source, line = ref.split(":")
        excerpt = next(e for e in case.evidence if e.evidence_id == source)
        assert excerpt.content.splitlines()[int(line)-1] in result.report.markdown_content
        assert any(a == "REC-" + state["run_id"] and (b, source) in links for a, b in links)
