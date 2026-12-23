"""Evaluate frozen synthetic cases in an isolated process. Offline unless explicitly unlocked."""
import argparse
import asyncio
from contextlib import nullcontext
import json
import os
from pathlib import Path
import random
import socket
from unittest.mock import patch

from .cases import digest, key, suite
from .engine import PROMPT, checked, evaluate, parse_advice
from .gold import answer
from .graph import graph_suite
from .meter import MODEL, IN, OUT, URL, Wallet, ROLES
from .score import apply_ratings, blind, grade, summarize


def write(path, data):
    with path.open("x", encoding="utf8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, allow_nan=False)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def manifest(cases, options):
    labels = list(map(answer, cases))
    if (digest(cases) != "d4cc09f864aee50f6b50f067d254ee5383c85b0e93a51b15487b4ca0b46a5fb0"
            or digest(labels) != "754850bd9d82d8dc6cdea31e7c095a0b0eb05d24e51f556d2e60477db9999486"):
        raise ValueError("Frozen suite or key changed")
    root = Path(__file__).resolve().parent.parent
    code = {path.relative_to(root).as_posix(): digest(path.read_text(encoding="utf8"))
            for folder in ("evaluation", "app") for path in sorted((root / folder).rglob("*.py"))}
    return dict(model=MODEL, destination=URL, prices_per_million=[IN/1000, OUT/1000],
                suite=digest(cases), key=digest(labels), code=digest(code), prompt=digest(PROMPT),
                cents=options.cents, passes=options.passes, omit_roles=options.ablate, families=options.families)


def unlock(args, plan):
    if not args.live:
        if args.approve:
            raise ValueError("Offline mode needs no approval")
        return None
    if os.environ.get("COURT_BENCH_LIVE") != "AUTHORIZED" or args.approve != digest(plan):
        raise ValueError("Explicit live approval must match this exact offline plan")
    token = os.environ.get("COURT_BENCH_KEY", "").strip()
    if not token:
        raise ValueError("Dedicated project credential missing")
    return token


async def batch(cases, options, wallet, token, out):
    rows = []
    for n in range(1, options.passes+1):
        pending = []
        for p in cases:
            methods = list("ABDE")
            random.Random(key(p) + str(n)).shuffle(methods)
            results = {}
            for method in methods:
                result, _, cache = await evaluate(p, method, wallet, token)
                results[method] = result
                if options.ablate and method in "DE":
                    for role in ROLES:
                        if result["roles"].get(role, {}).get("status") == "complete":
                            pending.append((p, method, role, cache))
            results["C"] = checked(p, results["A"], results["B"])
            rows.extend(dict(results[m], **{"pass": n}) for m in "ABCDE")
        write(out / f"primary-{n}.json", rows[-len(cases)*5:])
        # Replay independent upstream calls. Recompute dependent judge and sensitivity when needed.
        for p, method, role, cache in pending:
            affected = {role}
            if role != "sensitivity":
                affected.update(["judge", "sensitivity"])
            reuse = {k: v for k, v in cache.items() if k not in affected}
            result, _, _ = await evaluate(p, method, wallet, token, omit=role, replay=reuse)
            result["replayed"] = sorted(reuse)
            result["pass"] = n
            rows.append(result)
    return rows


def repeatability(rows):
    by_case = {}
    for r in rows:
        if r["omit"]:
            continue
        a = r["answer"] or {}
        by_case.setdefault(r["method"] + "/" + r["case"], []).append(
            [a.get("action"), a.get("option"), r["status"]])
    return {k: v for k, v in by_case.items() if len(v) > 1 and any(x != v[0] for x in v)}


async def run(args):
    cases = suite()
    lookup = {key(p): p for p in cases}
    plan = manifest(cases, args)
    token = unlock(args, plan)
    cases = [p for p in cases if p["id"] in args.families]
    out = args.out
    wallet = Wallet(args.cents, out / "reservations-nanousd.txt" if token else None)
    out.mkdir(parents=True, exist_ok=False)
    write(out / "plan.json", dict(plan=plan, fingerprint=digest(plan), mode="LIVE" if token else "OFFLINE"))
    write(out / "packets.json", lookup)
    write(out / "rubric.json", {k: answer(p) for k, p in lookup.items()})
    write(out / "chatgpt.json", {key(p): PROMPT + "\nApproved case data only\n" +
                                json.dumps(p, separators=(",", ":")) for p in cases})
    write(out / "responses-template.json", dict(model="", date="", answers={key(p): None for p in cases}))
    graph = await graph_suite(wallet)
    write(out / "graph.json", graph)
    rows = await batch(cases, args, wallet, token, out)
    grade(rows, lookup)
    cards, codes = blind(rows, lookup)
    write(out / "rows.json", rows)
    write(out / "blind.json", cards)
    write(out / "mapping-private.json", codes)
    summary = dict(mode="LIVE" if token else "OFFLINE", stopped=wallet.halted,
                   ledger_usd=wallet.total/1e9, unstable=repeatability(rows), passes=summarize(rows))
    write(out / "summary.json", summary)
    print(summary["mode"], len(rows), "rows,", len(graph), "graph checks, ledger USD", summary["ledger_usd"])
    print("Plan fingerprint", digest(plan))
    if wallet.halted or any(r["status"] != "complete" for r in rows):
        raise SystemExit("Incomplete attempts retained. Review rows and cost before proceeding.")


def import_comparison(source, responses, out):
    """Combine manually collected ChatGPT outputs with the first pass, without contacting a service."""
    plan = read(source / "plan.json")
    cases = {key(p): p for p in suite()}
    if plan["plan"]["suite"] != digest(suite()) or plan["plan"]["key"] != digest(list(map(answer, suite()))):
        raise ValueError("Different benchmark")
    rows = [r for r in read(source / "rows.json") if r["pass"] == 1 and not r["omit"]]
    inputs = read(responses)
    expected = {r["case"] for r in rows}
    if set(inputs["answers"]) != expected or not inputs["model"] or not inputs["date"]:
        raise ValueError("Record product model, date and each attempted case. Use null for failures.")
    for case, content in inputs["answers"].items():
        try:
            value = parse_advice(content) if isinstance(content, str) else None
        except ValueError:
            value = None
        rows.append(dict(case=case, method="ChatGPT", answer=value, advice=[], roles={}, omit=None,
                         status="complete" if value else "failed", calls=[], ms=0, **{"pass": 1}))
    grade(rows, cases)
    cards, mapping = blind(rows, cases)
    out.mkdir(parents=True, exist_ok=False)
    write(out / "plan.json", dict(plan, comparison=dict(product=inputs["model"], date=inputs["date"])))
    write(out / "packets.json", cases)
    write(out / "rows.json", rows)
    write(out / "mapping-private.json", mapping)
    write(out / "blind.json", cards)
    write(out / "summary.json", dict(mode=plan["mode"], passes=summarize(rows)))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cents", type=int, required=True)
    parser.add_argument("--ablate", action="store_true")
    parser.add_argument("--passes", type=int, choices=(1, 3), default=1)
    ids = sorted({p["id"] for p in suite()})
    parser.add_argument("--families", nargs="+", choices=ids, default=ids)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--approve")
    parser.add_argument("--ratings", type=Path)
    parser.add_argument("--compare", type=Path, nargs=2, metavar=("RUN", "RESPONSES"))
    args = parser.parse_args()
    if len(set(args.families)) != len(args.families):
        parser.error("Repeated family")
    if args.compare:
        if args.ratings or args.live or args.approve:
            parser.error("Import is a separate offline operation")
        import_comparison(*args.compare, args.out)
        return
    if args.ratings:
        if args.live or args.approve:
            parser.error("Ratings are local only")
        rows = read(args.out / "rows.json")
        cards = read(args.ratings)
        packets = read(args.out / "packets.json")
        if any(c["packet"] != packets[key(c["packet"])] for c in cards):
            parser.error("Altered packet")
        apply_ratings(rows, read(args.out / "mapping-private.json"), cards)
        write(args.out / "rated.json", dict(mode=read(args.out / "plan.json")["mode"], passes=summarize(rows, rated=True)))
        return
    guard = nullcontext() if args.live else patch.object(socket.socket, "connect",
                                                        side_effect=AssertionError("Network disabled"))
    # Windows creates a private loopback socket pair when the event loop starts.
    with asyncio.Runner() as loop:
        with guard:
            loop.run(run(args))
