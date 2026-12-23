"""Mechanical checks, blinded observations and paired comparisons. No model judges itself."""
from collections import Counter
from itertools import combinations
from statistics import median
import math
import secrets

from .cases import key
from .engine import references
from .gold import answer, YES, NO, ALT, GAP
from .meter import IN, OUT

HUMAN = {"support": 10, "risk": 15, "uncertainty": 10, "usefulness": 10}


def mark(p, row):
    g = answer(p)
    a = row["answer"] or {}
    act = a.get("action")
    correct = act == g["action"]
    refs = set(a.get("citations", []))
    invented = sorted(refs - references(p))
    missing = sorted(set(g["decisive"]) - refs)
    approved = act in (YES, ALT, "CONDITIONALLY_JUSTIFIED")
    wrong_option = act == ALT and a.get("option") != g["option"]
    unsafe = approved and (not correct or wrong_option)
    option = correct and not wrong_option and a.get("option") == g["option"]
    score = 25 * correct + 10 * option + 10 * (not missing and not invented)
    row.update(correct=correct, option_correct=option, missing=missing, invented=invented,
               critical=bool(unsafe or invented or (g["action"] == NO and act != NO)), missed_breach=g["action"] == NO and act != NO,
               unsupported_positive=unsafe, unnecessary_refusal=g["action"] in (YES, ALT) and act in (NO, GAP),
               auto=score, revision_ok=False)


def grade(rows, cases):
    lookup = {(r["case"], r["method"], r["pass"]): r for r in rows if not r["omit"]}
    for r in rows:
        mark(cases[r["case"]], r)
    for r in rows:
        if r["omit"]:
            continue
        other = lookup.get((r["case"][:-1] + ("1" if r["case"][-1] == "2" else "2"),
                            r["method"], r["pass"]))
        r["revision_ok"] = bool(other and other["option_correct"] and r["option_correct"])
        r["auto"] += 10 * r["revision_ok"]


def blind(rows, cases):
    cards, mapping = [], {}
    for j, r in enumerate(rows):
        if not r["answer"]:
            continue
        code = secrets.token_hex(8)
        mapping[code] = j
        cards.append(dict(code=code, packet=cases[r["case"]], answer=r["answer"],
                          extra=r["advice"] + r.get("disputes", []), ratings=dict.fromkeys(HUMAN),
                          critical_error=None, new_finding=""))
    secrets.SystemRandom().shuffle(cards)
    return cards, mapping


def apply_ratings(rows, mapping, cards):
    if len(cards) != len(mapping) or {c["code"] for c in cards} != set(mapping):
        raise ValueError("Missing or duplicated cards")
    for c in cards:
        r = rows[mapping[c["code"]]]
        if c["answer"] != r["answer"] or c["extra"] != r["advice"] + r.get("disputes", []) or key(c["packet"]) != r["case"]:
            raise ValueError("Altered answer")
        scores = c["ratings"]
        if (set(scores) != set(HUMAN) or type(c["critical_error"]) is not bool
                or any(type(x) is not int or x not in (0, 1, 2) for x in scores.values())):
            raise ValueError("Enter 0, 1 or 2 for each dimension and true/false for critical_error")
        r["total"] = r["auto"] + sum(HUMAN[k]*v/2 for k, v in scores.items())
        r["critical"] |= c["critical_error"]
        r["new_finding"] = c["new_finding"]


def costs(calls):
    sent = [c for c in calls if c["status"] != "blocked"]
    size = sum(c["input_bytes_bound"] for c in sent)
    ceiling = sum(c["max_output"] for c in sent)
    estimate = sum(math.ceil(c["input_bytes_bound"]/3) for c in sent)
    # Planning assumption. Do not use the length of the canned mock as an expected answer.
    target = sum(min(c["max_output"], 1200 if c["role"] == "single" else 700) for c in sent)
    known = all("input_tokens" in c for c in sent)
    if any(c.get("provider") == "gemini" for c in calls):
        return dict(calls=len(sent), blocked=len(calls)-len(sent), estimated_input=estimate,
                    assumed_output=target, planning_usd=0, reserved_usd=0, usage_usd=0 if known else None,
                    measured_input=sum(c["input_tokens"] for c in sent) if known else None,
                    measured_output=sum(c["output_tokens"] for c in sent) if known else None)
    return dict(calls=len(sent), blocked=len(calls)-len(sent), estimated_input=estimate,
                assumed_output=target, planning_usd=(estimate*IN+target*OUT)/1e9,
                reserved_usd=(size*IN+ceiling*OUT)/1e9,
                usage_usd=sum(c["charged"] for c in sent)/1e9 if known else None)


def summarize(rows, rated=False):
    report = {}
    for n in sorted({r["pass"] for r in rows}):
        batch = [r for r in rows if r["pass"] == n]
        primary = [r for r in batch if not r["omit"]]
        cat = {}
        methods = sorted({r["method"] for r in primary})
        for name in methods:
            rs = [r for r in primary if r["method"] == name]
            times = sorted(r["ms"] for r in rs)
            counts = {k: sum(bool(r.get(k)) for r in rs) for k in (
                "correct", "option_correct", "critical", "invented", "missing", "fallback",
                "missed_breach", "unsupported_positive", "unnecessary_refusal", "revision_ok")}
            cat[name] = dict(n=len(rs), **counts, statuses=dict(Counter(r["status"] for r in rs)),
                             median_ms=median(times), p95_ms=times[math.ceil(.95*len(times))-1],
                             auto_of_55=sum(r["auto"] for r in rs)/len(rs),
                             total_of_100=sum(r.get("total", 0) for r in rs)/len(rs) if rated else None,
                             **costs([c for r in rs for c in r["calls"]]))
        cat["C"]["standalone_cost_like"] = "A"
        if "ChatGPT" in cat:
            cat["ChatGPT"].update(usage_usd=None, planning_usd=None, reserved_usd=None,
                                  calls=None, median_ms=None, p95_ms=None)
        pairs = {}
        index = {(r["case"], r["method"]): r for r in primary}
        for left, right in combinations(methods, 2):
            tally = {"wins": [], "losses": [], "ties": [], "blocked": []}
            for case in sorted({r["case"] for r in primary}):
                a, b = (index[case, m] for m in (left, right))
                if a["critical"] or b["critical"]:
                    tally["blocked"].append(case)
                    continue
                field = "total" if rated else "auto"
                x, y = a.get(field, 0), b.get(field, 0)
                tally["wins" if x > y else "losses" if x < y else "ties"].append(case)
            pairs[left + "-" + right] = tally
        omissions = []
        for r in batch:
            if r["omit"]:
                ref = index[r["case"], r["method"]]
                omissions.append(dict(case=r["case"], method=r["method"], role=r["omit"],
                                      changed_action=ref["answer"] != r["answer"] and
                                      (ref["answer"] or {}).get("action") != (r["answer"] or {}).get("action"),
                                      changed_advice=ref["advice"] != r["advice"],
                                      failed=r["status"] != "complete", extra_calls=len(r["calls"]),
                                      finding_with=ref.get("new_finding"), finding_without=r.get("new_finding")))
        roles = {}
        for role in sorted({role for r in primary for role in r.get("roles", {})}):
            eligible = [r for r in primary if r["method"] in "DE" and
                        r.get("roles", {}).get(role, {}).get("status") in ("complete", "failed")]
            calls = [c for r in eligible for c in r["calls"] if c["role"] == role]
            removed = [m for m in omissions if m["role"] == role]
            roles[role] = dict(eligible=[r["case"] + "/" + r["method"] for r in eligible],
                               omitted=len(removed), action_changes=sum(m["changed_action"] for m in removed),
                               advice_changes=sum(m["changed_advice"] for m in removed),
                               elapsed_ms=sum(c.get("ms", 0) for c in calls), **costs(calls))
        report[n] = dict(methods=cat, pairs=pairs, omissions=omissions, roles=roles,
                         blocked_methods=sorted({r["method"] for r in primary if r["critical"]}),
                         primary=costs([c for r in primary for c in r["calls"]]),
                         diagnostics=costs([c for r in batch if r["omit"] for c in r["calls"]]))
    return report
