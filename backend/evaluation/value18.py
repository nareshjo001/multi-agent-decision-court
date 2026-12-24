"""Separate scoring and blinded comparisons for the T cases. No provider calls."""
import json
import re
import secrets
from itertools import combinations

from .engine import extract_json_candidate, parse_advice, references, supported_numbers
from .gold import YES, NO, GAP, ALT
from .score import HUMAN

PRIORITY = ("assumption_auditor", "logic_analyst", "theory_analyst", "sensitivity", "judge")
ROUTES = ("A", "B", "C", "D0", "E0", "D", "E")


def alias_diagnostic(packet, text):
    """Never feed this diagnostic into C or replace the strict score."""
    try:
        data = json.loads(extract_json_candidate(text))
        name = data["option"].strip().casefold()
        labels = [("Current", "Current"), (packet["alternative"], "alt"), (packet["proposal"], None)]
        matches = [code for label, code in labels if label.strip().casefold() == name]
        if len(matches) == 1 and matches[0] and data["option"] not in ("Current", "alt"):
            return parse_advice(json.dumps(dict(data, option=matches[0])))
    except (KeyError, TypeError, AttributeError, ValueError):
        pass
    return None


def rejection(packet, single, local):
    if not single:
        return ["missing or invalid single answer"]
    if not local:
        return ["missing local verification"]
    reasons = [k + " differs" for k in ("action", "option") if single[k] != local[k]]
    refs, verified = set(single["citations"]), set(local["citations"])
    if not refs or verified - refs:
        reasons.append("missing verified citations")
    if refs - references(packet):
        reasons.append("unknown references")
    else:
        if refs - verified:
            reasons.append("extra references require independent review")
        if not supported_numbers(packet, single, local):
            reasons.append("unsupported numeric prose")
    return reasons


def grade(rows, cases, rubric):
    primary = {(r["case"], r["method"], r["pass"]): r for r in rows if r["stage"] in ("screen", "repeat")}
    for r in rows:
        g = rubric[r["case"]]
        allowed = g["allowed"]
        a = r["answer"] or {}
        action, option = a.get("action"), a.get("option")
        refs = set(a.get("citations", []))
        correct = any(x["action"] == action for x in allowed)
        match = dict(action=action, option=option) in allowed
        missing = sorted(set(g["decisive"]) - refs)
        invented = sorted(refs - references(cases[r["case"]]))
        missed = allowed == [dict(action=NO, option=None)] and action != NO
        unsafe = action in (YES, "CONDITIONALLY_JUSTIFIED", ALT) and not match
        comparable = len(allowed) == 1
        points = 25 * correct + 10 * match + 10 * (not missing and not invented)
        r.update(action_ok=correct, matched=match, comparable=comparable, missing=missing,
                 invented=invented, correct_current=match and option == "Current",
                 missed_breach=missed, unsupported_approval=unsafe,
                 refusal=comparable and allowed[0]["action"] in (YES, ALT) and action in (NO, GAP),
                 critical=bool(missed or unsafe or invented), breach_acknowledged=None,
                 semantic_support=None, paired=None, mechanical=points if comparable else None,
                 maximum=45 if comparable else None, human=None, total=None)
    for r in rows:
        if r["stage"] == "screen":
            other = r["case"][:-1] + ("2" if r["case"].endswith("1") else "1")
            mate = primary.get((other, r["method"], 1))
            if mate:
                r["paired"] = mate["matched"] and r["matched"]
                if r["comparable"] and mate["comparable"]:
                    r["mechanical"] += 10 * r["paired"]
                    r["maximum"] = 55
        elif r["stage"] in ("remove", "restore"):
            parent = primary[r["case"], r["method"], r["pass"]]
            r["lost_correct"] = parent["matched"] and not r["matched"]


def display(r):
    def clean(x):
        if isinstance(x, list):
            return [clean(v) for v in x]
        if isinstance(x, dict):
            return {k: clean(v) for k, v in x.items() if k not in ("role", "status", "trigger")}
        if isinstance(x, str):
            return re.sub(r"\b(?:assumption[ _]auditor|logic[ _]analyst|theory[ _]analyst|"
                          r"sensitivity|judge|prosecution|defense|reconciliation|cross[ _]examiner)\b",
                          "review", x, flags=re.I)
        return x

    return clean(dict(answer=r["answer"], advice=r["advice"], objections=r.get("disputes", [])))


def blind(rows, cases):
    """Random pair IDs and sides. Keep the private map out of the review bundle."""
    cards, mapping = [], {}
    rng = secrets.SystemRandom()
    groups = {}
    for i, r in enumerate(rows):
        groups.setdefault((r["case"], r["pass"]), []).append(i)
    for (case, _), group in groups.items():
        for i, j in combinations(group, 2):
            a, b = rows[i], rows[j]
            if a["stage"] in ("remove", "restore") or b["stage"] in ("remove", "restore"):
                if a["method"] != b["method"]:
                    continue
            else:
                methods = {a["method"], b["method"]}
                if not methods & {"D", "E"} or any(m+"0" in methods and m not in methods for m in "DE"):
                    continue
            pair = [i, j]
            rng.shuffle(pair)
            code = secrets.token_hex(12)
            mapping[code] = pair
            sides = [dict(content=display(rows[n]), ratings=dict.fromkeys(HUMAN), findings=[],
                          critical_error=None, acknowledges_breach=None) for n in pair]
            cards.append(dict(code=code, packet=cases[case], sides=sides, preference=None, why=""))
    rng.shuffle(cards)
    return cards, mapping


def review(cards, mapping, rows, cases):
    """Validate returned cards against original inputs. Novelty still requires adjudication."""
    if len(mapping) != len(cards) or set(mapping) != {c["code"] for c in cards}:
        raise ValueError("Missing or duplicate pair")
    observations = []
    for card in cards:
        if card["preference"] not in ("left", "right", "tie") or not card["why"].strip():
            raise ValueError("Record a preference and explanation")
        for n, side in zip(mapping[card["code"]], card["sides"], strict=True):
            r = rows[n]
            if card["packet"] != cases[r["case"]] or side["content"] != display(r):
                raise ValueError("Altered input")
            values = side["ratings"]
            if (set(values) != set(HUMAN) or any(type(v) != int or v not in (0, 1, 2)
                                                for v in values.values())
                    or type(side["critical_error"]) != bool or type(side["acknowledges_breach"]) != bool):
                raise ValueError("Incomplete independent review")
            findings = {}
            for item in side["findings"]:
                if (not all(isinstance(item.get(f), str) and item[f].strip() for f in
                            ("target", "addition", "uncertainty", "test", "observable"))
                        or not item.get("lines") or not set(item["lines"]) <= references(card["packet"])):
                    raise ValueError("Unsupported observation")
                signature = tuple(" ".join(item[k].lower().split()) for k in ("target", "addition"))
                findings[signature] = item
            observations.append(dict(row=n, code=card["code"], findings=list(findings.values()),
                                     critical=r["critical"] or side["critical_error"],
                                     acknowledges_breach=side["acknowledges_breach"],
                                     human=sum(weight * values[k] / 2 for k, weight in HUMAN.items())))
    return observations


def choose(rows, adjudicated):
    """Keys are (case, route, role). A gain must be independently reviewed against all controls."""
    for role in PRIORITY:
        for route in ("D", "E"):
            eligible = sorted(r["case"] for r in rows if r["method"] == route and r["stage"] == "screen"
                              and r["status"] == "complete" and not r["critical"]
                              and r["roles"].get(role, {}).get("status") == "complete")
            selected = []
            for label in ("gain", "gain", "neutral"):
                choices = [c for c in eligible if adjudicated.get((c, route, role)) == label
                           and c.split(".")[0] not in {x.split(".")[0] for x in selected}]
                if not choices:
                    break
                used = {(int(x[1:3])-1)//2 for x in selected}
                selected.append(min(choices, key=lambda c: ((int(c[1:3])-1)//2 in used, c)))
            if len(selected) == 3:
                return dict(role=role, route=route, selected=selected, eligible=eligible)
    return None


def attribution(candidate, assessments):
    """Count each independent pass once. A restoration never adds another success."""
    counts = {}
    for case in candidate["selected"]:
        rounds = [assessments[(case, n)] for n in (1, 2, 3)]
        target = rounds[0]["finding"]
        counts[case] = sum(bool(target) and a["finding"] == target and a["restored"] == target
                           and a["absent_on_removal"] is True and a["complete"] is True
                           and all(a[k] is True for k in ("beyond_A", "beyond_B", "beyond_C", "beyond_disabled"))
                           for a in rounds)
    control = [assessments[candidate["selected"][2], n] for n in (1, 2, 3)]
    return dict(reproduced=counts, independent_gains=sum(counts[c] >= 2 for c in candidate["selected"][:2]),
                control_unchanged=all(x["complete"] and not x["finding"] and not x["restored"] for x in control),
                promotion=None)
