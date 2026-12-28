"""Decision support for the next experiment, independent of technical approval."""
from decimal import Decimal
import re

from app.decision_graph.checks import DURATIONS, LIMIT, normalize_limit, quantity
from app.decision_graph.review import comparable, readings, shortlist
from app.intake import informational


def judgment(row, name):
    return next((n for n in row["context"] if n.get("purpose") == "judgment" and n["option"] == name), None)


def status(row, name):
    refs = readings(row, name)
    if note := judgment(row, name):
        return {"supports": "supported by reviewer", "opposes": "opposed", "disputed": "disputed"}[note["stance"]]
    if not refs:
        return "incompatible" if name in row["rejected_options"] else "unknown"
    if len({r["meets"] for r in refs}) > 1:
        return "disputed"
    if not refs[0]["meets"]:
        return "failed"
    if name in row["rejected_options"] or not comparable(refs):
        return "incompatible"
    return "passed"


def show(amount):
    return format(amount.normalize(), "f")


def measurement(row, ref, margin=False):
    spec = quantity(LIMIT.fullmatch(normalize_limit(row["label"])))
    metric, unit, limit = spec
    value = Decimal(ref["value"])
    change = abs(value - limit) if margin else value
    if unit == "usd":
        amount = "$" + format(Decimal(show(change)), ",f") + ("/month" if "monthly" in metric else "")
    elif metric in DURATIONS and change % 60 == 0:
        amount = show(change / 60) + " min"
    else:
        amount = (show(change) + " " + ("steps" if metric == "operational steps" else unit)).strip()
    if margin:
        if not change:
            return "on an excluded boundary"
        return amount + (" over" if value > limit else " short")
    return metric + " " + amount


def advise(review, outcome):
    case, rows = review.case, review.rows
    rows = sorted(rows, key=lambda row: (not row["hard"], row["label"].casefold(), row["target_id"]))
    hard = [r for r in rows if r["hard"]]
    names = sorted({a.title for a in case.alternatives}, key=str.casefold)
    if not hard:
        return
    matrix = []
    blocked = [s for s in case.known_gaps if not informational(s)]
    blocked.extend(a["statement"] for a in review.obligations if a["blocking"] and a["status"] != "proposal-only")
    checks = [r for r in rows if r["kind"] == "requirement"]
    for name in ["Current", "Proposal", *names]:
        cells = []
        for row in checks:
            refs = readings(row, name)
            note = judgment(row, name)
            cells.append(dict(target_id=row["target_id"], label=row["label"], hard=row["hard"],
                              status=status(row, name), values=list(dict.fromkeys(measurement(row, r) for r in refs)),
                              judgment=note["reason"] if note else None))
        matrix.append(dict(option=name, cells=cells))
    outcome["comparison_table"] = matrix
    split = bool(re.search(r"\b(microservices?|distributed|service split|split into services)\b",
                           case.proposed_decision, re.I))
    if split:
        outcome["questions"] = [
            "Who owns on-call recovery and tracing across the service boundary?",
            "How will deployments and data changes roll back together during migration?",
            "Which release delays disappear when the component ships independently?",
        ]
    if outcome["outcome"] != "NOT_JUSTIFIED":
        return

    breaches = []
    for row in hard:
        failed = [r for r in readings(row, "Proposal") if not r["meets"]]
        if failed:
            breaches.append(row["label"] + " — " + ", ".join(dict.fromkeys(
                measurement(row, r) + " (" + measurement(row, r, True) + ")" for r in failed))
                + (" · conflicting evidence" if row["conflict"] else ""))
    if not names:
        if len(breaches) > 1:
            outcome["reason"] = "Proposal fails " + " and ".join(breaches) + "."
        return
    if len(breaches) > 1:
        outcome["reason"] = "Proposal fails " + " and ".join(breaches) + "."
    numeric = [r for r in hard if r["citations"]]
    if any(g.startswith("No matching check for the stated target") for g in outcome["unknowns"]):
        blocked.append("the stated target has no matching check")
    if not numeric:
        blocked.append("a measured benefit over the current system")
    passing = [entry["option"] for entry in matrix if all(
        c["status"] in ("passed", "supported by reviewer") for c in entry["cells"] if c["hard"])]
    candidates = []
    for name in names:
        if name not in passing or blocked:
            continue
        matched = [r for r in numeric if readings(r, "Current")]
        if not all(comparable(readings(r, name) + readings(r, "Current")) for r in matched):
            continue
        if any(status(r, "Current") == "failed" and "Current" not in r["rejected_options"] for r in matched):
            candidates.append(name)
    best = shortlist(numeric, candidates, case.comparison_priority, qualified=True)
    pilot = None
    if "Current" in passing and not blocked:
        message = "Retain the current system. It meets the shared limits. Demonstrate a benefit before switching."
    elif blocked:
        message = "Before considering a pilot, resolve " + blocked[0] + "."
    elif len(best) > 1:
        message = "No clear pilot among " + ", ".join(best) + ". Confirm a priority or run a distinguishing test."
    elif best:
        pilot = best[0]
        evidence = [", ".join(dict.fromkeys(measurement(r, c) for c in readings(r, pilot))) for r in numeric]
        message = "Limited pilot only · " + pilot + " meets the shared limits. " + " · ".join(evidence) + "."
        if case.comparison_priority and len(candidates) > 1:
            message += " Confirmed priority — " + case.comparison_priority + "."
        for row in checks:
            if not row["hard"] and status(row, pilot) not in ("passed", "supported by reviewer"):
                note = judgment(row, pilot)
                message += " Trade-off — " + (note["reason"] if note else row["label"] + " unresolved").rstrip(".") + "."
        for row in numeric:
            refs = readings(row, pilot)
            if refs[0]["metric"] in DURATIONS:
                _, _, limit = quantity(LIMIT.fullmatch(normalize_limit(row["label"])))
                margin = limit - max(Decimal(ref["value"]) for ref in refs)
                if margin >= 0:
                    message += f" Recovery headroom is {show(margin)} seconds."
                message += " Repeat the drill with a failed dependency."
        if split:
            message += (" Measure release delays and verify on-call ownership. Isolate other changes before "
                        "attributing speed gains to architecture.")
        message += " Retest at peak load before any rollout. No approval granted."
    else:
        gaps = [entry["option"] + " · " + cell["label"] + " (" + cell["status"] + ")"
                for entry in matrix[2:] for cell in entry["cells"]
                if cell["hard"] and cell["status"] not in ("passed", "supported by reviewer")]
        message = "No eligible pilot. " + ("Resolve or retest " + " · ".join(gaps) if gaps else
                                           "Show a benefit against a comparable failing baseline and check scope.")
    outcome["investigation"] = dict(option=pilot, summary=message)
