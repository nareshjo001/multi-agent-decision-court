"""Per-run graph selection, verification and ordered recommendation rules."""
from decimal import Decimal

from app.decision_graph.checks import Check, assess, normalize_limit, quantity, LIMIT, support_scope
from app.intake import informational
from app.decision_graph.obligations import resolve
from app.decision_graph.graph_engine import DecisionGraph
from app.decision_graph.context import ContextSelector
from app.schemas.entities import AgentFinding
from app.schemas.enums import (
    ClaimSupportStatus, DecisionCorrectnessStatus, DecisionJustificationStatus,
    EdgeType, NodeType, RequirementStatus, VerdictStatus,
)


class GraphReview:
    def __init__(self, case, run_id, graph: DecisionGraph):
        self.case = case
        self.run_id = run_id
        self.graph = graph
        self.claims = {c.claim_id: c for c in case.claims}
        self.reqs = {r.req_id: r for r in case.requirements + case.constraints}
        # Keep a private validation copy, independent of the agents' working views.
        self.sources = {e.evidence_id: e.model_copy(deep=True) for e in case.evidence
                        if not case.confirmed or e.evidence_id in case.included_evidence_ids}
        self.proposal = "DEC-" + case.case_id
        self.selection = {key: graph.selection(key) for key in [*self.claims, self.proposal]}
        self.rows = []
        self.errors = []
        for claim in case.claims:
            if set(claim.source_evidence_ids) - set(self.selection[claim.claim_id]["evidence_ids"]):
                self.errors.append(f"Unresolved source for {claim.claim_id}. Confirm the selected excerpts.")
        self.findings = []
        self.calls = []
        self.obligations = resolve(case)
        self.court = {}
        self.cached = {}
        self.packets = {}
        if case.confirmed:
            selector = ContextSelector(case, graph, self.sources)
            for key, target in {**self.claims, **self.reqs}.items():
                record, batches = selector.select(target)
                self.selection[key] = record
                self.packets[key] = batches
                self.errors.extend(record["gaps"])

    def selected_evidence(self):
        if not self.packets:
            return [] if self.case.confirmed else list(self.sources.values())
        unique = {}
        for batches in self.packets.values():
            for batch in batches:
                for e in batch:
                    unique.setdefault((e.evidence_id, e.metadata.get("line_start"), e.content), e)
        return list(unique.values())

    def assessments(self, claims):
        # Independently rechecked against the full selected union in merge().
        results = []
        for target, pool in self.inputs(claims):
            key = target.claim_id if claims else target.req_id
            # Reconcile qualifiers across all selected batches before accepting any fact.
            # The local verifier has no provider token limit.
            results.append(assess(self.case, self.run_id, target, pool))
        return results

    def inputs(self, claims, *, validation=False):
        """Read only the proposal's requirement IDs and the current target's candidate edges."""
        def material(key):
            pool = ([e for batch in self.packets[key] for e in batch] if key in self.packets
                    else [self.sources[i] for i in self.selection[key]["evidence_ids"]])
            return pool if validation else [item.model_copy(deep=True) for item in pool]

        if claims:
            for key, target in self.claims.items():
                if key not in self.cached:
                    yield target.model_copy(deep=True), material(key)
        else:
            selected = self.selection[self.proposal]
            ids = set(selected["requirement_ids"]) | set(selected["hard_ids"])
            for key, req in self.reqs.items():
                if key in ids and key not in self.cached:
                    yield req.model_copy(deep=True), material(key if key in self.packets else self.proposal)

    def merge(self, checks, claims):
        # Recompute from the frozen source rather than trusting an agent's conclusion.
        # The full check includes scope, location, quote, rationale and both polarities.
        expected = {c.target_id: c for c in (
            assess(self.case, self.run_id, t, evidence) for t, evidence in self.inputs(claims, validation=True))}
        targets = self.claims if claims else self.reqs
        received = {}
        for check in checks or []:
            if not isinstance(check, Check) or check.target_id not in expected:
                self.errors.append("Unrecognized or out-of-scope assessment.")
                continue
            if check.target_id in received:
                self.errors.append("Duplicate assessment for " + check.target_id)
                received[check.target_id] = None
            else:
                received[check.target_id] = check
        for key in targets.keys() & self.cached.keys():
            expected[key] = received[key] = self.cached[key]
        for key, target in targets.items():
            check = received.get(key)
            if key in expected:
                expected[key].gaps = list(dict.fromkeys(expected[key].gaps))
            if isinstance(check, Check):
                check.gaps = list(dict.fromkeys(check.gaps))
            if check is None or check != expected.get(key):
                self.errors.append(f"Missing or invalid citation or assessment for {key}.")
                continue
            positive = [c for c in check.citations if c.relation in ("SUPPORTS", "SATISFIES")]
            negative = [c for c in check.citations if c.relation in ("CONTRADICTS", "VIOLATES")]
            conflict = bool(positive and negative)
            hard = not claims and (target.is_critical or target.is_constraint or target in self.case.constraints)
            if claims:
                target.supporting_evidence_ids = [c.evidence_id for c in positive]
                target.contradicting_evidence_ids = [c.evidence_id for c in negative]
                target.status = (ClaimSupportStatus.UNKNOWN if conflict or not (positive or negative)
                                 else ClaimSupportStatus.SUPPORTED if positive else ClaimSupportStatus.CONTRADICTED)
            else:
                target.status = (RequirementStatus.UNSATISFIED if negative else
                                 RequirementStatus.SATISFIED if positive else RequirementStatus.UNKNOWN)
                for note in check.context:
                    if note.get("purpose") == "judgment" and note["option"] == "Proposal":
                        if note["stance"] == "supports":
                            target.status = RequirementStatus.SATISFIED
                        elif note["stance"] == "opposes":
                            target.status = RequirementStatus.UNSATISFIED
                target.supporting_factors = [c.reason for c in positive]
                target.violating_factors = [c.reason for c in negative]
                if positive or negative:
                    self.graph.add_edge(self.proposal, key, EdgeType.VIOLATES if negative else EdgeType.SATISFIES)
            if conflict:
                check.gaps.append("Conflicting readings. Repeat the measurement under identical conditions.")
            status = target.status.value
            label = target.statement if claims else target.description
            # Repeated wording can describe one test twice. Preserve every citation and its graph edge.
            scope_keys = ("workload", "environment", "time_window", "methodology", "observed_at", "definition")
            facts = [reason for reason, _ in dict.fromkeys(
                (c.reason, tuple(c.location.get(k) for k in scope_keys)) for c in negative + positive)]
            facts.extend(n["reason"] for n in check.context if n.get("purpose") == "judgment")
            reason = " ".join(facts + check.gaps)
            row = dict(check.model_dump(mode="json"), label=label, status=status, hard=hard,
                       kind="claim" if claims else "requirement", conflict=conflict, reason=reason)
            # Scope lines explain uncertainty. Never count them as observations or proof.
            excluded = any(n.get("purpose") == "excluded" and n["option"] == "Proposal"
                           and n["location"].get("workload") != self.case.workload for n in check.context)
            for note in self.selection.get(key, {}).get("scope_context", []):
                if note["purpose"] == "sample" and not excluded:
                    continue
                if note.get("assumption_id") and not any(
                        a["assumption_id"] == note["assumption_id"] and a["blocking"] for a in self.obligations):
                    continue
                if note not in row["context"]:
                    row["context"].append(note)
            self.rows.append(row)
            self.graph.record(key, status, reason, conflict=conflict)
            finding_id = f"F-{self.run_id}-{key}"
            self.graph.add_node(finding_id, reason, NodeType.FINDING, {"status": status})
            self.graph.add_edge(finding_id, key, EdgeType.INFORMS)
            for note in row["context"]:
                if note.get("assumption_id"):
                    self.graph.add_edge(finding_id, note["assumption_id"], EdgeType.DEPENDS_ON)
                self.graph.add_edge(finding_id, note["evidence_id"], EdgeType.DERIVED_FROM, properties=note)
            for ref in check.citations:
                attrs = ref.model_dump(mode="json")
                relation = EdgeType.DERIVED_FROM if ref.relation == "COMPARISON" else EdgeType(ref.relation)
                self.graph.add_edge(ref.evidence_id, key, relation, properties=attrs)
                self.graph.add_edge(finding_id, ref.evidence_id, EdgeType.DERIVED_FROM)
            self.findings.append(AgentFinding(
                task_id=finding_id, case_id=self.case.case_id, target_id=key, status=status,
                reason=f"{label}. {reason}", confidence=0,
                agent="evidence_investigator" if claims else "requirement_validator",
                evidence_ids=list(dict.fromkeys(c.evidence_id for c in check.citations)),
                requires_followup=status not in ("SATISFIED", "SUPPORTED"),
                metadata={"run_id": self.run_id, "version": self.case.version, "verified_check": row},
            ))

    def state(self):
        return {"case_id": self.case.case_id, "version": self.case.version, "run_id": self.run_id,
                "obligations": self.obligations, "selection": self.selection, "calls": self.calls, "checks": self.rows, "errors": self.errors, **self.court}

    def decide(self, verdict):
        if self.errors:
            raise ValueError("Incomplete review cannot be signed off")
        outcome = recommend(self.case, self.rows, self.obligations)
        if self.court:
            from app.orchestration.options import apply_tradeoffs, explain_local
            apply_tradeoffs(self, outcome)
            explain_local(self, outcome)
            from app.orchestration.investigation import advise
            advise(self, outcome)
        verdict.review = {**self.state(), **outcome, "proposed_verdict": verdict.verdict.value}
        verdict.verdict = VerdictStatus(outcome["outcome"])
        verdict.summary_verdict_rationale = outcome["reason"]
        verdict.critical_decision_drivers = [outcome["objection"]]
        verdict.missing_information = verdict.unresolved_questions = outcome["unknowns"]
        verdict.recommended_next_actions = [outcome["next_check"], outcome["reversal"]]
        verdict.decision_correctness.status = DecisionCorrectnessStatus(outcome["feasibility"])
        verdict.decision_correctness.summary = outcome["feasibility_reason"]
        verdict.decision_justification.status = DecisionJustificationStatus(outcome["justification"])
        verdict.decision_justification.summary = outcome["reason"]
        # Legacy numerical fields are left unscored. The new views use the labelled checks.
        verdict.confidence = verdict.decision_correctness.confidence = verdict.decision_justification.confidence = 0
        verdict.requirements = self.case.requirements + self.case.constraints
        verdict.claims = self.case.claims

    def record_recommendation(self, outcome):
        node = "REC-" + self.run_id
        properties = {k: v for k, v in outcome.items()
                      if k not in {"calls", "selection", "checks"} and k not in self.court}
        self.graph.add_node(node, outcome["label"], NodeType.RECOMMENDATION, properties)
        self.graph.add_edge(node, self.proposal, EdgeType.DERIVED_FROM)
        for finding in self.findings:
            self.graph.add_edge(node, finding.task_id, EdgeType.DEPENDS_ON)


def readings(row, option):
    return [r for r in row["citations"] if r["option"] == option]


def comparable(refs):
    # Different benchmark environments or sampling windows do not establish an improvement.
    if not refs or refs[0]["metric"] in {"cost", "monthly cost", "operational steps"}:
        return True
    fields = ("environment", "time_window", "methodology", "definition")
    return len({tuple(r["location"].get(k) for k in fields) for r in refs}) == 1


def independent_alternative(rows, option):
    """A measured alternative can solve a baseline problem even if the proposal is untested."""
    if option in {"Current", "Proposal"} or all(readings(row, "Proposal") for row in rows):
        return False
    matched, fewer, control_failed = [], False, False
    for row in rows:
        alt, proposal = readings(row, option), readings(row, "Proposal")
        if not alt or not all(c["meets"] for c in alt) or row["conflict"]:
            return False
        metric = alt[0]["metric"]
        if not proposal and "latency" not in metric and metric != "staleness":
            return False
        if proposal and (row["gaps"] or not all(c["meets"] for c in proposal)):
            return False
        if set(row.get("rejected_options", [])) - {"Proposal"}:
            return False
        if metric == "operational steps":
            fewer = max(Decimal(c["value"]) for c in alt) < min(Decimal(c["value"]) for c in proposal)
            if not fewer:
                return False
        elif "latency" in metric or metric == "staleness":
            current = readings(row, "Current")
            matched.extend(alt + current + proposal)
            if row["hard"] and current and all(not c["meets"] for c in current):
                control_failed = True
        elif not comparable(alt + proposal):
            return False
    return (fewer and control_failed and comparable(matched)
            and all(c["location"]["origin"] == "measurement" and
                    all(c["location"].get(k) for k in ("environment", "time_window", "methodology"))
                    for c in matched))


def comparison(rows, option):
    """A simpler option must meet every target and reduce measured operating steps."""
    if any(not readings(row, "Proposal") for row in rows):
        return independent_alternative(rows, option)
    fewer = False
    for row in rows:
        alt, proposed = readings(row, option), readings(row, "Proposal")
        if not alt or not proposed or not all(r["meets"] for r in alt):
            return False
        if not comparable(alt + proposed + readings(row, "Current")):
            return False
        if alt[0]["metric"] == "operational steps":
            if max(Decimal(r["value"]) for r in alt) >= min(Decimal(r["value"]) for r in proposed):
                return False
            fewer = True
        elif row["hard"] and any(not r["meets"] for r in proposed):
            return False
    return fewer


def equivalent_limit(text):
    match = LIMIT.fullmatch(normalize_limit(text))
    if not match or not quantity(match):
        return text.strip().casefold()
    from app.decision_graph.checks import OPS, ALIASES
    op = match["op"].lower()
    return (quantity(match), op if op in OPS else ALIASES.get(op, "<="), support_scope(text),
            text.strip().lower().startswith("quoted "))


def target_limits(goal, units):
    return {equivalent_limit(v) for v in (goal.strip(), goal.strip() + " " + (units or ""))}


def shortlist(rows, names, priority="", *, qualified=False):
    """Partial order on worst observed values, with no weights or name-based tie-break."""
    candidates = [name for name in names if (qualified or comparison(rows, name))
                  and not any(name in r.get("rejected_options", []) for r in rows)]

    def dominates(a, b):
        better = False
        for row in rows:
            left, right = readings(row, a), readings(row, b)
            if not comparable(left + right):
                return False
            match = LIMIT.fullmatch(normalize_limit(row["label"]))
            if not match:
                return False
            direction = -1 if match["op"].lower() in (">", ">=", "≥", "above", "at least") else 1
            score_a = max(Decimal(c["value"]) * direction for c in left)
            score_b = max(Decimal(c["value"]) * direction for c in right)
            if score_a > score_b:
                return False
            better |= score_a < score_b
        return better

    best = [a for a in candidates if not any(dominates(b, a) for b in candidates if a != b)]
    if len(best) > 1 and priority:
        # A confirmed preference may resolve a real trade-off, never a hard limit or missing evidence.
        metrics = [row for row in rows if readings(row, best[0])[0]["metric"].endswith(priority)]
        if metrics and all(comparable([c for name in best for c in readings(row, name)]) for row in metrics):
            values = {}
            for name in best:
                values[name] = []
                for row in metrics:
                    match = LIMIT.fullmatch(normalize_limit(row["label"]))
                    direction = -1 if match["op"].lower() in (">", ">=", "≥", "above", "at least") else 1
                    values[name].append(max(Decimal(c["value"]) * direction for c in readings(row, name)))
            best = [a for a in best if not any(
                all(x <= y for x, y in zip(values[b], values[a])) and values[b] != values[a] for b in best)]
    return best


def recommend(case, rows, obligations=None):
    if obligations is None:
        obligations = resolve(case)
    rows = sorted(rows, key=lambda r: (not r["hard"], not r["conflict"], r["label"].casefold(), r["target_id"]))
    hard_fail = [r for r in rows if r["hard"] and r["status"] == "UNSATISFIED"]
    missing = [r for r in rows if (r["hard"] or r["kind"] == "claim")
               and r["status"] not in ("SUPPORTED", "SATISFIED", "UNSATISFIED")]
    soft = [r for r in rows if not r["hard"] and r["kind"] == "requirement" and r["status"] != "SATISFIED"]
    unknown = [r["label"] + " — " + r["reason"] for r in rows if r["status"] == "UNKNOWN" or r["conflict"]]
    dependencies = list(dict.fromkeys([s for s in case.known_gaps if not informational(s)] +
                                      [a["statement"] for a in obligations if a["blocking"]]))
    unknown.extend(dependencies)
    if not case.claims:
        unknown.append("No decisive claim was identified.")
    target_gap = None
    if case.target_metric:
        goal = case.target_metric.strip().casefold()
        options = target_limits(goal, case.units)
        if not any(equivalent_limit(r["label"]) in options and (r["hard"] or r["kind"] == "claim")
                   for r in rows):
            target_gap = "No matching check for the stated target — " + case.target_metric
            unknown.append(target_gap)
    alternatives = sorted((a.title for a in case.alternatives), key=str.casefold)
    eligible = shortlist([r for r in rows if r["hard"] or r["kind"] == "claim"], ["Current", *alternatives], case.comparison_priority)
    simpler = eligible[0] if len(eligible) == 1 else None
    if simpler in alternatives:
        # The proposal stays blocked. Only a separately measured, passing option may proceed.
        proposal_only = {item["statement"] for item in obligations if item["status"] == "proposal-only"}
        dependencies = [d for d in dependencies if d not in proposal_only or d in case.known_gaps]
    benefit = any((r["kind"] == "claim" or r["hard"]) and readings(r, "Current")
                  and comparable(readings(r, "Current") + readings(r, "Proposal"))
                  and all(not c["meets"] for c in readings(r, "Current")) for r in rows)
    bounded_effort = any(r["status"] in ("SATISFIED", "SUPPORTED")
                         and any(c["metric"] in ("cost", "monthly cost", "operational steps")
                                 for c in readings(r, "Proposal")) for r in rows)
    feasibility = "LIKELY_INVALID" if hard_fail else "UNCERTAIN" if missing or not case.claims or target_gap else "LIKELY_VALID"
    feasible_reason = ("A hard limit is breached." if hard_fail else
                       "A decisive check is unresolved." if feasibility == "UNCERTAIN" else
                       "The measured proposal meets the checked hard limits and claims.")
    objection = "The added operational work may not be warranted."
    reversal = "Reopen if a comparable test misses the target or breaches a hard limit."
    if hard_fail:
        status, label, justification = "NOT_JUSTIFIED", "Not justified as submitted", "UNJUSTIFIED"
        blocker = hard_fail[0]
        objection = reason = blocker["label"] + " — " + blocker["reason"]
        action = "Change the design or choose an option that meets " + blocker["label"] + "."
        reversal = "Reconsider after a comparable retest meets every hard limit."
    elif len(eligible) > 1:
        status, label, justification = "INSUFFICIENT_EVIDENCE", "Comparison unresolved", "INSUFFICIENT"
        objection = reason = "No unique winner among " + ", ".join(eligible) + "."
        unknown.append(reason)
        action = "Confirm a priority in the draft, set a distinguishing limit or measure an additional criterion."
        reversal = "Recheck when one eligible option has a demonstrated advantage."
    elif (missing and not simpler) or not case.claims or dependencies or target_gap:
        status, label, justification = "INSUFFICIENT_EVIDENCE", "Insufficient evidence", "INSUFFICIENT"
        # Prioritize an unresolved measured target over incidental generated ID ordering.
        latency = next((r for r in missing if r["hard"] and "latency" in r["label"].casefold()), None)
        primary = latency or (missing[0] if missing else None)
        reason = (primary["label"] + " — " + primary["reason"]) if primary else unknown[-1]
        action = "Verify " + (primary["label"] if primary else unknown[-1]) + " with a linked, comparable result."
        if not primary and (target_gap or not case.claims):
            action = ("Add a measurable claim in Review draft, then attach a measurement at "
                      + (case.workload or "the intended workload") + " for "
                      + (case.target_metric or case.proposed_decision) + ".")
        if primary:
            question = next((g for g in primary["gaps"] if "?" in g), None)
            if question:
                action = question
        if latency:
            for option in alternatives:
                misses = [c["reason"] for c in readings(latency, option) if not c["meets"]]
                if misses:
                    reason += " " + " ".join(misses)
            load = case.workload or "the target workload"
            action = f"Run a matched test of the proposal at {load} against {latency['label']}."
        objection = reason
        if any("staleness" in r["label"].casefold() for r in missing):
            action += " Document the freshness design and measure staleness on the same workload."
        reversal = "Reassess after the decisive gaps and conflicting readings are resolved."
    elif simpler and (simpler == "Current" or benefit):
        status, label, justification = "SIMPLER_ALTERNATIVE", "Simpler alternative available", "PARTIAL"
        objection = reason = simpler + " meets the same targets with fewer measured operational steps."
        if case.comparison_priority:
            reason += " Confirmed priority — " + case.comparison_priority + "."
        if missing:
            reason += " The proposal still needs comparable measurements."
        action = "Reproduce the comparison for " + simpler + " on the target workload."
        reversal = "Reopen the comparison if the simpler option misses a target or loses its effort advantage."
    elif not benefit:
        status, label, justification = "INSUFFICIENT_EVIDENCE", "Insufficient evidence", "INSUFFICIENT"
        reason = "No comparable baseline shows that the change is needed."
        unknown.append(reason)
        action = "Measure the current system against the same claim and workload."
        reversal = "Reconsider when the current system misses a target that the proposal meets."
    elif not bounded_effort:
        status, label, justification = "INSUFFICIENT_EVIDENCE", "Insufficient evidence", "INSUFFICIENT"
        reason = "The added cost or operational effort has no demonstrated bound."
        unknown.append(reason)
        action = "Set and check a cost or operational step limit."
        reversal = "Reconsider when measured effort is within the agreed limit."
    elif soft:
        status, label, justification = "CONDITIONALLY_JUSTIFIED", "Conditionally justified", "PARTIAL"
        objection = "Non-blocking condition — " + soft[0]["label"]
        reason = "Core checks pass. " + objection
        action = "Assign a reviewer to verify " + soft[0]["label"] + " before rollout."
    else:
        status, label, justification = "JUSTIFIED", "Justified", "SOUND"
        reason = "The current system misses a measured goal. The proposal meets all checked targets and hard limits within the measured cost or effort budget."
        action = "Repeat the comparison under peak load and monitor the hard limits."
    if status == "INSUFFICIENT_EVIDENCE" and dependencies and not missing:
        objection = reason = "Unverified dependency — " + dependencies[0]
        action = "Link current evidence covering the full dependency or document a change of scope."
        feasibility = "UNCERTAIN"
        feasible_reason = reason
    return dict(outcome=status, label=label, reason=reason, feasibility=feasibility,
                feasibility_reason=feasible_reason, justification=justification, unknowns=unknown,
                shortlist=eligible, selected_option=simpler if status == "SIMPLER_ALTERNATIVE" else None,
                selected_option_id=(next((a.alt_id for a in case.alternatives if a.title == simpler), simpler)
                                    if status == "SIMPLER_ALTERNATIVE" else None),
                alternatives=alternatives, objection=objection, next_check=action, reversal=reversal,
                consequences="Adoption adds responsibility for operating and monitoring the proposed change.")
