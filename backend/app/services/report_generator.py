"""
Final Decision Report Generator.
Implements Module 26 (Final Decision Report Generator).
Renders a comprehensive, auditable markdown document containing executive summary,
graph breakdown, adversarial transcripts, sensitivity results, and actionable recommendations.
"""

from datetime import datetime, timezone
from typing import List, Optional

from app.schemas.entities import DecisionCase, generate_id
from app.schemas.court import (
    Verdict,
    FinalDecisionReport,
    CrossExaminationTurn,
    ReconciledEvidenceItem,
)
from app.agents.sensitivity_engine import SensitivityAnalysisOutput


class ReportGenerator:
    """
    Renders structured case verdicts into comprehensive human-readable reports.
    """

    @staticmethod
    def generate_report(
        case: DecisionCase,
        verdict: Verdict,
        cross_examinations: Optional[List[CrossExaminationTurn]] = None,
        reconciliations: Optional[List[ReconciledEvidenceItem]] = None,
        sensitivity: Optional[SensitivityAnalysisOutput] = None,
    ) -> FinalDecisionReport:
        if verdict.review:
            return draft_adr(case, verdict)
        cross_turns = cross_examinations or []
        reconciled_items = reconciliations or []

        # Build Markdown sections
        lines: List[str] = []
        lines.append(f"# Multi-Agent Decision Court — Final Verdict Report")
        lines.append(f"**Case Title:** {case.title}  ")
        lines.append(f"**Case ID:** `{case.case_id}` | **Version:** {case.version} | **Adjudication Date:** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}\n")
        lines.append("---")

        scope = case.provider_scope
        if scope:
            label = "DEMO - simulated output" if scope["mode"] == "DEMO" else "LIVE"
            lines.insert(0, f"> **{label}** | {scope['model']} | {scope['destination']}\n")
            lines.append(f"Included excerpts: {len(case.evidence)}")
            if case.exclusions:
                lines.append("Excluded items cannot substantiate this decision.")
                lines.extend(f"- {item}" for item in case.exclusions)
            for item in case.evidence:
                lines.extend(f"- {item.evidence_id} - {reason}" for reason in item.metadata.get("limitations", []))
            for gap in case.known_gaps:
                lines.append(f"- Unanswered: {gap}")

        # 1. Executive Summary & Verdict Callout
        lines.append("## 1. Executive Verdict & Judicial Calibration")
        lines.append(f"> ### **VERDICT:** `{verdict.verdict.value}` (Confidence: {verdict.confidence * 100:.1f}%)")
        lines.append(f"> **Decision Correctness:** `{verdict.decision_correctness.status.value}` (Confidence: {verdict.decision_correctness.confidence * 100:.1f}%)  ")
        lines.append(f"> {verdict.decision_correctness.summary or 'Outcome alignment verified.'}\n>")
        lines.append(f"> **Decision Justification:** `{verdict.decision_justification.status.value}` (Confidence: {verdict.decision_justification.confidence * 100:.1f}%)  ")
        lines.append(f"> {verdict.decision_justification.summary or 'Evidence and logical coherence audited.'}\n")
        lines.append(f"**Judicial Rationale:** {verdict.summary_verdict_rationale}\n")

        # 2. Case Understanding & Decision Statement
        lines.append("## 2. Case Understanding & Proposed Action")
        lines.append(f"- **Problem Statement:** {case.problem}")
        lines.append(f"- **Proposed Decision:** **{case.proposed_decision}**")
        if case.intake_version:
            lines.append(f"- Current system: {case.current_system or 'Unknown'}")
            lines.append(f"- Workload: {case.workload or 'Unknown'}")
            lines.append(f"- Target: {case.target_metric or 'Unknown'} | Units: {case.units or 'Unknown'}")
        if case.context:
            lines.append(f"- **Context:** {case.context}")
        lines.append("")

        # 3. Requirements & Constraints Fit
        lines.append("## 3. Requirements & Constraints Audit")
        all_reqs = case.requirements + case.constraints
        if all_reqs:
            lines.append("| ID | Description | Type | Status | Satisfaction Score |")
            lines.append("|---|---|---|---|---|")
            for r in all_reqs:
                req_type = "Critical Constraint" if r.is_constraint or r.is_critical else "Requirement"
                score = "Unassessed" if r.satisfaction_score is None else f"{r.satisfaction_score * 100:.0f}%"
                lines.append(f"| `{r.req_id}` | {r.description} | {req_type} | `{r.status.value}` | {score} |")
            lines.append("")
        else:
            lines.append("_No explicit constraints were recorded for this case._\n")

        # 4. Atomic Claims & Evidence Grounding
        lines.append("## 4. Claims Investigation & Evidence Provenance")
        if case.claims:
            for c in case.claims:
                lines.append(f"### Claim `{c.claim_id}`: *\"{c.statement}\"*")
                confidence = "Unassessed" if c.confidence is None else f"{c.confidence * 100:.0f}%"
                lines.append(f"- **Support Status:** `{c.status.value}` (Confidence: {confidence})")
                if c.source_evidence_ids:
                    lines.append("- Reviewed sources (unassessed): " + ", ".join(c.source_evidence_ids))
                if c.supporting_evidence_ids:
                    lines.append(f"- **Supporting Evidence IDs:** `{', '.join(c.supporting_evidence_ids)}`")
                if c.contradicting_evidence_ids:
                    lines.append(f"- **Contradicting Evidence IDs:** `{', '.join(c.contradicting_evidence_ids)}`")
                lines.append("")
        if case.evidence:
            lines.append("**Evidence Catalog:**")
            for e in case.evidence:
                lines.append(f"- {e.evidence_id} ({e.source_reference}). {e.provenance_reason}")
                if e.metadata.get("snapshot"):
                    lines.append(f"  - Source {e.metadata.get('source_id')} | Snapshot {e.metadata['snapshot']}")
                lines.append("    " + e.content.replace("\n", "\n    "))
            lines.append("")

        # 5. Assumption Audit & Dependency Mapping
        lines.append("## 5. Assumption Audit")
        if case.assumptions:
            lines.append("| ID | Assumption Statement | Explicit? | Validity Status | Criticality |")
            lines.append("|---|---|---|---|---|")
            for a in case.assumptions:
                lines.append(f"| `{a.assumption_id}` | {a.statement} | {'Yes' if a.is_explicit else 'No (Hidden)'} | `{a.status.value}` | {a.criticality * 100:.0f}% |")
            lines.append("")

        # 6. Adversarial Summary (Prosecution vs Defense)
        lines.append("## 6. Adversarial Proceedings & Cross-Examination")
        lines.append("### Prosecution Challenges")
        for arg in verdict.counterarguments:
            lines.append(f"- **{arg.title}** (Severity {arg.severity_or_strength * 100:.0f}%): {arg.statement}")
        lines.append("\n### Defense Case & Concessions")
        for arg in verdict.defense_arguments:
            lines.append(f"- **{arg.title}** (Strength {arg.severity_or_strength * 100:.0f}%): {arg.statement}")
        lines.append("")

        if cross_turns:
            lines.append("### Cross-Examination Exchange Transcript")
            for t in cross_turns:
                lines.append(f"**Round {t.round_number} on `{t.target_claim_id}`** (Status: `{t.resolution_state}`):")
                lines.append(f"- *Prosecution:* {t.challenge}")
                lines.append(f"- *Defense:* {t.defense_response}")
                if t.counter_challenge:
                    lines.append(f"- *Follow-up:* {t.counter_challenge}")
                if t.unresolved_uncertainty:
                    lines.append(f"- *Unresolved Gap:* {t.unresolved_uncertainty}")
                lines.append("")

        # 7. Evidence Reconciliation
        if reconciled_items:
            lines.append("## 7. Evidence Reconciliation")
            for rec in reconciled_items:
                lines.append(f"- **Topic/Claim:** `{rec.topic_or_claim_id}` | Status: `{rec.status.value}`")
                lines.append(f"  - **Rationale:** {rec.resolution_rationale}")
                lines.append(f"  - **Source Authority & Date:** {rec.authority_comparison or 'N/A'}")
            lines.append("")

        # 8. Risks & Alternatives Matrix
        lines.append("## 8. Risks & Viable Alternatives")
        if case.risks:
            lines.append("**Identified Risks:**")
            for rk in case.risks:
                lines.append(f"- `[{rk.risk_id}]` **({rk.category.value} - Severity {rk.severity_score * 100:.0f}%):** {rk.description}")
            lines.append("")
        if case.alternatives:
            lines.append("**Comparative Alternatives:**")
            for alt in case.alternatives:
                lines.append(f"- **{alt.title}** ({alt.category} | Feasibility {alt.estimated_feasibility * 100:.0f}% | Fit {alt.requirement_fit_score * 100:.0f}%): {alt.description}")
            lines.append("")

        # 9. Sensitivity Analysis & Decision Drivers
        lines.append("## 9. Sensitivity & Tipping-Point Analysis")
        if sensitivity:
            lines.append(f"**Overall Decision Robustness:** `{sensitivity.robustness_score * 100:.0f}%`")
            if sensitivity.most_fragile_assumptions:
                lines.append(f"- **Most Fragile Assumptions:** {', '.join(sensitivity.most_fragile_assumptions)}")
            if sensitivity.scenarios:
                lines.append("\n**Stress-Test What-If Scenarios:**")
                for s in sensitivity.scenarios:
                    lines.append(f"- **Scenario:** *{s.condition_tested}* $\\rightarrow$ Impact: `{s.verdict_impact}`")
                    if s.tipping_point_threshold:
                        lines.append(f"  - *Tipping Point:* {s.tipping_point_threshold}")
                    if s.recommended_pivot:
                        lines.append(f"  - *Recommended Pivot:* {s.recommended_pivot}")
            lines.append("")

        # 10. Recommended Next Actions & Human Review
        lines.append("## 10. Recommended Next Actions & Human Review")
        if verdict.recommended_next_actions:
            for idx, action in enumerate(verdict.recommended_next_actions, 1):
                lines.append(f"{idx}. {action}")
            lines.append("")
        if verdict.missing_information:
            lines.append("**Missing Information To Collect:**")
            for info in verdict.missing_information:
                lines.append(f"- {info}")
            lines.append("")

        lines.append("> [!NOTE]")
        lines.append("> **Human-in-the-Loop Notice (Module 36):** The Multi-Agent Decision Court provides evidence-grounded validation advice. Final execution authority rests with the designated Human Reviewer.")

        markdown_body = "\n".join(lines)

        return FinalDecisionReport(
            report_id=generate_id("REP"),
            case_id=case.case_id,
            case_title=case.title,
            executive_summary=verdict.summary_verdict_rationale,
            case_understanding=f"Problem: {case.problem} | Proposed Decision: {case.proposed_decision}",
            original_decision=case.proposed_decision,
            verdict=verdict,
            markdown_content=markdown_body,
        )


def evidence_summary(review):
    """One entry per observation. A claim and a requirement may use different thresholds."""
    groups = {}
    for row in review["checks"]:
        role = "Hard requirement" if row["hard"] else row["kind"].capitalize()
        # Plain context excerpts have no pass/fail result and may repeat a measurement.
        # They remain in the appendix. Scoped exclusions and workload notes belong here.
        scope = [n for n in row.get("context", []) if n.get("purpose")]
        for ref in row["citations"] + scope:
            loc = ref.get("location") or {}
            line = loc.get("quote_line") or ref.get("line")
            key = (ref["evidence_id"], ref.get("source_id"), ref.get("snapshot"), ref.get("revision"),
                   tuple(sorted(loc.items())), line, ref.get("option"), ref["quote"], ref.get("purpose"))
            path = loc.get("path") or ref["evidence_id"]
            load = " · form workload " + loc["workload"] if loc.get("workload") else ""
            title = f"- {ref.get('option') or 'Context'} · {path} line {line}{load} · {ref['quote']}"
            if loc.get("raw"):
                title += f" · reading {loc['raw']} · source {ref['source_id'][-8:]}"
            if ref.get("revision"):
                title += " · revision " + ref["revision"]
            _, roles = groups.setdefault(key, (title, []))
            result = ref.get("purpose") or {True: "meets", False: "misses"}.get(ref.get("meets"), "unknown")
            detail = ref.get("reason") if ref.get("purpose") else ""
            roles.append(f"{role} {row['label']} ({result})" + (f" — {detail}" if detail else ""))
    return [title + " · " + " / ".join(roles) for title, roles in groups.values()]


def draft_adr(case, verdict):
    """Render only the saved, reconciled checks. Do not re-assess during reads."""
    review = verdict.review
    scope = case.provider_scope
    calls = review.get("calls")
    challenge = review.get("challenge") or {}
    mode = "Mode or attempts unknown"
    if review.get("route") == "verified" and calls == []:
        mode = "Local evidence checks · 0 model requests"
    elif challenge.get("simulated") and challenge.get("attempts") == 0 and calls == []:
        mode = "Simulated specialist example · fixture · 0 external attempts"
    elif calls:
        mode = "Recorded attempts · " + ", ".join(c.get("mode", "unknown") for c in calls)
    if scope.get("mode") == "DEMO":
        mode = "DEMO · " + mode
    option = review.get("selected_option")
    if not option and review["outcome"] in ("JUSTIFIED", "CONDITIONALLY_JUSTIFIED"):
        option = case.proposed_decision
    subject = option or case.proposed_decision
    lines = [
        f"> **{mode}** | {scope.get('model', '')} | {scope.get('destination', '')}",
        f"# Draft Architecture Decision Record — {case.title}",
        f"Case {case.case_id} · Version {case.version} · Run {review['run_id']}",
        "## Decision at a glance", f"**{review['label']}**", review["reason"],
        "Recommended by the app — " + (option or "No option selected"),
        "Proposal under review — " + case.proposed_decision,
        *(["Next investigation — " + review["investigation"]["summary"]] if review.get("investigation") else []),
        *["Open question — " + q for q in review.get("questions", [])],
        *evidence_summary(review),
        *([review.get("explanation_label", "Objection") + " — " + subject + " · " + review["objection"]]
          if review["objection"] and review["objection"] != review["reason"] else []),
        "Next test — " + subject + " · " + review["next_check"], "Reopen when — " + subject + " · " + review["reversal"],
        *["- " + gap for gap in review["unknowns"][:3]],
        "## Technical appendix", "## Context", case.problem,
        "Priority — " + (case.comparison_priority or "No automatic trade-off"),
        "Added burden — " + (case.complexity_reason or "None specified"), f"Current system — {case.current_system or 'Unknown'}",
        f"Workload — {case.workload or 'Unknown'}",
        f"Target — {case.target_metric or 'Unknown'} {case.units or ''}",
        f"Proposal — {case.proposed_decision}", case.context or "",
        "## Recommendation", f"**{review['label']}**", review["reason"],
        f"Feasibility — {review['feasibility']}. {review['feasibility_reason']}",
        "Justification — " + review["justification"],
        "## Requirements and claims",
    ]
    for row in review["checks"]:
        kind = "hard requirement" if row["hard"] else row["kind"]
        lines.append(f"- {kind} · {row['target_id']} · {row['label']} — {row['status']}")
        lines.extend(f"  - {r['relation']} · {r['evidence_id']} · {r['reason']}" for r in row["citations"])
        lines.extend(f"  - {gap}" for gap in row["gaps"])
        for n in row.get("context", []):
            lines.append(f"  - Context · {n['evidence_id']} line {n['line']} · {n['quote']}")
            if n.get("purpose"):
                lines.append(f"    - {n['purpose']} · {n['reason']} Snapshot {n['snapshot']} · "
                             f"Revision {n.get('revision') or 'unspecified'}")
    if review.get("obligations"):
        lines.append("## Decision dependencies")
        for item in review["obligations"]:
            lines.append(f"- {item['statement']} · {item['status']} · {item['assumption_id']}")
            lines.append("  - " + item["reason"])
            if decision := item.get("decision"):
                lines.append(f"  - Reviewed by {decision['reviewer']} in version {decision['version']}")
            if ref := item["citation"]:
                lines.append(f"  - {ref['evidence_id']} line {ref['line']} · {ref['quote']} · Snapshot {ref['snapshot']}")
    lines.extend(["## Alternatives", *["- " + a for a in (review["alternatives"] or ["None supplied"])],
                  "## Sources"])
    used = {r["evidence_id"] for row in review["checks"] for r in row["citations"]}
    used.update(n["evidence_id"] for row in review["checks"] for n in row.get("context", [])
                if n.get("purpose") == "judgment")
    used.update(a["citation"]["evidence_id"] for a in review.get("obligations", []) if a["citation"])
    for item in case.evidence:
        m = item.metadata
        note = "Cited" if item.evidence_id in used else "Unverified candidate only"
        lines.append(f"- {note} · {item.evidence_id} · {item.source_reference} · {m.get('source_id')}")
        lines.append(f"  - Revision {m.get('revision') or 'unspecified'} · Snapshot {m.get('snapshot')}")
        for row in review["checks"]:
            for ref in row["citations"]:
                if ref["evidence_id"] == item.evidence_id:
                    lines.append(f"    > Line {ref['location']['quote_line']} · {ref['quote']}")
        lines.extend("  - " + issue for issue in m.get("limitations", []))
    if not case.evidence:
        lines.append("No selected sources.")
    if case.exclusions:
        lines.append("Excluded material cannot substantiate this decision.")
        lines.extend("- " + item for item in case.exclusions)
    if review.get("tasks"):
        lines.extend(["## Review plan", "Mode — " + review.get("route", "historical")])
        for role, task in review["tasks"].items():
            level = "required" if task["required"] else "optional"
            duration = f" · {task['elapsed_ms']} ms" if "elapsed_ms" in task else ""
            lines.append(f"- {role} · {level} · {task['status']}{duration} · {task['reason']} {task['effect']}")
            lines.append("  - Targets " + ", ".join(task["targets"]) + " · Prerequisites "
                         + (", ".join(task["requires"]) or "none"))
        lines.append("## Cost and complexity")
        for item in review["options"]:
            lines.extend([f"### {item['option']} — {item['title']}", "Need — " + item["need"],
                          "Meets — " + (", ".join(item["benefits"]) or "No demonstrated benefit"),
                          "Still needed — " + (", ".join(item["unmet"]) or "No measured gap"),
                          "Evidence — " + (", ".join(item["evidence_ids"]) or "Missing"),
                          "Operating assumptions — " + " ".join(item["cost"]),
                          "Components — " + item["components"], "Maintenance — " + item["maintenance"],
                          "Failure to test — " + item["failure"], "Reversal — " + item["reversal"],
                          "Smallest test — " + item["test"]])
        lines.append("## Contested evidence")
        if not review["disputes"]:
            lines.append("No material dispute required cross-examination.")
        for issue in review["disputes"]:
            record = issue["reconciliation"]
            lines.extend([f"### {issue['label']} · {issue['target_id']}",
                          "Prosecution — " + issue["objection"], "Defense — " + issue["response"],
                          "Concession — " + issue["concession"],
                          "Provenance — " + record["authority_comparison"],
                          "Dates — " + record["date_comparison"],
                          "Applicability — " + record["applicability_comparison"],
                          f"{record['status']} · {record['resolution_rationale']}",
                          f"Rounds {issue['rounds']} · Stopped because of {issue['stop']}"])
        if challenge := review.get("challenge"):
            lines.extend(["## Optional challenge · unverified", challenge["statement"],
                          f"Group — {challenge['cohort']} · Baseline {challenge['baseline']}",
                          f"{challenge['status']} · {challenge['reason']} · {challenge['attempts']} model attempts"])
            if challenge["simulated"]:
                lines.append("Local simulation. No model contacted.")
        if review["opinions"] or review["suggestions"] or review.get("proposed_verdict"):
            lines.append("## Unverified opinions and suggested tests")
            if review.get("proposed_verdict"):
                lines.append("- Experimental judge label — " + review["proposed_verdict"])
            lines.extend(f"- {o['role']} · {o['target']} · {o['text']}" for o in review["opinions"])
            lines.extend("- Suggested only, not tested — " + q for q in review["suggestions"])
    if impact := review.get("impact"):
        lines.extend(["## Re-evaluation", impact["reason"],
                      "Prior trial — " + (impact["baseline"] or "None"),
                      "Reused verified checks — " + (", ".join(impact["reused"]) or "None"),
                      "Recomputed — " + (", ".join(impact["recomputed"]) or "None"),
                      "Comparisons, relevant disputes, policy and record evaluated again."])
    lines.append("## Evidence selection")
    for target, record in review["selection"].items():
        if "included" not in record:
            continue
        lines.append(f"- {target} · {record['rules']} · {len(record['included'])} included, "
                     f"{len(record['excluded'])} excluded · {record['input_estimate']} estimated input tokens")
        lines.extend("  - " + warning for warning in record["flags"])
        lines.extend(f"  - {item['evidence_id']} · {item['reason']}" for item in record["excluded"])
    count = len(calls) if calls is not None else "unknown"
    lines.append(f"Model attempts · {count}. Reserved token estimates include output headroom.")
    for call in calls or []:
        usage = call.get("usage") or f"{call['input_estimate']} estimated input tokens"
        lines.append(f"- {call['role']} · {call['mode']} · {call['model']} · {call['status']} · {usage}")
    lines.extend(["## Consequences", review["consequences"], "## Unresolved checks",
                  *["- " + gap for gap in (review["unknowns"] or ["No recorded gaps."])],
                  "## Next steps", review["next_check"], review["reversal"]])
    return FinalDecisionReport(
        report_id=generate_id("REP"), case_id=case.case_id, case_title=case.title,
        executive_summary=review["reason"], case_understanding=case.problem,
        original_decision=case.proposed_decision, verdict=verdict,
        markdown_content="\n\n".join(lines),
    )
