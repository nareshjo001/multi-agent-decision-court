"""Phase 20 Stage 1. Freeze inputs before a disconnected rehearsal. No credential or live option."""
import argparse
import asyncio
from collections import Counter
from copy import deepcopy
import math
from pathlib import Path
import random
import socket
from statistics import median
from unittest.mock import patch

from . import engine, gemini, quota, runner
from .benchmark20 import benchmark
from .cases import digest, key
from .meter import INPUT, OUTPUT, ROLES
from .phase18 import Ledger, PROMPT, details, variants, decision
from .score import costs
from .value20 import CONTROLS, ROUTES, RULES, blind, grade

SINGLE = PROMPT.replace("Compare Current", "The run measurement metadata applies only to run lines. "
                        "A numeric claim is a goal. Hard limits are separately listed. "
                        "Check whether the observed load matches the required workload. "
                        "Compare Current")
PIN = "a89affd150beab3217c7ef36a33ca249c0df0b8afc20efafbc9c66da5139edf7"


def materials():
    packets, answers = benchmark()
    if (len(packets) != 24 or len(answers) != 24 or len({p["problem"] for p in packets}) != 24
            or {key(p) for p in packets} != set(answers)):
        raise ValueError("Expected 24 independent decisions")
    for p in packets:
        expected = answers[key(p)]
        if (not expected["decisive"] or not set(expected["decisive"] + expected["contradictory"])
                <= engine.references(p)):
            raise ValueError("Unknown line in key")
    return {"packets.json": packets, "private-key.json": answers, "rules.json": RULES,
            "single-prompt.json": SINGLE}


def plan(data):
    if digest(data) != PIN:
        raise ValueError("Frozen scenarios, prompt or scoring changed")
    root = Path(__file__).resolve().parents[1]
    files = {f.relative_to(root).as_posix(): digest(f.read_text(encoding="utf8"))
             for d in ("app", "evaluation") for f in sorted((root/d).rglob("*.py"))}
    return dict(phase=20, version=1, provider="gemini", destination=gemini.URL,
                model=gemini.MODEL, cents=0, seed="decision20-v1", code=digest(files),
                frozen=PIN, hashes={name: digest(v) for name, v in data.items()},
                routes=ROUTES, controls=CONTROLS, per_route=[INPUT, OUTPUT],
                screen=240, confirmation=150,
                quota=dict(rpm=15, tpm=250000, rpd=500, retries=3, max_wait=120))


def freeze(folder):
    data = materials()
    manifest = plan(data)
    folder.mkdir()
    for name, value in data.items():
        runner.write(folder/name, value)
    runner.write(folder/"manifest.json", manifest)
    return digest(manifest)


def verify(folder):
    expected = plan(materials())
    saved = runner.read(folder/"manifest.json")
    data = {name: runner.read(folder/name) for name in expected["hashes"]}
    if digest(saved) != digest(expected) or digest(data) != PIN:
        raise ValueError("Frozen plan mismatch. Preserve the original files.")
    return expected, data["packets.json"], data["private-key.json"]


def present(row, label, packet, cache):
    r = details(deepcopy(row), packet, cache)
    r["method"] = label
    if label != "A":
        # Reconstruct only advice exposed in Phase 19. Never credit a hidden judge rationale.
        r["advice"] = [o["text"] for o in r.get("opinions", [])]
        r["advice"].extend("Untested stress test · " + q for q in r.get("suggestions", []))
        if r["proposed"]:
            r["advice"].append("Advisory label · " + r["proposed"])
        r.pop("judge_draft", None)
    r["eligible"] = [role for role in ROLES if r["roles"].get(role, {}).get("eligible")]
    return r


async def disabled(packet, method, wallet):
    original = engine.ReviewPlan.run

    async def local_only(self, role, action, **kwargs):
        if role in ROLES:
            if self.tasks[role]["status"] == "planned":
                self.tasks[role].update(status="skipped", reason="Disabled comparison")
            return None
        return await original(self, role, action, **kwargs)

    with patch.object(engine.ReviewPlan, "run", local_only):
        r, _, cache = await engine.evaluate(packet, method, wallet)
    if r["calls"] or cache:
        raise ValueError("A disabled control attempted inference")
    return r


async def compare(packet, wallet, n=1):
    if wallet.live:
        raise ValueError("Offline only")
    order = list(ROUTES)
    random.Random("decision20-v1/" + key(packet) + str(n)).shuffle(order)
    rows, caches = {}, {}
    for label in order:
        method = ROUTES[label]
        with patch.object(engine, "PROMPT", SINGLE):
            r, _, cache = await runner.method_run(n, packet, method, wallet, None)
        rows[label] = present(r, label, packet, cache)
        caches[label] = cache
        if label in CONTROLS:
            name = CONTROLS[label]
            control = await disabled(packet, method, wallet)
            rows[name] = present(control, name, packet, {})
            rows[label]["same_verified_answer"] = bool(r["answer"] and r["answer"] == control["answer"])
    return [dict(rows[m], repetition=n) for m in (*ROUTES, *CONTROLS.values())], caches


async def matched(packet, wallet, route, role, n, cache):
    if wallet.live or route not in CONTROLS or role not in ROLES or role not in cache:
        raise ValueError("Invalid offline comparison")
    affected = {role, "sensitivity"}
    if role != "sensitivity":
        affected.add("judge")
    replay = {k: v for k, v in cache.items() if k not in affected}
    rows = []
    for stage in ("remove", "restore"):
        r, _, replies = await runner.method_run(f"{stage}-{role}-{n}", packet, ROUTES[route], wallet, None,
                                                omit=role if stage == "remove" else None, replay=replay)
        row = present(r, route, packet, replies)
        rows.append(dict(row, stage=stage, candidate=role, replayed=sorted(replay), repetition=n))
    return rows


async def checks(packet, original, wallet):
    from app.decision_graph.review import shortlist
    tests = []
    for name, changed in [("option_order", packet), *variants(packet)]:
        def reverse(rows, names, priority):
            return shortlist(rows, list(reversed(names)), priority)

        target = reverse if name == "option_order" else shortlist
        with patch("app.decision_graph.review.shortlist", side_effect=target) as ordered:
            r, _, _ = await engine.evaluate(changed, "L", wallet)
        ok = ordered.called and original and decision(original) == decision(r["answer"])
        tests.append(dict(case=key(packet), change=name, stable=bool(ok), original=decision(original),
                          changed=decision(r["answer"])))
    return tests


def summarize(rows, wallet):
    methods = {}
    for label in (*ROUTES, *CONTROLS.values()):
        group = [r for r in rows if r["method"] == label]
        times = sorted(r["ms"] for r in group)
        calls = [c for r in group for c in r["calls"]]
        methods[label] = dict(rows=len(group), status=dict(Counter(r["status"] for r in group)),
                              triggered=sum(bool(r["eligible"]) for r in group),
                              roles=dict(Counter(c["role"] for c in calls)),
                              median_ms=median(times), p95_ms=times[math.ceil(.95*len(times))-1],
                              forecast=costs(calls) if calls else {"calls": 0},
                              matched=sum(r["matched"] for r in group) if label == "B" else None,
                              altered=[r["case"] for r in group if r.get("same_verified_answer") is False])
    calls = [c for r in rows for c in r["calls"]]
    return dict(methods=methods, quota=wallet.stats(), forecast=costs(calls),
                input_bound=sum(c["input_bytes_bound"] for c in calls),
                output_bound=sum(c["max_output"] for c in calls),
                largest_input=max(c["input_bytes_bound"] for c in calls),
                reviewed=False, agent_value=None, promotion=None)


async def rehearse(frozen, out):
    manifest, packets, answers = verify(frozen)
    cases = {key(p): p for p in packets}
    out.mkdir()
    with quota.exclusive(out/"lock"):
        wallet = Ledger(out, dict(manifest, stage="screen"))
        rows, checks_run, cache = [], [], {}
        schedule = packets.copy()
        random.Random(manifest["seed"]).shuffle(schedule)
        for p in schedule:
            group, cache[key(p)] = await compare(p, wallet)
            rows.extend(group)
            checks_run.extend(await checks(p, group[1]["answer"], wallet))
        for r in rows:
            grade(r, cases[r["case"]], answers[r["case"]])
        runner.write(out/"screen.json", rows)
        runner.write(out/"robustness.json", checks_run)
        cards, mapping = blind(rows, cases)
        runner.write(out/"sample-cards.json", cards)
        runner.write(out/"private-map.json", mapping)

        # Exercise removal and restoration without selecting any supposed gains from simulated text.
        drill = out/"mechanics-only"
        drill.mkdir()
        confirmation = Ledger(drill, dict(manifest, stage="confirmation"))
        extra = []
        for case, route, role in (("U02.1", "C", "assumption_auditor"), ("U07.1", "D", "theory_analyst"),
                                  ("U19.1", "E", "logic_analyst")):
            for n in (1, 2, 3):
                replies = cache[case]
                if n > 1:
                    group, replies = await compare(cases[case], confirmation, n)
                    extra.extend(group)
                extra.extend(await matched(cases[case], confirmation, route, role, n, replies[route]))
        runner.write(drill/"rows.json", extra)
        problems = [r["case"] + "/" + r["method"] for r in rows + extra
                    if r["status"] != "complete" or r.get("same_verified_answer") is False]
        result = dict(mode="offline simulation only", fingerprint=digest(manifest), rows=len(rows),
                      screen=summarize(rows, wallet), drill_rows=len(extra), drill=confirmation.stats(),
                      execution_problems=problems, checks=len(checks_run),
                      unstable=[x for x in checks_run if not x["stable"]], cards=len(cards))
        runner.write(out/"summary.json", result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--frozen", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.freeze:
        print(freeze(args.frozen))
        return
    with asyncio.Runner() as loop:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("Offline only")):
            result = loop.run(rehearse(args.frozen, args.out))
    print(result["fingerprint"], result["rows"], result["checks"])
    if result["execution_problems"] or result["unstable"]:
        raise SystemExit("Inspect summary.json. Preserve all failed rows.")


if __name__ == "__main__":
    main()
