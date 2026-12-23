"""No provider calls. Compare fresh, incremental, content-only and full source reviews."""
from unittest.mock import patch

from app.decision_graph.context import ContextSelector
from .cases import key, packet
from .engine import evaluate


def signature(state):
    return [state["outcome"], state.get("selected_option_id"),
            [(c["target_id"], c["status"], c["citations"], c["context"]) for c in state["checks"]]]


async def diagnose(p, wallet, prior=None):
    select = ContextSelector.select
    report = {}
    states = {}
    for mode in ("graph", "flat", "keywords", "cached"):
        if mode == "cached" and not prior:
            continue
        volume = {}

        def capture(selector, target, **kwargs):
            metadata, groups = select(selector, target, keyword_only=mode == "keywords")
            if mode == "flat":
                groups = [list(selector.sources.values())]
                metadata["evidence_ids"] = list(selector.sources)
            tid = getattr(target, "claim_id", None) or target.req_id
            volume[tid] = sum(len(e.content.encode()) for group in groups for e in group)
            return metadata, groups

        with patch.object(ContextSelector, "select", capture):
            r, state, _ = await evaluate(p, "B", wallet, prior=prior if mode == "cached" else None)
        if r["calls"] or not state:
            raise RuntimeError("Local graph diagnostic failed for " + key(p))
        states[mode] = state
        reused = state["impact"]["reused"]
        baseline = states["graph"]
        def decisions(s):
            return (s["outcome"], s.get("selected_option_id"),
                    [(r["target_id"], r["status"]) for r in s["checks"]])

        report[mode] = dict(same_as_graph=signature(state) == signature(baseline),
                            same_decisions=decisions(state) == decisions(baseline),
                            same_references=r["answer"]["citations"] == report.get("graph", {}).get(
                                "refs", r["answer"]["citations"]),
                            selected={k: v["evidence_ids"] for k, v in state["selection"].items()},
                            action=state["outcome"], refs=r["answer"]["citations"],
                            bytes_selected=sum(volume.values()), ms=r["ms"],
                            bytes_to_recheck=sum(v for k, v in volume.items() if k not in reused),
                            reused=reused, recomputed=state["impact"]["recomputed"])
    # Compare the coupled local dispute stages as a group. Never bypass a required verifier.
    local, state, _ = await evaluate(p, "L", wallet)
    if local["calls"] or not state:
        raise RuntimeError("Local debate isolation failed")
    report["local_debate"] = dict(issues=len(state["disputes"]),
                                  changed_action=state["outcome"] != states["graph"]["outcome"],
                                  changed_objection=state["objection"] != states["graph"]["objection"],
                                  disputes=local["disputes"])
    return report, states["graph"]


async def graph_suite(wallet):
    rows = []
    for i in range(12):
        first, prior = await diagnose(packet(i), wallet)
        second, _ = await diagnose(packet(i, True), wallet, prior)
        rows.extend([dict(case=key(packet(i)), modes=first), dict(case=key(packet(i, True)), modes=second)])
    for size in (4, 24, 80):
        for conflict in (False, True):
            p = packet(0, noise=size)
            if conflict:
                p["sources"]["contrary"] = ["p95 latency = 210 ms"]
            data, _ = await diagnose(p, wallet)
            rows.append(dict(case=f"noise-{size}-conflict-{conflict}", modes=data))
    return rows
