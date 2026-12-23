"""
Sensitivity & What-If Analysis Engine.
Implements Module 23 (Sensitivity & What-If Engine).
Simulates variations in assumptions, costs, evidence presence, and requirement priorities to discover
decision tipping points and vulnerabilities.
"""

from typing import Any, Dict, List, Optional, Tuple
from decimal import Decimal
import re
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.decision_graph.checks import LIMIT, quantity, normalize_limit
from app.evidence.doc_ingestion import check_text
from app.intake import as_draft, check_fields, informational

from app.schemas.entities import DecisionCase, Assumption, Evidence, AgentFinding, generate_id
from app.schemas.court import Verdict
from app.services.llm_provider import BaseLLMProvider, LLMMessage, execute_structured_prompt


class WhatIfRequest(BaseModel):
    """Free text is a request for clarification, never an executable edit."""
    model_config = ConfigDict(extra="forbid", str_max_length=4000, str_strip_whitespace=True)
    condition: str | None = None
    variable_changed: str | None = None
    run_id: str | None = None
    version: int | None = None
    kind: str | None = None
    target_id: str | None = None
    original: str | None = None
    proposed: str | None = None
    units: str | None = None
    confirmed: StrictBool = False
    allow_live: StrictBool = False


WORKLOAD = re.compile(r"(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>RPS|requests/sec)", re.I)


def scenario_targets(case):
    for req in case.requirements + case.constraints:
        limit = LIMIT.fullmatch(normalize_limit(req.description))
        if limit and quantity(limit):
            yield dict(kind="requirement", target_id=req.req_id, label=req.description,
                       original=limit["number"], units=limit["unit"] or ("USD" if limit["currency"] else "unit not specified"))
    load = WORKLOAD.fullmatch(case.workload or "")
    if load:
        yield dict(kind="workload", target_id="workload", label=case.workload,
                   original=load["number"], units=load["unit"])
    for item in case.assumptions:
        yield dict(kind="assumption", target_id=item.assumption_id, label=item.statement,
                   original=item.statement, units="statement")
    for item in case.evidence:
        if item.evidence_id in case.included_evidence_ids:
            yield dict(kind="evidence", target_id=item.evidence_id, label=item.source_reference or item.evidence_id,
                       original="available", units="availability")


def apply_change(baseline, change):
    """Apply one confirmed substitution, preserving measured conditions on the sources."""
    case = baseline.model_copy(deep=True)
    for dependency in case.assumptions:
        dependency.confirmed_once = True
    key = change.target_id
    target = next((t for t in scenario_targets(case) if t["target_id"] == key and t["kind"] == change.kind), None)
    if not target or change.original != target["original"] or change.units != target["units"]:
        raise ValueError("Select an existing target and keep its original value and units.")
    value = change.proposed
    if not value or value == change.original or "\n" in value or "\r" in value:
        raise ValueError("Supply a different value on one line.")
    if change.kind == "evidence":
        if value != "unavailable":
            raise ValueError("Only approved evidence can be withdrawn.")
        case.evidence = [item for item in case.evidence if item.evidence_id != key]
        case.included_evidence_ids.remove(key)
        for claim in case.claims:
            claim.source_evidence_ids = [eid for eid in claim.source_evidence_ids if eid != key]
        case.raw_text = None
    elif change.kind == "assumption":
        check_text(value)
        item = next(a for a in case.assumptions if a.assumption_id == key)
        if any(a.statement == value for a in case.assumptions):
            raise ValueError("Choose a distinct assumption.")
        if item.criticality and informational(value):
            raise ValueError("Retire a dependency only through a confirmed scope change.")
        item.decision = None
        item.statement = value
        item.criticality = 0.0 if informational(value) else 1.0
    else:
        if (not re.fullmatch(r"\d{1,12}(?:\.\d{1,6})?", value)
                or Decimal(value) == Decimal(change.original)):
            raise ValueError("Enter a different number in the displayed units.")
        if change.kind == "workload":
            if Decimal(value) <= 0:
                raise ValueError("Workload must be positive.")
            case.workload = WORKLOAD.sub(lambda m: value + m[0][len(m["number"]):], case.workload)
        else:
            req = next(r for r in case.requirements + case.constraints if r.req_id == key)
            text = req.description
            # Locate the final numeric threshold in the original wording, preserving scope and units.
            start, end = list(re.finditer(r"\d+(?:\.\d+)?", text))[-1].span()
            req.description = text[:start] + value + text[end:]
            if not quantity(LIMIT.fullmatch(normalize_limit(req.description))):
                raise ValueError("Value outside the supported range.")
            goal = (case.target_metric or "").strip()
            if goal and text.casefold() in {goal.casefold(), (goal + " " + (case.units or "")).casefold()}:
                case.target_metric = req.description
    check_fields(as_draft(case))
    return case


class WhatIfScenarioResult(BaseModel):
    scenario_id: str = Field(default_factory=lambda: generate_id("SCENARIO"))
    scenario_title: str
    condition_tested: str = Field(description="e.g., 'What if assumption A-01 is invalidated?', 'What if migration cost doubles?'")
    verdict_impact: str = Field(description="UNCHANGED, DOWNGRADED_TO_PARTIALLY_VALID, FLIPPED_TO_INVALID, or HIGH_RISK")
    tipping_point_threshold: Optional[str] = None
    recommended_pivot: Optional[str] = None
    rationale: str


class SensitivityAnalysisOutput(BaseModel):
    most_fragile_assumptions: List[str] = Field(default_factory=list)
    critical_cost_or_risk_thresholds: List[str] = Field(default_factory=list)
    scenarios: List[WhatIfScenarioResult] = Field(default_factory=list)
    robustness_score: float = Field(default=0.7, ge=0.0, le=1.0, description="Overall decision robustness to variable fluctuations")


SYSTEM_PROMPT = """You are the Sensitivity & What-If Analyst in the Multi-Agent Decision Court.
Your responsibility:
1. Suggest hypotheses only. No scenario has been executed or verified.
2. Formulate realistic What-If scenarios:
   - What if a critical assumption fails?
   - What if costs or timeline exceed estimates by 50% or 100%?
   - What if a core piece of evidence is removed or discredited?
   - What if requirement priorities shift?
3. Pinpoint exact tipping points where the decision flips from viable to invalid, and identify recommended pivot alternatives.
"""


class SensitivityEngine:
    def __init__(self, provider: BaseLLMProvider):
        self.provider = provider

    async def run_sensitivity_analysis(
        self, case: DecisionCase, verdict: Verdict
    ) -> Tuple[SensitivityAnalysisOutput, List[AgentFinding]]:
        assumptions_str = "\n".join([f"[{a.assumption_id}] {a.statement} (Criticality: {a.criticality})" for a in case.assumptions])
        claims_str = "\n".join([f"[{c.claim_id}] {c.statement}" for c in case.claims])
        alts_str = "\n".join([f"[{alt.alt_id}] {alt.title}" for alt in case.alternatives])

        user_prompt = (
            f"Case: {case.title}\n"
            f"Proposed Decision: {case.proposed_decision}\n"
            f"Current Verdict: {verdict.verdict.value} (Confidence: {verdict.confidence:.2f})\n"
            f"Decision Drivers: {verdict.critical_decision_drivers}\n\n"
            f"ASSUMPTIONS:\n{assumptions_str}\n\n"
            f"CLAIMS:\n{claims_str}\n\n"
            f"ALTERNATIVES:\n{alts_str}\n"
        )

        messages = [
            LLMMessage(role="system", content=SYSTEM_PROMPT),
            LLMMessage(role="user", content=user_prompt),
        ]

        result: SensitivityAnalysisOutput = await execute_structured_prompt(
            provider=self.provider,
            messages=messages,
            schema=SensitivityAnalysisOutput,
        )

        if case.confirmed and getattr(self.provider, "scope", {}).get("mode") == "DEMO":
            result = SensitivityAnalysisOutput(scenarios=[WhatIfScenarioResult(
                scenario_title="Suggested follow-up", condition_tested="What if the workload changes from "
                + (case.workload or "the reviewed conditions") + "?", verdict_impact="NOT_TESTED",
                rationale="No modified inputs were evaluated.")])
        findings = [
            AgentFinding(
                case_id=case.case_id,
                task_id=generate_id("TASK-SENS"),
                agent="sensitivity_engine",
                target_id=case.proposed_decision,
                status=f"ROBUSTNESS_{result.robustness_score:.2f}",
                reason=f"Tested {len(result.scenarios)} What-If scenarios. Robustness: {result.robustness_score:.2f}",
                confidence=result.robustness_score,
                metadata={
                    "fragile_assumptions": result.most_fragile_assumptions,
                    "thresholds": result.critical_cost_or_risk_thresholds,
                },
            )
        ]

        return result, findings
