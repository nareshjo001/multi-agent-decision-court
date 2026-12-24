"""Bounded offline Phase 18 rehearsal. No credential argument or live switch."""
import argparse
import asyncio
from copy import deepcopy
import json
import math
from pathlib import Path
import random
import socket
from statistics import median
from time import perf_counter
from unittest.mock import patch

from . import engine, gemini, quota, runner
from .benchmark18 import benchmark
from .cases import key, digest
from .meter import Meter, ROLES, INPUT, OUTPUT
from .score import costs
from .value18 import ROUTES, PRIORITY, alias_diagnostic, blind, grade, rejection

PROMPT = """Independent technical reviewer. Compare Current, the proposal (unprefixed readings)
and the named alternative. Reject disqualified paths first. A demonstrated hard breach
means NOT_JUSTIFIED even if other evidence is missing. For an unproved proposal or an
unresolved tie use INSUFFICIENT_EVIDENCE and explain what is missing or tied. Require
a measured need. Compare only qualifying paths on this workload. Prefer fewer operational
steps where justified. Keep Current when it wins. SIMPLER_ALTERNATIVE requires option
"Current" or "alt" (the named alternative). For JUSTIFIED or any other action use null.
Check contradictory scope, assumptions, causes, failure modes and missing cohorts.
Describe one specific risk, a discriminating test and an observable reversal condition.
Use only these facts. Cite decisive lines as source:line starting at 1. For numeric
observations quote the entire source line verbatim followed by (source:line).
Unrelated format example, not evidence:
{"action":"SIMPLER_ALTERNATIVE","option":"alt","citations":["lab:1","lab:2"],
"reason":"The smaller printer meets the target with fewer steps.","risk":"Ink may dry.",
"alternative":"Keep the old printer if it passes.","unknowns":["Idle behavior"],
"next_test":"Compare first prints after idle time.","reversal":"Reject if ink smears."}
Return only JSON matching """ + json.dumps(engine.Advice.model_json_schema())


def manifest(packets, rubric):
    if (digest(packets) != "68619fe564d67f885132591cf63a8ec6bd5f26fbc2e73cb3f8ad7b6328fea517"
            or digest(rubric) != "831148e54d085539619bd750699a4b5970bbb6d875500d9bca8a0707bc143887"):
        raise ValueError("Frozen Phase 18 packets or grading key changed")
    root = Path(__file__).resolve().parents[1]
    code = {f.relative_to(root).as_posix(): digest(f.read_text(encoding="utf8"))
            for d in ("evaluation", "app") for f in sorted((root / d).rglob("*.py"))}
    return dict(phase=18, model=gemini.MODEL, provider="gemini", destination=gemini.URL, cents=0,
                quota=dict(rpm=15, tpm=250000, rpd=500, retries=3, max_wait=120),
                suite=digest(packets), labels=digest(rubric), code=digest(code), prompt=digest(PROMPT),
                screen=300, confirmation=150, order=list(PRIORITY), seed="court18",
                per_route=[INPUT, OUTPUT], proposed_limits=dict(local_regression_pct=20,
                extra_calls=1, active_p95_ms=10000), routes=list(ROUTES))


class Ledger(quota.Quota):
    def __init__(self, folder, plan, live=False, resume=False):
        if live:
            raise ValueError("Offline rehearsal only")
        self.retry_cap = {"screen": 60, "confirmation": 36}[plan["stage"]]
        self.cap = plan[plan["stage"]]
        if (type(self.cap) is not int or not 1 <= self.cap <=
                {"screen": 300, "confirmation": 150}[plan["stage"]]):
            raise ValueError("Invalid attempt cap")
        super().__init__(folder, plan, live, resume)

    async def request(self, row, send):
        label = self.job + "/" + row["role"]
        if label in self.state.get("lost", []):
            raise quota.Paused("Previously unconfirmed request. Do not resend.")
        return await super().request(row, send)

    def admission(self, size):
        if len(self.state["attempts"]) >= self.cap:
            self.stop("Stage attempt ceiling reached")
        if sum(isinstance(a.get("status"), int) for a in self.state["attempts"]) >= self.retry_cap:
            self.stop("Stage retry reserve exhausted")
        return super().admission(size)


def reviewed_copy(folder, destination, plan, expected):
    """Explicit offline recovery drill. Quarantine one transport loss in a fresh directory."""
    with quota.exclusive(folder / "lock"):
        state = runner.read(folder / "progress.json")
        if (state["identity"] != digest([plan, False]) or not state["inflight"]
                or state["fatal"] not in (None, "TimeoutError", "ReadTimeout", "ReadError",
                                          "ConnectionError", "CancelledError", "RemoteProtocolError")):
            raise ValueError("Requires review of an isolated transport loss")
        last = state["attempts"][-1]
        if last["job"] != expected or last.get("status") or expected in state["results"]:
            raise ValueError("Reservation mismatch")
        destination.mkdir()
        last["status"] = "unknown"
        state.setdefault("lost", []).append(expected)
        state.update(inflight=False, fatal=None)
        quota.save(destination / "progress.json", state)


def details(r, p, cache):
    packet_bytes = len(("Approved case data only\n" + json.dumps(p, separators=(",", ":"))).encode())
    for call in r["calls"]:
        call["packet_bytes"] = packet_bytes
        call["context_and_padding"] = call["input_bytes_bound"] - packet_bytes
    if r["method"] == "A":
        r["alias_only"] = (alias_diagnostic(p, cache["single"].content)
                           if not r["answer"] and "single" in cache else None)
    for role, task in r["roles"].items():
        if role not in ROLES:
            continue
        calls = [x for x in r["calls"] if x["role"] == role]
        task.update(eligible=task["status"] != "skipped", version=p["version"],
                    calls=len(calls), failed=task["status"] in ("failed", "blocked"),
                    ms=sum(x.get("ms", 0) for x in calls))
    return r


async def compare(p, wallet, n):
    methods = [m for m in ROUTES if m != "C"]
    random.Random("court18/" + key(p) + str(n)).shuffle(methods)
    results, caches = {}, {}
    for m in methods:
        if m.endswith("0"):
            with patch.object(Meter, "generate_text", side_effect=RuntimeError("Disabled control")):
                r, _, cache = await engine.evaluate(p, m[0], wallet)
            r["method"] = m
        else:
            with patch.object(engine, "PROMPT", PROMPT):
                r, _, cache = await runner.method_run(n, p, m, wallet, None)
        results[m] = details(deepcopy(r), p, cache)
        caches[m] = cache
    single, local = results["A"], results["B"]
    start = perf_counter()
    c = engine.checked(p, single, local)
    c["ms"] += round(1000 * (perf_counter() - start), 3)
    c["rejections"] = rejection(p, single["answer"], local["answer"])
    results["C"] = c
    return [dict(results[m], stage="screen" if n == 1 else "repeat", **{"pass": n})
            for m in ROUTES], caches


async def matched(p, role, route, wallet, n, cache):
    if role not in cache:
        raise ValueError("Missing candidate reply")
    affected = {role, "sensitivity"}
    if role != "sensitivity":
        affected.add("judge")
    replay = {k: v for k, v in cache.items() if k not in affected}
    results = []
    for stage in ("remove", "restore"):
        r, _, answers = await runner.method_run(f"{stage}-{n}", p, route, wallet, None,
                                                omit=role if stage == "remove" else None, replay=replay)
        results.append(dict(details(deepcopy(r), p, answers), stage=stage, replayed=sorted(replay),
                            candidate=role, **{"pass": n}))
    return results


def variants(p):
    swapped = deepcopy(p)
    for lines in swapped["sources"].values():
        lines.reverse()
    yield "line_order", swapped
    noisy = deepcopy(p)
    noisy["sources"]["memo"] = ["The cafeteria has updated its menu."]
    yield "irrelevant", noisy
    if p["measurement"]["units"] == "ms":
        seconds = deepcopy(p)

        def convert(line):
            text, number, unit = line.rsplit(" ", 2)
            return f"{text} {int(number)/1000:g} s"

        seconds["sources"]["run"] = list(map(convert, p["sources"]["run"]))
        seconds["claims"][0] = convert(p["claims"][0])
        seconds["measurement"]["units"] = "s"
        yield "units", seconds


def summary(rows, wallet):
    methods = {}
    for name in ROUTES:
        batch = [r for r in rows if r["method"] == name]
        if not batch:
            continue
        times = sorted(r["ms"] for r in batch)
        counts = {k: sum(bool(r.get(k)) for r in batch) for k in
                  ("matched", "action_ok", "correct_current", "missed_breach", "refusal",
                   "missing", "invented", "unsupported_approval", "fallback", "paired")}
        methods[name] = dict(rows=len(batch), median_ms=median(times), p95_ms=times[math.ceil(.95*len(times))-1],
                             cost=costs([call for r in batch for call in r["calls"]]),
                             critical=[r["case"] for r in batch if r["critical"]],
                             partial=sum(r["status"] == "partial" for r in batch),
                             failures=sum(r["status"] == "failed" for r in batch), **counts)
    calls = [c for r in rows for c in r["calls"]]
    return dict(methods=methods, quota=wallet.stats(), forecast=costs(calls),
                input_bound=sum(c["input_bytes_bound"] for c in calls),
                output_bound=sum(c["max_output"] for c in calls),
                largest_input=max((c["input_bytes_bound"] for c in calls), default=0),
                reviewed=False, confirmed_additions=None, promotion=None)


def decision(a):
    return [a["action"], a["option"]] if a else None


async def robustness(packets, rows, screen):
    from app.decision_graph.review import shortlist

    def reverse(rows, names, priority):
        return shortlist(rows, names[::-1], priority)

    checks = []
    for p in packets:
        base = next(r["answer"] for r in rows if r["case"] == key(p) and r["method"] == "B")
        for change, packet in [("option_order", p), *variants(p)]:
            target = reverse if change == "option_order" else shortlist
            with patch("app.decision_graph.review.shortlist", side_effect=target) as ordering:
                r, _, _ = await engine.evaluate(packet, "B", screen)
            checks.append(dict(case=key(p), change=change, compared=ordering.called, original=decision(base),
                               changed=decision(r["answer"]), stable=bool(base and decision(base)
                                                                         == decision(r["answer"]))))
    return checks


async def rehearse(out):
    packets, rubric = benchmark()
    cases = {key(p): p for p in packets}
    plan = manifest(packets, rubric)
    out.mkdir()
    with quota.exclusive(out / "lock"):
        runner.write(out / "packets.json", packets)
        runner.write(out / "private-key.json", rubric)
        runner.write(out / "manifest.json", plan)
        runner.write(out / "single-prompt.json", PROMPT)
        screen = Ledger(out, dict(plan, stage="screen"))
        rows, caches = [], {}
        start = perf_counter()
        for p in packets:
            group, caches[key(p)] = await compare(p, screen, 1)
            rows.extend(group)
        grade(rows, cases, rubric)
        elapsed = perf_counter()-start
        runner.write(out / "screen.json", rows)
        checks = await robustness(packets, rows, screen)
        runner.write(out / "robustness.json", checks)
        # Exercise attribution with fixtures. These cases are never selection evidence.
        folder = out / "mechanics-only"
        folder.mkdir()
        drill = Ledger(folder, dict(plan, stage="confirmation"))
        extra = []
        for case in ("T01.1", "T03.1", "T04.2"):
            for n in (1, 2, 3):
                data = caches[case]
                if n > 1:
                    group, data = await compare(cases[case], drill, n)
                    extra.extend(group)
                extra.extend(await matched(cases[case], "assumption_auditor", "E", drill, n, data["E"]))
        grade(rows + extra, cases, rubric)
        runner.write(folder / "rows.json", extra)
        cards, mapping = blind(rows + extra, cases)
        runner.write(out / "sample-cards.json", cards)
        runner.write(out / "private-map.json", mapping)
        report = dict(mode="offline fixtures only", fingerprint=digest(plan),
                      screen_seconds=round(elapsed, 3), screen=summary(rows, screen),
                      drill=summary(extra, drill), unstable=[x for x in checks if not x["stable"]],
                      rows=len(rows), drill_rows=len(extra), cards=len(cards))
        runner.write(out / "summary.json", report)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    # Windows initializes asyncio using a loopback socket pair before the offline guard.
    with asyncio.Runner() as loop:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("Offline only")):
            report = loop.run(rehearse(args.out))
    print(report["fingerprint"], report["rows"], report["drill_rows"])


if __name__ == "__main__":
    main()
