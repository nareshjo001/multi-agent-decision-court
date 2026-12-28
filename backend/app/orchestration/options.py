"""Compare verified option readings. Suggestions and maintenance risks are never extra votes."""
from decimal import Decimal

from app.decision_graph.checks import LIMIT, normalize_limit, quantity
from app.decision_graph.review import comparable, comparison, readings, independent_alternative, equivalent_limit


def margin_is_zero(row, reading):
    limit = LIMIT.fullmatch(normalize_limit(row["label"]))
    target = quantity(limit) if limit else None
    return bool(target and target[2] == Decimal(reading["value"]))


def explain_local(review, outcome):
    """Explain the policy result from local readings alone. No advice or role votes."""
    rows = sorted(review.rows, key=lambda row: (row["label"].casefold(), row["target_id"]))

    def observed(row, option):
        return readings(row, option) if not row["conflict"] else []

    winner = outcome["selected_option"] or "Proposal"
    claims = [r for r in rows if r["kind"] == "claim"]
    measured = next((r for r in claims if observed(r, winner)), None)
    load = f" at {review.case.workload}" if review.case.workload else ""
    status = outcome["outcome"]
    # Preserve the saved explanation field used by earlier records and clients.
    outcome["explanation_label"] = "Open question"
    outcome["explanation_target"] = None
    if status == "NOT_JUSTIFIED":
        breach = next(r for r in rows if r["hard"] and r["status"] == "UNSATISFIED")
        limit = breach["label"]
        objection = "A passing result elsewhere cannot waive this hard limit."
        if measured and all(c["meets"] for c in observed(measured, winner)):
            reading = observed(measured, winner)[0]
            offered = (f" Offered load was {review.case.workload}."
                       if reading["metric"] == "throughput" and load else "")
            objection = f"{reading['reason']}{offered} That result cannot waive the hard limit."
        if "including transfer" in limit.lower():
            objection += " Billing establishes cost. It cannot establish contention."
        outcome.update(objection=objection, explanation_label="Evidence in context",
                       explanation_target=breach["target_id"])
        tests = {"duplicate charges": "Repeat the same request after a lost response",
                 "prior reader failures": "Open the revised output with the previous reader",
                 "operational steps": "Rehearse the complete revised runbook and count each step",
                 "monthly cost": "Reconcile charges for the same volume and fee scope"}
        metric = next((c["metric"] for c in readings(breach, winner) if not c["meets"]), None)
        test = tests.get(metric, "Retest the revised proposal")
        outcome["next_check"] = f"{test}{load}. Require {limit} and recheck all other limits."
        return

    if status == "INSUFFICIENT_EVIDENCE":
        if len(outcome["shortlist"]) > 1 and outcome["label"] == "Comparison unresolved":
            choices = outcome["shortlist"]
            facts = []
            for row in rows:
                if all(len(observed(row, name)) == 1 for name in choices):
                    facts.extend(observed(row, name)[0]["reason"] for name in choices)
            outcome["objection"] = " ".join([*facts, "No agreed priority resolves this trade-off."])
            outcome["next_check"] = "Confirm a priority or distinguishing limit and compare the tied options again."
            return
        conflicts = [r for r in rows if r["conflict"]]
        if conflicts:
            goal = conflicts[0]["label"]
            outcome.update(explanation_label="Conflicting evidence", explanation_target=conflicts[0]["target_id"])
            outcome["objection"] = "The readings disagree. Picking the favorable result would hide the conflict."
            outcome["next_check"] = (f"Repeat a matched test{load} with fixed inputs and environment. "
                                     f"Reconcile the conflicting runs against {goal}.")
            return
        for row in claims:
            notes = [n for n in row["context"] if n.get("purpose") and n.get("option") in (None, "Proposal")]
            if not notes:
                continue
            note = notes[0]
            goal = measured["label"] if measured else None
            reason = note["reason"]
            if note["purpose"] == "excluded":
                if observed(row, winner):
                    continue
                test = outcome["next_check"]
                if not any(r["hard"] and "latency" in r["label"].lower() and r["status"] == "UNKNOWN"
                           for r in rows):
                    test = f"Run a matched test of the proposal{load} against {row['label']} with identical sampling."
            elif note["purpose"] == "cohort":
                dep = next(a for a in review.obligations if a["assumption_id"] == note["assumption_id"])
                test = f"Repeat the same test on every deployed group{load}. Verify “{dep['statement']}” in each."
            elif note["purpose"] == "input mix":
                test = (f"Randomize both options over identical inputs{load}. Vary only the proposed change. "
                        "A passing value alone cannot establish causation.")
            elif note["purpose"] == "shared":
                test = (f"Repeat the combined workload{load} with shared resources in place. "
                        "Vary group size, compare with isolated runs and check for conflicts.")
                for dep in review.obligations:
                    if dep["blocking"] and (not dep["claims"] or row["target_id"] in dep["claims"]):
                        test += f" Verify “{dep['statement']}”."
            else:
                continue
            if goal and note["purpose"] != "excluded":
                test += f" Check {goal}."
            outcome.update(objection=reason, next_check=test, explanation_label="Evidence limitation",
                           explanation_target=row["target_id"])
            return
        return

    if not measured or status not in ("JUSTIFIED", "SIMPLER_ALTERNATIVE"):
        return
    best = observed(measured, winner)[0]
    reasons = [best["reason"]]
    if outcome["selected_option"]:
        effort = next((r for r in rows if observed(r, winner) and
                       observed(r, winner)[0]["metric"] == "operational steps"), None)
        if effort and observed(effort, "Proposal"):
            steps = max(Decimal(c["value"]) for c in observed(effort, winner))
            other = min(Decimal(c["value"]) for c in observed(effort, "Proposal"))
            reasons.append(f"{winner} needs {steps} steps versus {other} for the proposal.")
        reasons.append("Recheck whether the simpler option still qualifies at the required load.")
    else:
        missed = [c for c in measured["citations"] if c["option"] not in ("Proposal", "Current")
                  and not c["meets"]]
        if missed:
            reasons.append(sorted(missed, key=lambda c: c["option"].casefold())[0]["reason"])
        for row in rows:
            for reading in observed(row, winner):
                if not row["hard"] or not reading["meets"]:
                    continue
                if reading["metric"] == "monthly cost" or (
                        reading["metric"] in ("cost", "operational steps") and margin_is_zero(row, reading)):
                    reasons.append(reading["reason"])
        reasons.append("The result covers only the stated test.")
    for item in review.obligations:
        if item["citation"] and not item["blocking"]:
            reasons.append(f"Dependency evidence covers only “{item['statement']}”. Check other limits separately.")
    outcome.update(objection=" ".join(dict.fromkeys(reasons)), explanation_label="Supporting evidence")
    if not outcome["next_check"].startswith("Measure "):
        test = {"restart survival": "Restart with pending work and count recovered items",
                "throughput": "Count completions inside a fixed measurement window",
                "age": "Measure the age of displayed data after a pause and resume",
                "replica lag": "Replay late edits and measure replica lag"}.get(best["metric"], "Repeat the comparison")
        outcome["next_check"] = (f"{test} for {winner}{load} against {measured['label']}. "
                                 "Recheck all hard limits under the same conditions.")


def apply_tradeoffs(review, outcome):
    """An unresolved decisive comparison cannot earn approval through specialist agreement."""
    court = review.court
    proposal = court["options"][-1]
    subject = next((o for o in court["options"] if o["option"] == outcome["selected_option"]), proposal)
    outcome["consequences"] = " ".join([subject["maintenance"], subject["failure"], *subject["cost"]])
    outcome["reversal"] += " " + subject["reversal"]
    unresolved = list(court["open_assumptions"])
    unresolved.extend(d["uncertainty"] for d in court["disputes"] if d["uncertainty"])
    outcome["unknowns"].extend(u for u in unresolved if u not in outcome["unknowns"])
    if outcome["outcome"] not in {"JUSTIFIED", "CONDITIONALLY_JUSTIFIED", "SIMPLER_ALTERNATIVE"}:
        return
    gaps = list(court["critical_gaps"])
    independent = (outcome["outcome"] == "SIMPLER_ALTERNATIVE"
                   and any(independent_alternative(review.rows, alt.title) for alt in review.case.alternatives))
    if not independent:
        gaps.extend("Resolve the conflicting scope for " + r["label"] + " before approval."
                    for r in review.rows if (r["hard"] or r["kind"] == "claim") and r["gaps"])
    if outcome["outcome"] != "SIMPLER_ALTERNATIVE" and court["material"]:
        for alt in sorted(review.case.alternatives, key=lambda a: a.title.casefold()):
            # Keep one absent performance comparison open when cost and effort
            # are known. Invalid measurements and other gaps still block sign-off.
            failures = {}
            complete = True
            effort = False
            missing_performance = []
            cost = False
            for row in review.rows:
                refs = readings(row, alt.title)
                other = readings(row, "Proposal")
                if (not refs and other and not row["gaps"] and all(r["meets"] for r in other)
                        and alt.title not in row.get("rejected_options", [])
                        and (other[0]["metric"].endswith("latency") or other[0]["metric"] == "replica lag")):
                    missing_performance.append(row["label"])
                    continue
                if not refs or not other or not comparable(refs + other):
                    complete = False
                    continue
                if all(not r["meets"] for r in refs) and (row["hard"] or row["kind"] == "claim"):
                    # Collapse only the summary. Separate claim and limit checks remain inspectable.
                    scope = tuple(sorted((c["evidence_id"], c["location"]["quote_line"], c["value"])
                                         for c in refs))
                    failures.setdefault((equivalent_limit(row["label"]), scope), row["label"])
                if not all(r["meets"] for r in refs):
                    complete = False
                if refs[0]["metric"] in ("cost", "monthly cost"):
                    cost = True
                if refs[0]["metric"] == "operational steps":
                    effort = True
            if failures:
                outcome["reason"] += f" {alt.title} misses {', '.join(sorted(failures.values()))}."
            elif missing_performance and complete and effort and cost and len(missing_performance) == 1:
                # A single missing performance result cannot qualify a cheaper design.
                # Compare only verified options and make the outstanding test explicit.
                test = f"Measure {alt.title} against {missing_performance[0]} on the same workload."
                outcome["reason"] += f" {alt.title} remains unqualified. " + test
                outcome["unknowns"].append(test)
                outcome["next_check"] = test
            elif not complete or not effort:
                gaps.append(f"Compare {alt.title} on the same workload, including operating effort.")
        if not review.case.alternatives:
            gaps.append("Measure a simpler option before accepting the added complexity. " +
                        court["options"][1]["test"])
    if gaps:
        outcome["consequences"] = " ".join([proposal["maintenance"], proposal["failure"], *proposal["cost"]])
        outcome.update(selected_option=None, selected_option_id=None, outcome="INSUFFICIENT_EVIDENCE", label="Insufficient evidence",
                       justification="INSUFFICIENT", reason=gaps[0], objection=gaps[0],
                       next_check=gaps[0], reversal="Reconsider after resolving the decisive gaps. " + proposal["reversal"])
        outcome["unknowns"].extend(g for g in gaps if g not in outcome["unknowns"])
    elif outcome["outcome"] == "SIMPLER_ALTERNATIVE":
        winner = next(o for o in court["options"] if o["option"] == outcome["selected_option"])
        outcome["next_check"] = winner["test"]
        # Keep rollback guidance for the original design apart from the selected option.
        other = f" Only if adopting the proposal ({review.case.proposed_decision}) instead — "
        outcome["consequences"] += other + " ".join([proposal["maintenance"], proposal["failure"]])
        outcome["reversal"] += other + proposal["reversal"]
    elif court["disputes"]:
        outcome["objection"] = court["disputes"][0]["objection"]
