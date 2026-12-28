"""
Incremental Re-evaluation Engine.
Implements Module 34 (Incremental Re-evaluation) and Module 35 (Versioning).
Identifies downstream impacted nodes when evidence/assumptions change to avoid redundant agent executions.
"""

import hashlib
import json
from collections import defaultdict
from typing import Any, Dict, List, Set

from app.config import settings
from app.decision_graph.checks import Check, LIMIT, normalize_limit, quantity, scoped_metric

from app.schemas.enums import NodeType
from app.decision_graph.graph_engine import DecisionGraph


class InvalidationPlan:
    def __init__(
        self,
        changed_node_ids: List[str],
        affected_node_ids: List[str],
        affected_agent_types: List[str],
    ):
        self.changed_node_ids = changed_node_ids
        self.affected_node_ids = affected_node_ids
        self.affected_agent_types = affected_agent_types

    def to_dict(self) -> Dict[str, Any]:
        return {
            "changed_node_ids": self.changed_node_ids,
            "affected_node_ids": self.affected_node_ids,
            "affected_agent_types": self.affected_agent_types,
        }


def downstream(changed, *graphs):
    """Walk the union so removing an edge cannot hide a dependency."""
    seen = set(changed)
    pending = list(seen)
    while pending:
        key = pending.pop()
        for graph in graphs:
            for target in graph.get(key, ()):
                if target not in seen:
                    pending.append(target)
                    seen.add(target)
    return seen


def find_downstream_affected_nodes(graph: DecisionGraph, changed_node_ids: List[str]) -> Set[str]:
    edges = defaultdict(list)
    for edge in graph.get_edges():
        src, dst = edge.source, edge.target
        if edge.relation.value in {"DEPENDS_ON", "REQUIRES", "DERIVED_FROM", "CAUSED_BY"}:
            src, dst = dst, src
        edges[src].append(dst)
    return downstream(changed_node_ids, edges)


# Bump these when the deterministic rules or prompt templates change.
POLICY_VERSION = "confirmed-observations-8"
PROMPT_VERSION = "technical-review-2"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def dependencies(review, provider):
    from app.agents.judge import JUDGE_SYSTEM_PROMPT

    case = review.case
    from datetime import date
    rules = dict(route=case.review_mode, routing="focused-v1" if case.review_mode in ("verified", "challenge") else "research",
                 challenge=digest(case.challenge.model_dump()) if case.challenge else None, review_date=date.today().isoformat(), selection="qualified-lines-3", policy=POLICY_VERSION, prompt=PROMPT_VERSION, judge=digest(JUDGE_SYSTEM_PROMPT),
                 provider=case.provider_scope, model=provider.model_name,
                 timeout=settings.LLM_TIMEOUT_SECONDS, temperature=settings.TEMPERATURE,
                 retries=settings.LLM_MAX_RETRIES, token_limit=settings.LLM_RUN_TOKEN_LIMIT,
                 cost_limit=settings.LLM_RUN_COST_LIMIT_USD,
                 context=settings.LLM_CONTEXT_TOKENS, output=settings.LLM_OUTPUT_TOKENS,
                 objective=digest([case.problem, case.proposed_decision, case.current_system]))
    inputs = {}
    edges = defaultdict(list)
    covered = set(review.sources) == set(case.included_evidence_ids)
    for key, source in review.sources.items():
        meta = source.metadata
        covered &= all(meta.get(k) for k in ("source_id", "snapshot", "path", "line_start", "line_end"))
        if covered:
            covered = meta["line_end"] - meta["line_start"] + 1 >= len(source.content.splitlines())
        inputs[key] = dict(snapshot=meta.get("snapshot"), revision=meta.get("revision"),
                           fingerprint=digest([source.content, meta]))
    inputs["workload"] = case.workload
    inputs["preferences"] = digest([case.comparison_priority, case.complexity_reason, case.known_gaps])
    edges["preferences"].append("comparisons")
    inputs["options"] = sorted([a.alt_id, a.title] for a in case.alternatives)
    targets = {**review.claims, **review.reqs}
    for item, record in zip(case.assumptions, review.obligations):
        key = item.assumption_id
        inputs[key] = digest([item.model_dump(mode="json"), record["status"], record["citation"]])
        if ref := record["citation"]:
            edges[ref["evidence_id"]].append(key)
        if set(item.dependent_claim_ids) - targets.keys():
            covered = False
        edges[key].extend(item.dependent_claim_ids or targets.keys())
        edges[key].append("policy")
    for key, target in targets.items():
        selection = review.selection[key]
        if selection["gaps"] or any(e["reason"] == "context budget" for e in selection["excluded"]):
            covered = False
        # Scores can drift with corpus size. The ordered passages, ranges and links
        # consumed by the checker matter. Full scores remain in the selection log.
        passages = [{k: v for k, v in ref.items() if k != "relevance"} for ref in selection["included"]]
        inputs[key] = dict(target=digest(target.model_dump(mode="json")), context=digest([passages, selection.get("scope_context")]),
                           hard=key in selection["hard_ids"])
        for eid in selection["evidence_ids"]:
            edges[eid].append(key)
        edges["options"].append(key)
        text = target.statement if key in review.claims else target.description
        match = LIMIT.fullmatch(normalize_limit(text))
        if match and quantity(match) and scoped_metric(quantity(match)[0]):
            edges["workload"].append(key)
        if not match or any(m in match["metric"].lower() for m in ("latency", "staleness", "throughput", "restart",
                                                                  "age", "replica lag", "duplicate charges",
                                                                  "prior reader failures")):
            edges["workload"].append(key)
        edges[key].extend(["comparisons", "disputes"])
    edges.update(comparisons=["policy"], disputes=["policy"], policy=["export"])
    return dict(rules=rules, inputs=inputs, edges=dict(edges), covered=covered)


def signature(state):
    return digest([state[key] for key in ("case_id", "run_id", "version", "dependencies", "checks",
                                         "selection", "tasks", "calls", "outcome", "reason")])


def prepare(review, provider, prior=None, force=False):
    deps = dependencies(review, provider)
    review.court["dependencies"] = deps
    reason = "No verified prior trial."
    changed, affected = set(deps["inputs"]), set()
    rows = {}
    prior_edges = {}
    try:
        if prior and prior["case_id"] == review.case.case_id and prior["signature"] == signature(prior):
            old = prior["dependencies"]
            rows = {row["target_id"]: row for row in prior["checks"]}
            if (len(rows) != len(prior["checks"]) or set(rows) != {
                    k for k, v in old["inputs"].items() if isinstance(v, dict) and "target" in v}):
                raise ValueError()
            if prior["errors"] or any(prior["tasks"][role]["status"] != "complete" for role in (
                    "policy", "evidence_investigator", "requirement_validator")):
                raise ValueError()
            changed = {k for k in old["inputs"].keys() | deps["inputs"].keys()
                       if old["inputs"].get(k) != deps["inputs"].get(k)}
            prior_edges = old["edges"]
            affected = downstream(changed, prior_edges, deps["edges"])
            if force:
                reason = "Full review requested."
            elif old["rules"] != deps["rules"]:
                reason = "Policy, prompt, model, context limit or decision scope changed."
            elif not (old["covered"] and deps["covered"]):
                reason = "Source coverage could not be verified."
            else:
                reason = ""
                for key in review.packets.keys() - affected:
                    row = rows[key]
                    check = Check.model_validate(row)
                    # Rebind explanatory notes to this version's selection and open obligations.
                    check.context = [n for n in check.context if n.get("purpose") in (None, "excluded", "workload", "judgment")]
                    if (check.run_id != prior["run_id"] or check.version != prior["version"]
                            or check.case_id != review.case.case_id):
                        raise ValueError()
                    # The conflict warning is derived again when the new graph is built.
                    if row["conflict"]:
                        check.gaps.pop()
                    review.cached[key] = check.model_copy(update=dict(run_id=review.run_id,
                                                                     version=review.case.version))
    except (KeyError, ValueError, TypeError, AttributeError, IndexError):
        rows = {}
        prior_edges = {}
        review.cached.clear()
        reason = "Prior dependencies or assessments could not be verified."
    if reason:
        affected = downstream(set(review.packets), deps["edges"]) | affected
    review.prior_rows = rows
    review.court["impact"] = dict(
        baseline=prior.get("run_id") if isinstance(prior, dict) else None,
        previous_outcome=prior.get("outcome") if rows else None,
        previous_reason=prior.get("reason") if rows else None,
        mode="full" if reason else "selective", changed=sorted(changed), affected=sorted(affected),
        reason=reason or "Rechecked changed inputs and their dependents after searching all approved sources.",
        reused=sorted(review.cached), recomputed=sorted(review.packets.keys() - review.cached.keys()),
        paths=[[src, key] for src in sorted(changed)
               for key in sorted(set(deps["edges"].get(src, [])) |
                                 set(prior_edges.get(src, [])))],
    )


def finish(review, result):
    impact = review.court["impact"]
    before = review.prior_rows
    after = {row["target_id"]: row for row in review.rows}
    changes = []
    for key in sorted(before.keys() | after.keys()):
        a, b = before.get(key, {}), after.get(key, {})
        if any(a.get(k) != b.get(k) for k in ("label", "status", "reason", "citations", "context")):
            changes.append(dict(target_id=key, label=(b or a)["label"], before=a.get("status"),
                                after=b.get("status"), previous=a.get("reason"), current=b.get("reason")))
    impact["findings"] = changes if impact["previous_outcome"] else []
    review.court["signature"] = signature(result)


def compute_invalidation_plan(graph: DecisionGraph, changed_node_ids: List[str]) -> InvalidationPlan:
    """
    Computes which agents must re-run based on the node types affected.
    Module 34 & Module 46 (Cost Optimization: never rerun unaffected tasks).
    """
    affected_nodes = find_downstream_affected_nodes(graph, changed_node_ids)
    affected_agents: Set[str] = set()

    for node_id in affected_nodes:
        node = graph.get_node(node_id)
        if not node:
            continue
            
        if node.node_type == NodeType.CLAIM:
            affected_agents.add("evidence_investigator")
            affected_agents.add("logic_analyst")
        elif node.node_type == NodeType.ASSUMPTION:
            affected_agents.add("assumption_auditor")
        elif node.node_type in (NodeType.REQUIREMENT, NodeType.CONSTRAINT):
            affected_agents.add("requirement_validator")
        elif node.node_type == NodeType.THEORY:
            affected_agents.add("theory_analyst")
        elif node.node_type == NodeType.RISK:
            affected_agents.add("risk_analyst")
        elif node.node_type == NodeType.ALTERNATIVE:
            affected_agents.add("alternative_generator")

    # If any substantive analytical node changed, adversarial and judge layers must re-evaluate
    if affected_agents:
        affected_agents.add("prosecution")
        affected_agents.add("defense")
        affected_agents.add("cross_examiner")
        affected_agents.add("reconciliation")
        affected_agents.add("judge")

    return InvalidationPlan(
        changed_node_ids=changed_node_ids,
        affected_node_ids=list(affected_nodes),
        affected_agent_types=list(affected_agents),
    )
