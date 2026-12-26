"""Sourced arguments use immutable check rows, never a specialist vote."""
from app.agents.cross_examiner import CrossExaminationEngine
from app.agents.defense import DefenseAgent
from app.agents.prosecution import ProsecutionAgent
from app.config import settings
from app.evidence.reconciliation import EvidenceReconciliationEngine
from app.schemas.enums import EdgeType, NodeType


def priorities(review):
    """Visit every material target. Stable ties keep order independent of input position."""
    def rank(row):
        claim = review.claims.get(row["target_id"])
        return (not row["conflict"], not row["hard"], not bool(claim and claim.is_core_decision_claim),
                row["status"] not in ("UNSATISFIED", "CONTRADICTED"), row["target_id"])

    rows = sorted(review.rows, key=rank)
    disputed = [r for r in rows if r["conflict"] or r["status"] in ("UNSATISFIED", "CONTRADICTED")
                or (r["gaps"] and r["citations"] and (r["hard"] or r["kind"] == "claim"))]
    if review.court["material"] and not disputed:
        # With no direct conflict, examine the material benefit or unresolved premise,
        # not every unrelated, settled check on the proposal.
        disputed = [r for r in rows if r["kind"] == "claim" and (
            review.claims[r["target_id"]].is_core_decision_claim or r["status"] == "UNKNOWN"
            or any(c["option"] == "Current" and not c["meets"] for c in r["citations"]))]
        if not disputed:
            disputed = [r for r in rows if r["hard"] and r["status"] == "UNKNOWN"]
        if not disputed and rows:
            disputed = [min(rows, key=lambda r: (r["kind"] != "claim", r["label"], r["target_id"]))]
        if not disputed:
            disputed = [dict(target_id=review.proposal, label=review.case.proposed_decision,
                             citations=[], conflict=False, gaps=["No testable claim supplied."],
                             kind="proposal", status="UNKNOWN", hard=False)]
    return disputed


def check_argument(arg, key, side, references):
    expected = sorted({c["evidence_id"] for c in references})
    if (arg.target_claim_id != key or arg.side != side or arg.supporting_evidence_ids != expected
            or any(f"[{c['evidence_id']} line {c['location']['quote_line']}]" not in arg.statement
                   for c in references)):
        raise ValueError("Argument does not match the verified evidence for this side")


def debate(review, rows, memory, fail, progress):
    reconciled = []

    def begin(role):
        # Roles may examine many targets. Emit the transition once for the entire batch.
        task = review.court["tasks"][role]
        if task["status"] == "planned":
            task["status"] = "running"
            progress("ROLE", "Started " + role.replace("_", " "), role)
        return role

    for row in rows:
        key = row["target_id"]
        selected = review.selection[key]
        evidence = sorted(row["citations"], key=lambda r: (
            r["evidence_id"], r["location"]["quote_line"]))
        opposed = [c for c in evidence if c["option"] == "Proposal" and not c["meets"]]
        supporting = [c for c in evidence if c["option"] == "Proposal" and c["meets"]]
        objections = opposed or [c for c in evidence if c["option"] != "Proposal" and c["meets"]]
        try:
            role = begin("prosecution")
            challenger = ProsecutionAgent.challenge(row, objections, review.court["options"])
            check_argument(challenger, key, "PROSECUTION", objections)
            role = begin("defense")
            response = DefenseAgent.answer(row, supporting, opposed)
            check_argument(response, key, "DEFENSE", supporting)
            role = begin("reconciliation")
            refs = [review.sources[eid] for eid in selected["evidence_ids"]]
            comparison = EvidenceReconciliationEngine.compare_sources(row, refs, selected.get("flags", []))
            if (comparison.topic_or_claim_id != key or
                    set(comparison.conflicting_evidence_ids) - set(selected["evidence_ids"]) or
                    (row["conflict"] and comparison.status.value != "UNRESOLVED")):
                raise ValueError("Invalid source comparison")
            role = begin("cross_examiner")
            turns, stop = CrossExaminationEngine.examine_record(
                challenger, response, comparison, evidence, settings.MAX_DEBATE_ROUNDS)
            if (not 1 <= len(turns) <= settings.MAX_DEBATE_ROUNDS or any(
                    t.target_claim_id != key or t.resolution_state != comparison.status.value for t in turns)):
                raise ValueError("Inconsistent examination")
        except Exception as exc:
            fail(role, exc)
            return []
        # Publish the pair only after both sides and the comparison have been checked.
        for arg in (challenger, response):
            review.graph.add_node(arg.arg_id, arg.statement, NodeType.COUNTERARGUMENT,
                                  {"side": arg.side, "run_id": review.run_id})
            review.graph.add_edge(arg.arg_id, key, EdgeType.INFORMS)
            for eid in arg.supporting_evidence_ids:
                review.graph.add_edge(arg.arg_id, eid, EdgeType.DERIVED_FROM)
        memory.arguments.extend([challenger, response])
        reconciled.append(comparison)
        uncertainty = comparison.resolution_rationale if comparison.status.value == "UNRESOLVED" else None
        memory.cross_examinations.extend(turns)
        review.court["disputes"].append(dict(
            target_id=key, label=row["label"], objection=challenger.statement, response=response.statement,
            objection_sources=challenger.supporting_evidence_ids, response_sources=response.supporting_evidence_ids,
            concession=("The adverse reading remains on record." if opposed else
                        "The proposal has no verified passing result for this check." if not supporting else "The result covers only the stated test."),
            uncertainty=uncertainty, stop=stop, rounds=len(turns), reconciliation=comparison.model_dump(mode="json", exclude={"reconciliation_id"})))
        review.graph.record(key, row["status"], row.get("reason", row["label"]),
                            dispute=comparison.status.value, stop=stop)
    return reconciled
