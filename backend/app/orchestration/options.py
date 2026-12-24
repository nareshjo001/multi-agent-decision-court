"""Compare verified option readings. Suggestions and maintenance risks are never extra votes."""
from app.decision_graph.review import comparable, comparison, readings, independent_alternative


def apply_tradeoffs(review, outcome):
    """An unresolved decisive comparison cannot earn approval through specialist agreement."""
    court = review.court
    proposal = court["options"][-1]
    outcome["consequences"] = " ".join([proposal["maintenance"], proposal["failure"], *proposal["cost"]])
    outcome["reversal"] += " " + proposal["reversal"]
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
            failures = []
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
                    failures.append(row["label"])
                if not all(r["meets"] for r in refs):
                    complete = False
                if refs[0]["metric"] in ("cost", "monthly cost"):
                    cost = True
                if refs[0]["metric"] == "operational steps":
                    effort = True
            if failures:
                outcome["reason"] += f" {alt.title} misses {', '.join(sorted(failures))}."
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
        outcome.update(selected_option=None, selected_option_id=None, outcome="INSUFFICIENT_EVIDENCE", label="Insufficient evidence",
                       justification="INSUFFICIENT", reason=gaps[0], objection=gaps[0],
                       next_check=gaps[0], reversal="Reconsider after resolving the decisive gaps. " + proposal["reversal"])
        outcome["unknowns"].extend(g for g in gaps if g not in outcome["unknowns"])
    elif outcome["outcome"] == "SIMPLER_ALTERNATIVE":
        winner = next(o for o in court["options"] if o["option"] == outcome["selected_option"])
        outcome["next_check"] = winner["test"]
    elif court["disputes"]:
        outcome["objection"] = court["disputes"][0]["objection"]
