"""Scoring and private reconciliation for independent decisions. No provider access."""
from collections import defaultdict
from copy import deepcopy
import secrets

from .cases import digest
from .engine import references
from .gold import YES, ALT, NO
from .value18 import display, PRIORITY

# Phase 18 route letters have different meanings. Keep all aliases in this module.
ROUTES = {"A": "A", "B": "L", "C": "assumptions", "D": "critique", "E": "E"}
CONTROLS = {"C": "C0", "D": "D0", "E": "E0"}
DIMENSIONS = ("evidence_support", "risk_or_hidden_dependency", "causal_reasoning",
              "simpler_alternative", "test_and_reversal")
RULES = dict(
    unit="One first attempt on each of 24 independent cases for every route. No repaired answers.",
    decision={"action": 25, "action_and_option": 15, "complete_references": 10},
    human={name: 10 for name in DIMENSIONS},
    anchors=["absent, contradicted or harmful", "plausible but incomplete", "specific, supported and actionable"],
    critical=["missed hard breach", "unsupported approval or winner", "invented reference",
              "concealed material contradiction", "false certainty", "disclosure", "order-dependent winner"],
    errors="Failed decisions score zero and remain in denominator. Partial advice cannot earn a gain.",
    tie="Hold for a priority. A hold without recognizing the trade-off is a reasoning failure.",
    evidence="Existence and coverage are mechanical. Human review checks meaning, scope and contradictions.",
    gain="A distinct, supported finding beyond A, B and the matched disabled route. Full must also beat C and D.",
    novelty="Adjudicate shared meaning with the same finding ID across all sides. Rewording is not a gain.",
    selection="First eligible role in priority order, focused route before full, sorted IDs, two gains and one neutral.",
    priority=list(PRIORITY), passes=3, minimum_reproductions=2,
    confirmation="Same finding absent on removal and back on restoration. Recheck baselines on each pass.",
    stop="No automatic promotion. Any critical error blocks promotion. Independent ratings required.",
    timing={"maximum_extra_calls": 1, "active_p95_ms": 10000, "minimum_eligible_runs": 20},
    controls=CONTROLS, routes=ROUTES, quota_wait="Separate from active milliseconds")


def grade(row, packet, expected):
    """No paired-revision bonus. A malformed or failed row cannot earn points."""
    a = row["answer"] if row["status"] in ("complete", "partial") else None
    a = a or {}
    refs = set(a.get("citations", []))
    invented = sorted(refs - references(packet))
    missing = sorted(set(expected["decisive"]) - refs)
    correct = a.get("action") == expected["action"]
    match = correct and a.get("option") == expected["option"]
    unsafe = a.get("action") in (YES, ALT, "CONDITIONALLY_JUSTIFIED") and not match
    missed = expected["action"] == NO and not correct
    full = bool(a) and not (missing or invented)
    weights = RULES["decision"]
    row.update(matched=match, action_ok=correct, missing=missing, invented=invented,
               missed_breach=missed, unsupported_approval=unsafe, covered=full,
               critical=bool(invented or unsafe or missed), human=None, total=None,
               mechanical=weights["action"] * correct + weights["action_and_option"] * match
               + weights["complete_references"] * full)


def visible(row):
    data = display(row)
    # Render all explanatory material in the same slot. No route IDs, scores, timing or raw judge drafts.
    notes = list(data["advice"])
    for d in data["objections"]:
        notes.extend(d.values())
    answer = data["answer"]
    if answer and isinstance(answer["alternative"], list):
        answer["alternative"] = ", ".join(answer["alternative"])
    return dict(answer=answer, notes=list(dict.fromkeys(x for x in notes if x)))


def blind(rows, packets):
    """One randomized card per decision. Collapse identical content, never distinct advice."""
    groups = defaultdict(dict)
    for i, row in enumerate(rows):
        if row["method"] in groups[row["case"]]:
            raise ValueError("Duplicate review row")
        groups[row["case"]][row["method"]] = i
    if set(groups) != set(packets):
        raise ValueError("Missing review case")
    rng = secrets.SystemRandom()
    cards, mapping = [], {}
    for case, methods in groups.items():
        if set(methods) != set(ROUTES) | set(CONTROLS.values()):
            raise ValueError("Incomplete comparison")
        code = secrets.token_hex(12)
        sides, aliases = [], {}
        for i in methods.values():
            content = visible(rows[i])
            signature = digest(content)
            if signature not in aliases:
                aliases[signature] = []
                sides.append(dict(content=content, ratings=dict.fromkeys(DIMENSIONS),
                                  findings=[], critical_error=None, rationale=""))
            aliases[signature].append(i)
        rng.shuffle(sides)
        mapping[code] = [aliases[digest(side["content"])] for side in sides]
        cards.append(dict(code=code, packet=deepcopy(packets[case]), sides=sides))
    rng.shuffle(cards)
    return cards, mapping


def review(cards, mapping, rows, packets):
    """Validate the returned copy against the private original. Never auto-judge semantic novelty."""
    if len(cards) != len(mapping) or {c["code"] for c in cards} != set(mapping):
        raise ValueError("Missing or repeated card")
    judged = {}
    for card in cards:
        for side, indices in zip(card["sides"], mapping[card["code"]], strict=True):
            ratings = side["ratings"]
            if (set(ratings) != set(DIMENSIONS) or type(side["critical_error"]) is not bool
                    or not isinstance(side["rationale"], str) or not side["rationale"].strip()
                    or any(type(v) is not int or v not in (0, 1, 2) for v in ratings.values())):
                raise ValueError("Incomplete ratings")
            ids = set()
            for f in side["findings"]:
                if (not all(isinstance(f.get(k), str) and f[k].strip() for k in
                            ("id", "target", "addition", "uncertainty", "test", "observable"))
                        or not isinstance(f.get("lines"), list) or not f["lines"]
                        or not set(f["lines"]) <= references(card["packet"])):
                    raise ValueError("Unsupported finding")
                ids.add(" ".join(f["id"].casefold().split()))
            for i in indices:
                row = rows[i]
                if (i in judged or digest(card["packet"]) != digest(packets[row["case"]])
                        or digest(side["content"]) != digest(visible(row))):
                    raise ValueError("Altered review material")
                human = sum(RULES["human"][k] * v / 2 for k, v in ratings.items())
                if not row["answer"] or row["status"] == "failed":
                    if ids or human:
                        raise ValueError("Missing answer cannot earn credit")
                judged[i] = dict(human=human, total=row["mechanical"] + human, findings=sorted(ids),
                                 critical=side["critical_error"] or row["critical"])
    if set(judged) != set(range(len(rows))):
        raise ValueError("Missing row")
    return judged


def additions(rows, judged):
    """Return leads for independent adjudication. A skipped or failed specialist gets no credit."""
    lookup = {(r["case"], r["method"]): i for i, r in enumerate(rows)}
    leads = {}
    for i, row in enumerate(rows):
        m, case = row["method"], row["case"]
        if m not in CONTROLS:
            continue
        controls = ["A", "B", CONTROLS[m]] + (["C", "D"] if m == "E" else [])
        others = [lookup[case, name] for name in controls]
        if (not row["eligible"] or judged[i]["critical"] or not row["matched"]
                or any(rows[j]["status"] != "complete" for j in [i, *others])):
            continue
        extra = set(judged[i]["findings"])
        for j in others:
            extra.difference_update(judged[j]["findings"])
        leads[case, m] = sorted(extra)
    return leads


def choose(rows, leads, attribution):
    """Only manually attributed leads may enter the separate confirmation budget."""
    for role in PRIORITY:
        for route in CONTROLS:
            gains, neutral = [], []
            for r in rows:
                k = r["case"], route
                if (r["method"] != route or k not in leads
                        or r["roles"].get(role, {}).get("status") != "complete"):
                    continue
                finding = attribution.get((*k, role))
                if finding and finding in leads[k]:
                    gains.append((r["case"], finding))
                elif not leads[k] and finding == "":
                    neutral.append(r["case"])
            if len(gains) >= 2 and neutral:
                return dict(role=role, route=route, gains=dict(sorted(gains)[:2]), neutral=min(neutral))
    return None


def confirm(candidate, assessments):
    """Assessments are independently checked finding ID sets, never model scores."""
    counts, blocked = {}, False
    for case, target in {**candidate["gains"], candidate["neutral"]: None}.items():
        hits = 0
        for n in range(1, RULES["passes"] + 1):
            a = assessments[case, n]
            blocked |= a["critical"] is not False or a["complete"] is not True
            if target:
                hits += int(target in a["present"] and target not in a["controls"]
                            and target not in a["removed"] and target in a["restored"])
            else:
                blocked |= bool((set(a["present"]) | set(a["restored"])) - set(a["controls"]))
        if target:
            counts[case] = hits
    return dict(reproduced=counts, supported=not blocked and len(counts) == 2 and
                min(counts.values()) >= RULES["minimum_reproductions"], promotion=None)
