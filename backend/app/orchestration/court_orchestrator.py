"""
Court Orchestrator & Multi-Agent Execution Control Plane.
Implements Module 8 (Court Orchestrator), Module 33 (Task Graph & Parallel Execution),
and Module 47 (Reliability & Timeouts).
"""

import asyncio
from datetime import datetime, timezone
import logging
from typing import Any, Callable, Dict, List, Optional, Tuple
from pydantic import BaseModel, Field

from app.config import settings
from app.services.call_budget import BudgetError, RunBudget, TaskProvider
from app.schemas.enums import CaseState, VerdictStatus, ProvenanceType
from app.schemas.entities import DecisionCase, AgentFinding, generate_id
from app.schemas.court import (
    Verdict,
    FinalDecisionReport,
    Argument,
    CrossExaminationTurn,
    ReconciledEvidenceItem,
)
from app.decision_graph.review import GraphReview
from app.decision_graph.graph_engine import DecisionGraph
from app.services.llm_provider import BaseLLMProvider, get_llm_provider
from app.services.report_generator import ReportGenerator

# Import all specialized agents
from app.agents.case_analyst import CaseAnalystAgent
from app.agents.evidence_investigator import EvidenceInvestigatorAgent
from app.agents.assumption_auditor import AssumptionAuditorAgent
from app.agents.logic_analyst import LogicAnalystAgent
from app.agents.requirement_validator import RequirementValidatorAgent
from app.agents.theory_analyst import TheoryAnalystAgent
from app.agents.risk_analyst import RiskAnalystAgent
from app.agents.alternative_generator import AlternativeGeneratorAgent
from app.agents.prosecution import ProsecutionAgent
from app.agents.defense import DefenseAgent
from app.agents.cross_examiner import CrossExaminationEngine
from app.evidence.reconciliation import EvidenceReconciliationEngine
from app.agents.judge import JudgeAgent
from app.agents.sensitivity_engine import SensitivityEngine

logger = logging.getLogger(__name__)


class CourtEvent(BaseModel):
    sequence: int = 0
    run_id: Optional[str] = None
    event_id: str = Field(default_factory=lambda: generate_id("EVT"))
    case_id: str
    phase: str
    message: str
    agent: Optional[str] = None
    data: Dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class CourtExecutionResult(BaseModel):
    case_id: str
    state: CaseState
    verdict: Verdict
    report: FinalDecisionReport
    graph_data: Dict[str, Any]
    findings: List[AgentFinding]
    arguments: List[Argument]
    cross_examinations: List[CrossExaminationTurn]
    events: List[CourtEvent]
    duration_seconds: float


class IncompleteCourt(Exception):
    def __init__(self, reason: str, findings: List[AgentFinding], review=None):
        self.review = review
        super().__init__(reason)
        self.findings = findings


class CourtOrchestrator:
    """
    Central control plane coordinating the multi-agent decision court pipeline.
    Executes independent analytical agents in parallel, conducts adversarial cross-examination,
    reconciles evidence, summons the Judge, runs sensitivity tests, and outputs the final report.
    """

    def __init__(
        self,
        provider: Optional[BaseLLMProvider] = None,
        event_callback: Optional[Callable[[CourtEvent], None]] = None,
    ):
        self.provider = provider or get_llm_provider()
        self.event_callback = event_callback
        self.review = None
        self.baseline = None
        self.force_full = False

    def _emit_event(self, case_id: str, phase: str, message: str, agent: Optional[str] = None, data: Optional[Dict[str, Any]] = None) -> CourtEvent:
        event = CourtEvent(
            case_id=case_id,
            phase=phase,
            message=message,
            agent=agent,
            data=data or {},
        )
        if self.event_callback:
            try:
                self.event_callback(event)
            except Exception as e:
                logger.warning(f"Event callback failed: {e}")
        return event

    async def execute_court_session(self, case: DecisionCase, run_id: str | None = None) -> CourtExecutionResult:
        # Build initial Decision Graph
        graph = DecisionGraph.from_case(case)
        if (case.intake_version or case.confirmed) and not run_id:
            run_id = generate_id("RUN")
        review = GraphReview(case, run_id, graph) if run_id else None
        self.review = review

        budget = RunBudget(review.calls if review else [])
        try:
            if review and case.confirmed:
                from app.orchestration.routing import ReviewPlan
                from app.decision_graph.incremental_engine import prepare
                prepare(review, self.provider, self.baseline, self.force_full)
                return await ReviewPlan(review, self.provider, budget).execute(self._emit_event)
            if review and review.errors:
                raise IncompleteCourt(review.errors[0], [], review)
            return await self._execute(case, graph, review, run_id, budget)
        except BudgetError as exc:
            if review:
                review.errors.append(str(exc))
            raise IncompleteCourt(str(exc), review.findings if review else [], review) from exc

    async def _execute(self, case, graph, review, run_id, budget):
        start_time = datetime.now(timezone.utc)
        material = review.selected_evidence() if review else case.evidence
        proposal = ["DEC-" + case.case_id]
        claims = [c.claim_id for c in case.claims]
        requirements = [r.req_id for r in case.requirements + case.constraints]
        assumptions = [a.assumption_id for a in case.assumptions]

        def task(role, targets, evidence=()):
            return TaskProvider(self.provider, budget, case, role, targets or proposal, evidence)

        events: List[CourtEvent] = []
        all_findings: List[AgentFinding] = []

        case_id = case.case_id
        events.append(self._emit_event(case_id, "SUBMITTED", f"Case '{case.title}' submitted to Court."))

        # ---------------------------------------------------------------------
        # Phase 1: Case Analysis & Scope Framing (Module 9 & 10)
        # ---------------------------------------------------------------------
        events.append(self._emit_event(case_id, "ANALYZING", "Case Analyst examining objective, scope, and claims.", agent="case_analyst"))
        case_analyst = CaseAnalystAgent(task("case_analyst", proposal + claims))
        analysis_out, ca_findings = await case_analyst.analyze(case)
        all_findings.extend(ca_findings)

        # ---------------------------------------------------------------------
        # Phase 2: Parallel Analytical Agents Execution (Module 33)
        # ---------------------------------------------------------------------
        events.append(self._emit_event(
            case_id,
            "INVESTIGATING",
            "Dispatching 7 analytical agents concurrently (Evidence, Logic, Requirements, Assumptions, Theories, Risks, Alternatives).",
        ))

        evidence_agent = EvidenceInvestigatorAgent(task("evidence_investigator", claims), review)
        assumption_agent = AssumptionAuditorAgent(task("assumption_auditor", assumptions))
        logic_agent = LogicAnalystAgent(task("logic_analyst", claims + assumptions))
        requirement_agent = RequirementValidatorAgent(task("requirement_validator", requirements), review)
        theory_agent = TheoryAnalystAgent(task("theory_analyst", [t.theory_id for t in case.theories]))
        risk_agent = RiskAnalystAgent(task("risk_analyst", claims + [r.risk_id for r in case.risks]))
        alternative_agent = AlternativeGeneratorAgent(task("alternative_generator", claims + requirements))

        # Execute in parallel via asyncio.gather with timeout protection
        async def run_safe(coro, agent_name: str):
            try:
                # Per-call timeouts and retries are enforced inside the structured client.
                if review and agent_name in {"evidence_investigator", "requirement_validator"}:
                    return await asyncio.wait_for(coro, timeout=settings.LLM_TIMEOUT_SECONDS)
                return await coro
            except BudgetError as exc:
                if not review:
                    raise
                review.errors.append(str(exc))
                return None, []
            except Exception as e:
                reason = "timed out" if isinstance(e, TimeoutError) else "failed"
                return None, [
                    AgentFinding(
                        case_id=case_id,
                        task_id=generate_id(f"TASK-ERR-{agent_name}"),
                        agent=agent_name,
                        target_id=case.proposed_decision,
                        status="ERROR",
                        reason=f"{agent_name} {reason}",
                        confidence=0.0,
                    )
                ]

        results = await asyncio.gather(
            run_safe(evidence_agent.investigate_claims(case), "evidence_investigator"),
            run_safe(assumption_agent.audit_assumptions(case), "assumption_auditor"),
            run_safe(logic_agent.analyze_logic(case), "logic_analyst"),
            run_safe(requirement_agent.validate_requirements(case), "requirement_validator"),
            run_safe(theory_agent.analyze_theories(case), "theory_analyst"),
            run_safe(risk_agent.analyze_risks(case), "risk_analyst"),
            run_safe(alternative_agent.generate_alternatives(case), "alternative_generator"),
        )

        (
            (ev_investigations, ev_findings),
            (assump_out, assump_findings),
            (logic_out, logic_findings),
            (req_out, req_findings),
            (theory_out, theory_findings),
            (risk_out, risk_findings),
            (alt_out, alt_findings),
        ) = results

        for f_list in (ev_findings, assump_findings, logic_findings, req_findings, theory_findings, risk_findings, alt_findings):
            all_findings.extend(f_list)

        # ---------------------------------------------------------------------
        # Phase 3: Adversarial Layer (Prosecution, Defense, Cross-Exam) (Modules 16, 17, 20)
        # ---------------------------------------------------------------------
        failures = [f.reason for f in all_findings if f.status == "ERROR"]
        if review:
            review.merge(ev_investigations, claims=True)
            review.merge(req_out, claims=False)
            all_findings.extend(review.findings)
            failures.extend(review.errors)
        if failures:
            raise IncompleteCourt(failures[0], all_findings, review)

        events.append(self._emit_event(case_id, "DEBATING", "Commencing Prosecution and Defense adversarial proceedings.", agent="court"))

        prosecution_agent = ProsecutionAgent(task("prosecution", claims + assumptions + requirements))
        defense_agent = DefenseAgent(task("defense", claims + requirements, material))

        _, pros_args, pros_findings = await prosecution_agent.prosecute_case(case, all_findings)
        all_findings.extend(pros_findings)

        defense_case = case.model_copy(update={"evidence": material})
        _, def_args, def_findings = await defense_agent.defend_case(defense_case, pros_args, all_findings)
        all_findings.extend(def_findings)

        # Cross-Examination on primary disputed claims
        cross_turns: List[CrossExaminationTurn] = []

        if case.claims:
            for target_claim in case.claims:
                cross_engine = CrossExaminationEngine(task("cross_examiner", [target_claim.claim_id]),
                                                       max_rounds=settings.MAX_DEBATE_ROUNDS)
                c_turns, c_findings = await cross_engine.cross_examine_claim(case, target_claim, pros_args, def_args)
                cross_turns.extend(c_turns)
                all_findings.extend(c_findings)

        # ---------------------------------------------------------------------
        # Phase 4: Evidence Reconciliation (Module 21)
        # ---------------------------------------------------------------------
        events.append(self._emit_event(case_id, "RECONCILING", "Reconciling conflicting evidence and source authority.", agent="reconciliation"))
        reconciliation_engine = EvidenceReconciliationEngine(task("reconciliation", claims + requirements, material))
        reconciled_items, rec_findings = await reconciliation_engine.reconcile_conflicts(case, material)
        all_findings.extend(rec_findings)

        # ---------------------------------------------------------------------
        # Phase 5: Judicial Adjudication (Modules 24, 25, 53)
        # ---------------------------------------------------------------------
        events.append(self._emit_event(case_id, "JUDGING", "Supreme Judge synthesizing evidence and arguments for verdict.", agent="judge"))
        cited = {eid for finding in review.findings for eid in finding.evidence_ids} if review else set()
        judge_sources = [e for e in material if e.evidence_id in cited]
        judge_agent = JudgeAgent(task("judge", proposal + claims + requirements, judge_sources))
        verdict, judge_findings = await judge_agent.adjudicate(
            case=case,
            findings=review.findings if review else all_findings,
            prosecution_arguments=pros_args,
            defense_arguments=def_args,
            cross_examinations=cross_turns,
            reconciliations=reconciled_items,
        )
        if review:
            if verdict.case_id != case.case_id:
                raise IncompleteCourt("Judge returned a different case.", all_findings, review)
            if review.errors:
                raise IncompleteCourt(review.errors[0], all_findings, review)
            review.decide(verdict)
            judge_findings = [AgentFinding(
                task_id=generate_id("TASK-JUDGE"), agent="judge", case_id=case_id,
                target_id="REC-" + run_id, status=verdict.verdict.value,
                reason=verdict.summary_verdict_rationale, confidence=0,
                metadata={"run_id": run_id},
            )]
        all_findings.extend(judge_findings)

        # ---------------------------------------------------------------------
        # Phase 6: Sensitivity Analysis & Final Decision Report (Modules 23 & 26)
        # ---------------------------------------------------------------------
        events.append(self._emit_event(case_id, "SENSITIVITY", "Running What-If stress testing scenarios.", agent="sensitivity_engine"))
        sensitivity_engine = SensitivityEngine(task("sensitivity", claims + assumptions))
        sensitivity_output, sens_findings = await sensitivity_engine.run_sensitivity_analysis(case, verdict)
        all_findings.extend(sens_findings)
        if review:
            verdict.review["calls"] = review.calls
            review.record_recommendation(verdict.review)

        events.append(self._emit_event(case_id, "VERDICT_READY", f"Verdict delivered: {verdict.verdict.value}.", agent="judge"))
        final_report = ReportGenerator.generate_report(
            case=case,
            verdict=verdict,
            cross_examinations=cross_turns,
            reconciliations=reconciled_items,
            sensitivity=sensitivity_output,
        )

        end_time = datetime.now(timezone.utc)
        duration = (end_time - start_time).total_seconds()

        return CourtExecutionResult(
            case_id=case_id,
            state=CaseState.VERDICT_READY,
            verdict=verdict,
            report=final_report,
            graph_data=graph.to_data().model_dump(),
            findings=all_findings,
            arguments=pros_args + def_args,
            cross_examinations=cross_turns,
            events=events,
            duration_seconds=duration,
        )
