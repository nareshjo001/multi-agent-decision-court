"""
Decision Graph Engine.
Implements Module 7 (Decision Graph Engine), Module 46 (Subgraph Filtering for Cost Optimization),
and graph serialization for React Flow visualization.
"""

from typing import Any, Dict, List, Optional, Set, Tuple
import networkx as nx

from app.schemas.enums import NodeType, EdgeType
from app.schemas.entities import (
    DecisionGraphNode,
    DecisionGraphEdge,
    DecisionGraphData,
    DecisionCase,
    Claim,
    Evidence,
    Assumption,
    Requirement,
    Theory,
    Risk,
    Alternative,
)


class DecisionGraph:
    """
    Central reasoning representation using a directed graph.
    Nodes represent decision artifacts (Case, Problem, Claim, Evidence, Assumption, etc.).
    Edges represent semantic justification relationships (SUPPORTS, CONTRADICTS, ASSUMES, etc.).
    """

    def __init__(self, case_id: Optional[str] = None):
        self.case_id = case_id or "default"
        self._graph = nx.MultiDiGraph()

    def add_node(
        self,
        node_id: str,
        label: str,
        node_type: NodeType,
        properties: Optional[Dict[str, Any]] = None,
        confidence: Optional[float] = None,
    ) -> DecisionGraphNode:
        props = properties or {}
        self._graph.add_node(
            node_id,
            label=label,
            node_type=node_type,
            properties=props,
            confidence=confidence,
        )
        return DecisionGraphNode(
            id=node_id,
            label=label,
            node_type=node_type,
            properties=props,
            confidence=confidence,
        )

    def add_edge(
        self,
        source: str,
        target: str,
        relation: EdgeType,
        weight: float = 1.0,
        properties: Optional[Dict[str, Any]] = None,
    ) -> DecisionGraphEdge:
        props = properties or {}
        self._graph.add_edge(
            source,
            target,
            relation=relation,
            weight=weight,
            properties=props,
        )
        return DecisionGraphEdge(
            source=source,
            target=target,
            relation=relation,
            weight=weight,
            properties=props,
        )

    def get_node(self, node_id: str) -> Optional[DecisionGraphNode]:
        if not self._graph.has_node(node_id):
            return None
        data = self._graph.nodes[node_id]
        return DecisionGraphNode(
            id=node_id,
            label=data.get("label", node_id),
            node_type=data.get("node_type", NodeType.CLAIM),
            properties=data.get("properties", {}),
            confidence=data.get("confidence"),
        )

    def get_nodes(self) -> List[DecisionGraphNode]:
        nodes = []
        for node_id, data in self._graph.nodes(data=True):
            nodes.append(
                DecisionGraphNode(
                    id=node_id,
                    label=data.get("label", node_id),
                    node_type=data.get("node_type", NodeType.CLAIM),
                    properties=data.get("properties", {}),
                    confidence=data.get("confidence"),
                )
            )
        return nodes

    def get_edges(self) -> List[DecisionGraphEdge]:
        edges = []
        for u, v, data in self._graph.edges(data=True):
            edges.append(
                DecisionGraphEdge(
                    source=u,
                    target=v,
                    relation=data.get("relation", EdgeType.SUPPORTS),
                    weight=data.get("weight", 1.0),
                    properties=data.get("properties", {}),
                )
            )
        return edges

    def to_data(self) -> DecisionGraphData:
        """
        Converts the graph to a serializable model compatible with React Flow.
        """
        return DecisionGraphData(nodes=self.get_nodes(), edges=self.get_edges())

    @classmethod
    def from_case(cls, case: DecisionCase) -> "DecisionGraph":
        """
        Builds a comprehensive decision graph from a DecisionCase object.
        """
        dg = cls(case_id=case.case_id)
        
        # 1. Root Case & Decision Nodes
        dg.add_node(case.case_id, case.title, NodeType.CASE, {"problem": case.problem})
        dec_id = f"DEC-{case.case_id}"
        dg.add_node(dec_id, case.proposed_decision, NodeType.DECISION)
        dg.add_edge(dec_id, case.case_id, EdgeType.DERIVED_FROM)

        # 2. Problem
        prob_id = f"PROB-{case.case_id}"
        dg.add_node(prob_id, case.problem, NodeType.PROBLEM)
        dg.add_edge(case.case_id, prob_id, EdgeType.CAUSED_BY)

        system_id = f"SYS-{case.case_id}"
        dg.add_node(system_id, case.current_system or "Current system unknown", NodeType.CURRENT_SYSTEM)
        dg.add_edge(prob_id, system_id, EdgeType.DEPENDS_ON)

        for req in case.requirements + case.constraints:
            hard = req.is_constraint or req.is_critical or req in case.constraints
            kind = NodeType.CONSTRAINT if req.is_constraint else NodeType.REQUIREMENT
            dg.add_node(req.req_id, req.description, kind, {"is_critical": hard, "status": req.status.value})
            dg.add_edge(dec_id, req.req_id, EdgeType.REQUIRES)

        for claim in case.claims:
            dg.add_node(claim.claim_id, claim.statement, NodeType.CLAIM, {"status": claim.status.value})
            dg.add_edge(claim.claim_id, dec_id, EdgeType.INFORMS)

        # 5. Evidence
        for ev in case.evidence:
            if case.confirmed and ev.evidence_id not in case.included_evidence_ids:
                continue
            dg.add_node(
                ev.evidence_id,
                ev.content[:80] + ("..." if len(ev.content) > 80 else ""),
                NodeType.EVIDENCE,
                {"source_type": ev.source_type.value, "reference": ev.source_reference,
                 "snapshot": ev.metadata.get("snapshot"), "revision": ev.metadata.get("revision")},
                confidence=ev.reliability,
            )
            dg.add_edge(ev.evidence_id, dec_id, EdgeType.CANDIDATE)
            for claim in case.claims:
                if ev.evidence_id in claim.source_evidence_ids:
                    dg.add_edge(ev.evidence_id, claim.claim_id, EdgeType.CANDIDATE)
            for c_id in ev.claims_supported:
                if dg.get_node(c_id):
                    dg.add_edge(ev.evidence_id, c_id, EdgeType.SUPPORTS, weight=ev.strength or 0.0)
            for c_id in ev.claims_contradicted:
                if dg.get_node(c_id):
                    dg.add_edge(ev.evidence_id, c_id, EdgeType.CONTRADICTS, weight=ev.strength or 0.0)

        # 6. Use the same selected, scoped lines as the recommendation.
        from app.decision_graph.obligations import resolve
        for a, record in zip(case.assumptions, resolve(case)):
            dg.add_node(
                a.assumption_id,
                a.statement,
                NodeType.ASSUMPTION,
                {"status": record["status"], "reason": record["reason"], "criticality": a.criticality},
            )
            dg.add_edge(dec_id, a.assumption_id, EdgeType.DEPENDS_ON)
            if ref := record["citation"]:
                relation = EdgeType.CONTRADICTS if record["blocking"] else EdgeType.SUPPORTS
                dg.add_edge(ref["evidence_id"], a.assumption_id, relation, properties=ref)
            for c_id in a.dependent_claim_ids:
                if dg.get_node(c_id):
                    dg.add_edge(a.assumption_id, c_id, EdgeType.ASSUMES, weight=a.criticality)

        # 7. Risks
        for rk in case.risks:
            dg.add_node(rk.risk_id, rk.description, NodeType.RISK, {"category": rk.category.value, "severity": rk.severity_score})
            dg.add_edge(rk.risk_id, dec_id, EdgeType.INFORMS)
            for c_id in rk.affected_claim_ids:
                if dg.get_node(c_id):
                    dg.add_edge(rk.risk_id, c_id, EdgeType.REFUTES, weight=rk.severity_score)

        # 8. Alternatives
        for alt in case.alternatives:
            dg.add_node(alt.alt_id, alt.title, NodeType.ALTERNATIVE, {"feasibility": alt.estimated_feasibility})
            dg.add_edge(alt.alt_id, dec_id, EdgeType.ALTERNATIVE_TO)

        return dg

    def selection(self, target: str) -> dict:
        """Follow the target's proposal and keep the proposal's full requirement set."""
        g = self._graph
        proposal = next((v for _, v, d in g.out_edges(target, data=True)
                         if d["relation"] == EdgeType.INFORMS), f"DEC-{self.case_id}")
        requirements = [v for _, v, d in g.out_edges(proposal, data=True)
                        if d["relation"] == EdgeType.REQUIRES]
        incoming = [u for u, _, d in g.in_edges(target, data=True)
                    if d["relation"] in (EdgeType.CANDIDATE, EdgeType.SUPPORTS, EdgeType.CONTRADICTS,
                                         EdgeType.SATISFIES, EdgeType.VIOLATES)
                    and g.nodes[u]["node_type"] == NodeType.EVIDENCE]
        return {"target_id": target, "evidence_ids": incoming,
                "requirement_ids": requirements,
                "hard_ids": [r for r in requirements if g.nodes[r]["properties"]["is_critical"]]}

    def record(self, target, status, reason, **extra):
        self._graph.nodes[target]["properties"].update(status=status, reason=reason, **extra)

    def get_subgraph_for_node(self, node_id: str, depth: int = 2) -> "DecisionGraph":
        """
        Extracts a localized subgraph around a node to pass concise context to specialized agents (Module 46).
        """
        if not self._graph.has_node(node_id):
            return DecisionGraph(self.case_id)
        
        # Get undirected neighborhood up to depth
        undirected = self._graph.to_undirected()
        reachable = nx.single_source_shortest_path_length(undirected, node_id, cutoff=depth).keys()
        
        sub = self._graph.subgraph(reachable).copy()
        new_dg = DecisionGraph(self.case_id)
        new_dg._graph = sub
        return new_dg

    def get_incoming_support(self, target_node_id: str) -> Tuple[float, List[str]]:
        """
        Calculates cumulative incoming support and lists supporting node IDs.
        """
        if not self._graph.has_node(target_node_id):
            return 0.0, []
        
        supporting_nodes = []
        total_support = 0.0
        
        for u, v, data in self._graph.in_edges(target_node_id, data=True):
            if data.get("relation") == EdgeType.SUPPORTS:
                supporting_nodes.append(u)
                weight = data.get("weight", 1.0)
                node_conf = self._graph.nodes[u].get("confidence", 1.0) or 0.0
                total_support += weight * node_conf

        return total_support, supporting_nodes

    def get_incoming_contradictions(self, target_node_id: str) -> Tuple[float, List[str]]:
        """
        Calculates cumulative incoming contradictions and lists refuting node IDs.
        """
        if not self._graph.has_node(target_node_id):
            return 0.0, []
        
        contradicting_nodes = []
        total_contradiction = 0.0
        
        for u, v, data in self._graph.in_edges(target_node_id, data=True):
            if data.get("relation") in (EdgeType.CONTRADICTS, EdgeType.REFUTES, EdgeType.VIOLATES):
                contradicting_nodes.append(u)
                weight = data.get("weight", 1.0)
                node_conf = self._graph.nodes[u].get("confidence", 1.0) or 0.0
                total_contradiction += weight * node_conf

        return total_contradiction, contradicting_nodes
