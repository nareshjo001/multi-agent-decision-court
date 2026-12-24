"""Plan and execute a single confirmed technical review. Only verified local checks may carry over."""
import asyncio
from time import perf_counter
from datetime import datetime, timezone
import re

from app.agents.assumption_auditor import AssumptionAuditorAgent
from app.agents.case_analyst import CaseAnalystAgent
from app.agents.evidence_investigator import EvidenceInvestigatorAgent
from app.agents.judge import JudgeAgent
from app.agents.logic_analyst import LogicAnalystAgent
from app.agents.requirement_validator import RequirementValidatorAgent
from app.agents.sensitivity_engine import SensitivityEngine
from app.agents.theory_analyst import TheoryAnalystAgent
from app.config import settings
from app.memory.memory_manager import CaseMemory
from app.orchestration.disputes import debate, priorities
from app.orchestration import focused
from app.agents.alternative_generator import AlternativeGeneratorAgent
from app.agents.risk_analyst import RiskAnalystAgent
from app.schemas.entities import AgentFinding, Theory, generate_id
from app.schemas.enums import CaseState
from app.services.call_budget import BudgetError, TaskProvider
from app.services.report_generator import ReportGenerator


class ReviewPlan:
    def __init__(self, review, provider, budget):
        self.review, self.provider, self.budget = review, provider, budget
        case = review.case.model_copy(update={"evidence": list(review.sources.values())})
        self.case = case
        self.mode = case.review_mode
        self.focused = self.mode == "challenge" and case.challenge is not None
        self.limit = asyncio.Semaphore(settings.MAX_PARALLEL_CHECKS)
        self.memory = CaseMemory(case_id=case.case_id, metadata={"run_id": review.run_id, "version": case.version})
        self.tasks = {}
        self.targets = sorted([*review.claims, *review.reqs])
        self.profile = RiskAnalystAgent.exposure(case)
        self.court = review.court
        self.court.update(route=self.mode, tasks=self.tasks, options=[], disputes=[], suggestions=[], critical_gaps=[],
                          opinions=[], open_assumptions=[a["statement"] for a in review.obligations if a["blocking"]],
                          complexity_reason=case.complexity_reason, priority=case.comparison_priority,
                          material=bool(case.complexity_reason or case.risks or case.alternatives or
                                        (self.profile and re.search(
                                            r"\b(adopt|add|introduce|upgrade|replace|migrate|deploy|split|move|persist|build|new)\b",
                                            case.proposed_decision, re.I))))
        if self.mode in ("verified", "challenge"):
            self.court.update(routing_version="focused-v1", challenge_targets=focused.targets(case, review.obligations))
        ids = [*self.targets, *(a.assumption_id for a in case.assumptions),
               *(a.alt_id for a in case.alternatives), *(e.evidence_id for e in case.evidence)]
        if (len(ids) != len(set(ids)) or len(review.claims) != len(case.claims)
                or len(review.reqs) != len(case.requirements + case.constraints)
                or any(not review.graph.get_node(k) for k in ids)):
            review.errors.append("Duplicate or missing graph target. Check this input version.")
        names = [a.title.strip().casefold() for a in case.alternatives]
        if len(set(names)) != len(names) or set(names) & {"current", "proposal"}:
            review.errors.append("Use distinct option names. Current and Proposal are reserved.")
        self.add("case_analyst", self.targets, "Check the confirmed objective and claims.")
        self.add("decomposer", review.claims, "Confirmed claims already have stable IDs.", skip=True)
        self.add("evidence_investigator", review.claims, "Verify each claim against selected passages.",
                 ["case_analyst"])
        self.add("requirement_validator", review.reqs, "Check every limit, including distant constraints.",
                 ["case_analyst"])

    def add(self, role, targets, reason, needs=(), *, optional=False, skip=False):
        self.tasks[role] = dict(targets=sorted(set(targets)) or [self.review.proposal],
                                requires=list(needs), required=not (optional or skip), reason=reason,
                                status="skipped" if skip else "planned", version=self.case.version,
                                effect="No opinion used." if skip else "")

    def client(self, role, sources=()):
        return TaskProvider(self.provider, self.budget, self.case, role, self.tasks[role]["targets"], sources)

    def note(self, role, target, reason, status="REVIEWED", ids=()):
        self.memory.findings.append(AgentFinding(
            case_id=self.case.case_id, task_id=generate_id("TASK"), agent=role, target_id=target,
            reason=reason, confidence=0, status=status, evidence_ids=sorted(set(ids)),
            requires_followup=status in {"UNVERIFIED", "UNRESOLVED"},
            metadata={"run_id": self.review.run_id, "version": self.case.version}))

    def fail(self, role, exc):
        task = self.tasks[role]
        message = f"{role} timed out" if isinstance(exc, TimeoutError) else f"{role} failed"
        task.update(status="failed", effect=message + ". No result used.")
        if task["required"]:
            self.review.errors.append(str(exc) if isinstance(exc, BudgetError) else message)
        else:
            task["effect"] += (" Budget limit." if isinstance(exc, BudgetError) else "")
            task["effect"] += " Optional advice unavailable. Verified checks remain unchanged."

    def finish(self):
        from app.orchestration.court_orchestrator import IncompleteCourt
        if self.review.errors:
            for task in self.tasks.values():
                if task["status"] in ("planned", "running"):
                    task.update(status="blocked", effect="Required work did not finish.")
            raise IncompleteCourt(self.review.errors[0], self.memory.findings, self.review)

    async def run(self, role, action, *, local=False):
        task = self.tasks[role]
        if task["status"] == "skipped":
            return None
        if any(self.tasks[dep]["status"] != "complete" for dep in task["requires"]):
            task.update(status="blocked", effect="Prerequisite unavailable.")
            if task["required"]:
                self.review.errors.append(role + " missing a prerequisite.")
            return None
        async with self.limit:
            task["status"] = "running"
            started = perf_counter()
            self.progress("ROLE", "Started " + role.replace("_", " "), role)
            try:
                result = (await asyncio.wait_for(action(), settings.LLM_TIMEOUT_SECONDS)
                          if local else await action())
                task["status"] = "complete"
                return result
            except Exception as exc:
                self.fail(role, exc)
                return None
            finally:
                task["elapsed_ms"] = round((perf_counter() - started) * 1000, 2)
                self.progress("ROLE", role.replace("_", " ") + " · " + task["status"], role)

    async def verify(self):
        review = self.review
        jobs = {
            "evidence_investigator": EvidenceInvestigatorAgent(
                self.client("evidence_investigator"), review).investigate_claims,
            "requirement_validator": RequirementValidatorAgent(
                self.client("requirement_validator"), review).validate_requirements,
        }
        async def verify_role(role, action):
            task = self.tasks[role]
            reused = set(task["targets"]) & review.cached.keys()
            if reused:
                task["effect"] = "Reused verified checks for " + ", ".join(sorted(reused))
                if reused == set(task["targets"]):
                    task["status"] = "complete"
                    return None
            return await self.run(role, lambda: action(self.case.model_copy(deep=True)), local=True)

        results = await asyncio.gather(*(verify_role(role, fn) for role, fn in jobs.items()))
        for role, result in zip(jobs, results):
            before = len(review.errors)
            try:
                review.merge(result[0] if result else [], claims=role == "evidence_investigator")
            except (ValueError, TypeError, IndexError, KeyError, AttributeError) as exc:
                self.fail(role, exc)
            if len(review.errors) > before and self.tasks[role]["status"] == "complete":
                self.tasks[role].update(status="failed", effect="A citation or target failed verification.")
        self.memory.findings.extend(review.findings)
        self.finish()
        review.rows.sort(key=lambda r: r["target_id"])
        review.findings.sort(key=lambda f: f.target_id)
        if [r["target_id"] for r in review.rows] != self.targets:
            review.errors.append("Target coverage is incomplete.")
        self.finish()

    def plan_specialists(self):
        case, review = self.case, self.review
        prerequisites = ["evidence_investigator", "requirement_validator"]
        self.court["material"] |= any(r["conflict"] or (r["hard"] and r["status"] == "UNSATISFIED")
                                      for r in review.rows)
        causal = [c.claim_id for c in case.claims if re.search(
            r"\b(because|therefore|causes?|guarantees?|improves?|faster|reduces?|scales?|always)\b", c.statement, re.I)]
        scaling = [c for c in case.claims if re.search(
            r"\b(linear(?:ly)?|scalability|scal(?:e|es|ing)|amdahl|little's law|consensus)\b", c.statement, re.I)]
        theories = list(case.theories) + [Theory(theory_id="T-" + c.claim_id, name=c.statement) for c in scaling]
        self.theory_case = case.model_copy(update={"theories": theories})
        for role, targets, why, skip in [
                ("assumption_auditor", [a.assumption_id for a in case.assumptions] + causal,
                 "Check stated or implicit dependencies.", "No assumption or causal premise supplied."),
                ("logic_analyst", causal, "Check whether claimed causes follow from the observations.",
                 "No explicit causal inference."),
                ("theory_analyst", [t.theory_id for t in theories], "Review stated scaling preconditions.",
                 "No explicit theory or scaling assertion.")]:
            self.add(role, targets, why if targets else skip, prerequisites, skip=not targets, optional=True)
        self.add("risk_analyst", self.targets, "Identify maintenance, failure and reversal risks.", prerequisites)
        self.add("alternative_generator", self.targets + [a.alt_id for a in case.alternatives],
                 "Compare baseline, least change and proposal using measured effort.", prerequisites)
        self.contested = priorities(review)
        if self.mode not in {"verified", "challenge", "targeted", "full"}:
            # Focused specialist routes retain their existing trigger and call scope.
            self.contested = [row for row in self.contested if row["conflict"] or row["gaps"]
                              or row["status"] in ("UNSATISFIED", "CONTRADICTED")]
        ids = [r["target_id"] for r in self.contested]
        previous = ["risk_analyst", "alternative_generator"]
        for role, reason in [
                ("prosecution", "Challenge adverse readings and added operational risk."),
                ("defense", "Answer from verified supporting readings and concede gaps."),
                ("reconciliation", "Compare source scope and retain unresolved disagreement."),
                ("cross_examiner", "Examine consequential conflicts first. Stop without new evidence.")]:
            self.add(role, ids, reason if ids else "No material risk or contested reading.", previous, skip=not ids)
            previous = [role]
        self.add("policy", self.targets + [review.proposal], "Apply verified checks and comparison rules.",
                 prerequisites + ["risk_analyst", "alternative_generator"] + (previous if ids else []))
        self.add("judge", self.targets + [review.proposal], "Optional second reading of the checked facts.",
                 prerequisites, optional=True)
        self.add("sensitivity", ids, "Suggest follow-up tests only." if ids else "No disputed condition to vary.",
                 ["policy"], optional=True, skip=not ids)
        # Explicit allow-list. Unknown or historical modes never enable a model.
        roles = ("assumption_auditor", "logic_analyst", "theory_analyst", "sensitivity", "judge")
        critique = "theory_analyst" if theories else "logic_analyst"
        enabled = {"assumptions": ("assumption_auditor",), "critique": (critique,),
                   "targeted": roles[:-1], "full": roles}.get(self.mode, ())
        if self.focused:
            request = case.challenge
            chosen = focused.ROLES[request.kind]
            eligible = any(t["id"] == request.target_id and t["kind"] == request.kind
                           for t in self.court["challenge_targets"])
            enabled = (chosen,) if eligible else ()
            self.add(chosen, [request.target_id], "One selected target after local verification.",
                     ["policy"], skip=not eligible, optional=True)
        for role in roles:
            task = self.tasks[role]
            if task["status"] == "planned" and role not in enabled:
                task.update(status="skipped", reason="Optional advice disabled for this route.",
                            effect="Verified local checks retained.")

    async def opinions(self):
        jobs = {
            "assumption_auditor": (AssumptionAuditorAgent, "audit_assumptions", self.case),
            "logic_analyst": (LogicAnalystAgent, "analyze_logic", self.case),
            "theory_analyst": (TheoryAnalystAgent, "analyze_theories", self.theory_case),
        }

        async def collect(role, cls, method, case):
            client = self.client(role)
            agent = cls(client)
            _, findings = await getattr(agent, method)(case.model_copy(deep=True))
            return self.memory.check_opinions(role, findings, self.tasks[role]["targets"],
                                              self.review.claims, self.review.proposal, case.proposed_decision)

        batches = [] if self.focused else await asyncio.gather(*(
            self.run(role, lambda r=role: collect(r, *jobs[r])) for role in jobs))
        seen = set()
        for role, batch in zip(jobs, batches):
            for target, text in batch or []:
                signature = (target, " ".join(text.casefold().split()))
                if signature in seen:
                    continue
                seen.add(signature)
                self.court["opinions"].append(dict(role=role, target=target, status="UNVERIFIED", text=text))
                self.note(role, target, text, "UNVERIFIED")
        for item in self.review.obligations:
            if item["blocking"] and item["status"] != "proposal-only":
                self.court["critical_gaps"].append("Verify the decision dependency: " + item["statement"])

    async def execute(self, emit):
        from app.orchestration.court_orchestrator import CourtExecutionResult
        start = datetime.now(timezone.utc)
        case, review, memory = self.case, self.review, self.memory
        events = []

        def event(phase, message, agent=None):
            roles = {k: t["status"] for k, t in self.tasks.items()}
            events.append(emit(case.case_id, phase, message, agent=agent, data={"roles": roles}))

        self.progress = event

        event("SUBMITTED", "Reviewing the confirmed decision.")
        self.finish()
        self.tasks["case_analyst"]["status"] = "running"
        event("ANALYZING", "Reusing the confirmed objective, proposal and claims.", "case_analyst")
        # A startup exception before tasks begin remains a failed start, distinct from missing evidence.
        analysis, _ = await CaseAnalystAgent(self.client("case_analyst")).analyze(case.model_copy(deep=True))
        expected = [(c.claim_id, c.statement) for c in case.claims]
        if (analysis.objective != case.problem or analysis.scope != case.proposed_decision or
                [(c.get("id"), c.get("statement")) for c in analysis.atomic_claims] != expected):
            self.fail("case_analyst", ValueError())
        else:
            self.tasks["case_analyst"]["status"] = "complete"
            self.note("case_analyst", case.case_id, f"Reused {len(expected)} confirmed claims.")
        self.finish()
        event("INVESTIGATING", f"Checking {len(review.claims)} claims and {len(review.reqs)} requirements.")
        await self.verify()
        self.plan_specialists()
        event("PLANNED", "Selected roles from the verified checks.")
        await self.opinions()
        for role in ("alternative_generator", "risk_analyst"):
            self.tasks[role]["status"] = "running"
        event("COMPARING", "Comparing operating effort and risks.")
        try:
            options = AlternativeGeneratorAgent.compare_options(review, self.profile)
            self.court["options"] = options
            for item in options:
                self.note("alternative_generator", review.proposal, item["title"] + " — " + item["test"],
                          ids=item["evidence_ids"])
            self.note("risk_analyst", review.proposal, options[-1]["failure"])
            for role in ("alternative_generator", "risk_analyst"):
                self.tasks[role]["status"] = "complete"
        except Exception as exc:
            self.fail("alternative_generator", exc)
        self.finish()
        reconciled = []
        if self.contested:
            event("DEBATING", f"Checking {len(self.contested)} material issues against the recorded evidence.")
            reconciled = debate(review, self.contested, memory, self.fail, event)
            self.finish()
            for role in ("prosecution", "defense", "reconciliation", "cross_examiner"):
                self.tasks[role]["status"] = "complete"
            event("RECONCILING", "Compared source scope and retained outstanding disagreements.", "reconciliation")
            for issue in self.court["disputes"]:
                self.note("reconciliation", issue["target_id"], issue["reconciliation"]["resolution_rationale"],
                          status=issue["reconciliation"]["status"],
                          ids=issue["objection_sources"] + issue["response_sources"])
        self.finish()

        event("JUDGING", "Checking feasibility and justification separately.", "policy")
        result = None
        if self.tasks["judge"]["status"] == "planned":
            material = review.selected_evidence()
            client = self.client("judge", material)
            client.header["comparison"] = self.court["options"]
            client.header["assumptions_to_verify"] = self.court["open_assumptions"]
            client.header["advisory_only"] = self.court["opinions"]
            # Structure or prose may explain a gap. Label it separately from verified citations.
            cited = {eid for f in review.findings for eid in f.evidence_ids}
            client.header["unverified_excerpts"] = [
                {"id": e.evidence_id, "content": e.content} for e in material if e.evidence_id not in cited]
            judge = JudgeAgent(client)
            pro = [a for a in memory.arguments if a.side == "PROSECUTION"]
            defense = [a for a in memory.arguments if a.side == "DEFENSE"]
            result = await self.run("judge", lambda: judge.adjudicate(
                case=case.model_copy(deep=True), findings=[f.model_copy(deep=True) for f in review.findings],
                prosecution_arguments=pro, defense_arguments=defense,
                cross_examinations=memory.cross_examinations, reconciliations=reconciled))
        from app.schemas.court import Verdict
        if not (result and isinstance(result[0], Verdict) and result[0].case_id == case.case_id):
            if self.tasks["judge"]["status"] == "complete":
                self.fail("judge", ValueError())
            verdict = Verdict(case_id=case.case_id)
        else:
            # Do not leak a judge's other generated fields into the verified record.
            draft = result[0]
            verdict = Verdict(case_id=case.case_id, verdict=draft.verdict)
        # Only the local policy can produce the published outcome.
        self.tasks["policy"]["status"] = "running"
        review.decide(verdict)
        self.tasks["policy"]["status"] = "complete"
        if self.focused:
            await focused.challenge(self, verdict)
        if self.tasks["judge"]["status"] != "complete":
            verdict.review["proposed_verdict"] = None
        self.note("policy", "REC-" + review.run_id, verdict.summary_verdict_rationale, verdict.verdict.value)
        if self.tasks["sensitivity"]["status"] == "planned":
            event("SENSITIVITY", "Suggesting follow-up questions. No changed inputs were tested.", "sensitivity")
            engine = SensitivityEngine(self.client("sensitivity"))
            suggested = await self.run("sensitivity", lambda: engine.run_sensitivity_analysis(
                case.model_copy(deep=True), verdict.model_copy(deep=True)))
            if suggested:
                self.court["suggestions"] = list(dict.fromkeys(s.condition_tested for s in suggested[0].scenarios))
        self.finish()
        from app.decision_graph.incremental_engine import finish
        for role, task in self.tasks.items():
            calls = [c for c in review.calls if c["role"] == role]
            task.update(calls=len(calls), input_estimate=sum(c["input_estimate"] for c in calls),
                        verified_sources=sorted({eid for f in memory.findings if f.agent == role
                                                 for eid in f.evidence_ids}))
        finish(review, verdict.review)
        verdict.review.update(review.state())
        review.record_recommendation(verdict.review)
        report = ReportGenerator.generate_report(case=case, verdict=verdict)
        event("VERDICT_READY", f"Verdict delivered: {verdict.verdict.value}.", "policy")
        return CourtExecutionResult(
            case_id=case.case_id, state=CaseState.VERDICT_READY, verdict=verdict, report=report,
            graph_data=review.graph.to_data().model_dump(), findings=memory.findings,
            arguments=memory.arguments, cross_examinations=memory.cross_examinations, events=events,
            duration_seconds=(datetime.now(timezone.utc) - start).total_seconds())
