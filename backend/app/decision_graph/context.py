"""Version-local retrieval and measured, inspectable context for a single review."""
import json

from app.config import settings
from app.decision_graph.checks import LIMIT, observation, quantity, structure_only, contextual, normalize_limit, latency_percentile_source
from app.decision_graph.scope import sampling_context
from app.decision_graph.workload import bindings
from app.evidence.doc_ingestion import DocumentChunk
from app.rag.retrieval import BM25Retriever


def tokens(value):
    """Conservative UTF-8 byte estimate. Includes serialized metadata and delimiters."""
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return len(value.encode())


def task_header(case, role, targets):
    return dict(role=role, target_ids=targets, question=case.problem, decision=case.proposed_decision,
                goal=case.target_metric, units=case.units, workload=case.workload,
                goals=[r.description for r in case.requirements if not r.is_critical and not r.is_constraint],
                hard={r.req_id: r.description for r in case.requirements + case.constraints
                      if r.is_constraint or r.is_critical or r in case.constraints},
                scope=dict(case_id=case.case_id, version=case.version,
                           sources="Only confirmed excerpts provided for this task"))


def metric_of(line):
    match = observation(line.partition("|")[2].strip() if "|" in line else line.strip())
    value = quantity(match) if match else None
    return value[0] if value else None


class ContextSelector:
    def __init__(self, case, graph, sources):
        self.case, self.graph = case, graph
        allowed = set(case.included_evidence_ids)
        self.sources = {e.evidence_id: sources[e.evidence_id] for e in case.evidence
                        if e.evidence_id in allowed and e.evidence_id in sources}
        self.index = BM25Retriever()
        # Never use cached search text or a corpus from a different decision version.
        self.index.index_chunks([DocumentChunk(key, e.metadata.get("path", key), e.content)
                                 for key, e in self.sources.items()])
        self.edges = {}
        for edge in graph.get_edges():
            if edge.source in self.sources and edge.relation.value in {
                "CANDIDATE", "SUPPORTS", "CONTRADICTS", "SATISFIES", "VIOLATES"
            }:
                self.edges.setdefault(edge.target, {})[edge.source] = edge.relation.value

    def select(self, target, *, keyword_only=False, metric_only=False):
        claim = hasattr(target, "claim_id")
        key = target.claim_id if claim else target.req_id
        text = target.statement if claim else target.description
        context = self.graph.selection(key)
        links = {} if keyword_only else self.edges.get(key, {})
        # The proposal's candidate edges grant scope, not relevance to every sibling.
        header = task_header(self.case, "investigator" if claim else "validator", [key])
        header["check"] = text
        hard = list(header["hard"])
        proposal = "DEC-" + self.case.case_id
        path = f"{key} INFORMS {proposal}" if claim else f"{key} <- REQUIRES {proposal}"
        limit = LIMIT.fullmatch(normalize_limit(text))
        measure = quantity(limit) if limit else None
        metric = measure[0] if measure else None
        contrary = ("below misses insufficient slower" if limit and limit["op"].lower() in
                    (">", ">=", "≥", "above", "at least") else "above exceeds slower regression failure")
        terms = "cost spend budget" if metric and "cost" in metric else metric or text
        searches = [("keyword", text)]
        if not keyword_only:
            searches.append(("counter-search", f"{terms} {contrary} failed not violates"))
            if claim:
                for assumption in self.case.assumptions:
                    if not assumption.dependent_claim_ids or key in assumption.dependent_claim_ids:
                        searches.append(("assumption " + assumption.assumption_id, assumption.statement))
        scores = {}
        for reason, query in searches:
            for chunk, score in self.index.retrieve(query, top_k=len(self.sources)):
                scores.setdefault(chunk.chunk_id, {})[reason] = round(score, 5)

        role = header["role"]
        base = tokens(header) + 128  # instructions and packet framing
        capacity = settings.LLM_CONTEXT_TOKENS - settings.LLM_OUTPUT_TOKENS
        # Keep one fifth available for contrary evidence until all required passages are packed.
        reserve = max(0, (capacity - base) // 5)
        record = dict(context, role=role, hard_ids=hard, evidence_ids=[], included=[], excluded=[],
                      scope=header["scope"], paths=[f"{path} REQUIRES {r}" for r in hard],
                      gaps=[], flags=[], batches=[], input_estimate=base, unit="UTF-8 token upper estimate",
                      output_reserve=settings.LLM_OUTPUT_TOKENS, counter_reserve=reserve,
                      limit=settings.LLM_CONTEXT_TOKENS,
                      rules="BM25 only" if keyword_only else "Typed links + BM25 claim and counter-search, exact lines first")
        record["conditions"] = {"check": text, "workload": self.case.workload,
                                "assumptions": [a.assumption_id for a in self.case.assumptions
                                                if claim and (not a.dependent_claim_ids or key in a.dependent_claim_ids)]}
        if base > capacity:
            record["gaps"].append(f"{key} cannot fit goals and hard constraints. Increase context or clarify scope.")
        if set(hard) - set(context["hard_ids"]):
            record["gaps"].append(f"{key} has a disconnected mandatory requirement. Check graph links.")
        candidates = []
        qualified_sources = set()
        scope_lines = []
        seen = set()
        # Keep the heading and the reading as separate, traceable lines. Neither
        # may be deduplicated against a similar line from another workload.
        scoped_lines = set()
        workload_lines = bindings(self.case, self.sources.values(), metric)
        for key_line, binding in workload_lines.items():
            scoped_lines.add(key_line)
            scoped_lines.update(h.key for h in binding.headers)
        for eid, item in self.sources.items():
            m = item.metadata
            link = links.get(eid)
            hits = scores.get(eid, {})
            if not keyword_only and not metric and not hits and not link and len(self.sources) == 1:
                hits = {"sole confirmed excerpt": 0}
            lines = item.content.splitlines()
            exact = [i for i, line in enumerate(lines) if metric and metric_of(line) == metric]
            qualifiers = [i for i, line in enumerate(lines) if not keyword_only and contextual(line, metric)]
            if claim and not keyword_only and not metric_only:
                scoped = sampling_context(self.case, target, item, metric)
                qualifiers.extend(scoped)
                scope_lines.extend(scoped.values())
            if qualifiers:
                qualified_sources.add(m.get("source_id"))
                exact = sorted(set(exact + qualifiers))
                hits = {**hits, "qualifying context": 1}
            if metric_only:
                hits, link = {}, None
                exact = [i for i, line in enumerate(lines) if metric and metric_of(line) == metric]
            required = [i for i in range(len(lines)) if (eid, (m.get("line_start") or 1) + i) in scoped_lines]
            for field in ("observations", "pending_readings", "judgments"):
                required.extend(r["line"] - m["line_start"] for r in m.get(field, [])
                                if (r.get("metric") == metric if metric else r.get("criterion") == text))
            if required:
                exact = sorted(set(exact + required))
            if not (hits or link or required or (exact and not keyword_only)):
                record["excluded"].append(dict(evidence_id=eid, reason="no matching terms or target link",
                                               **{k: m.get(k) for k in ("path", "source_id", "page", "line_start",
                                                                       "line_end", "revision", "snapshot")}))
                continue
            # Exact lines keep their original offsets. Include linked prose for nonnumeric checks.
            ranges = [(i, i + 1) for i in exact] or [(0, len(lines))]
            if exact and len(exact) < len(lines):
                record["excluded"].append(dict(evidence_id=eid, path=m.get("path"), source_id=m.get("source_id"),
                                               reason="other lines outside the measured target"))
            for start, stop in ranges:
                content = "\n".join(lines[start:stop])
                meta = m.copy()
                if metric == "staleness":
                    meta["latency_percentile_only"] = latency_percentile_source(item)
                if m.get("line_start") and m.get("line_end"):
                    meta["line_start"] = m["line_start"] + start
                    meta["line_end"] = min(m["line_end"], m["line_start"] + stop - 1)
                ref = dict(evidence_id=eid, **{k: meta.get(k) for k in
                           ("source_id", "path", "page", "line_start", "line_end", "revision", "snapshot")})
                ref.update(reason=list(hits) + ([link] if link else []) + (["exact measurement"] if exact else []),
                           path_taken=f"{eid} {link} {key}" if link else "independent search", relevance=hits)
                fragment = item.model_copy(update={"content": content, "metadata": meta})
                priority = (not bool(exact), not bool(link), -max(hits.values(), default=0))
                candidates.append((priority, ref, fragment, bool(link or exact)))

        pool, batches = [], []
        differences = {k: set() for k in (
            "revision", "observed_at", "environment", "workload", "time_window", "methodology")}
        if self.case.workload:
            differences["workload"].add(self.case.workload.casefold())
        # Never pass a detached reading to the local checker if its heading
        # exceeds the available context, even on an incomplete trial.
        def passage_size(ref, item):
            return tokens([ref, item.content, {k: item.metadata.get(k) for k in differences}]) + 8

        oversized = {(e.evidence_id, e.metadata.get("line_start")) for _, ref, e, _ in candidates
                     if scoped_lines and base + passage_size(ref, e) > capacity}
        for _, ref, item, essential in sorted(candidates, key=lambda x: x[0]):
            m = item.metadata
            fingerprint = (item.content.strip(), m.get("source_id") if m.get("source_id") in qualified_sources else None,
                           m.get("incomplete_scope"), m.get("valid_until"), m.get("origin"),
                           structure_only(m), *(m.get(k) for k in (*differences, "units", "percentile")))
            if (item.evidence_id, m.get("line_start")) in scoped_lines or any(
                    m.get(k) for k in ("observations", "judgments", "pending_readings", "definitions")):
                fingerprint += (item.evidence_id, m["line_start"])
            if fingerprint in seen:
                record["excluded"].append({**ref, "reason": "duplicate passage"})
                continue
            binding = workload_lines.get((item.evidence_id, m.get("line_start")))
            if binding and any(h.key in oversized for h in binding.headers):
                record["excluded"].append({**ref, "reason": "workload heading outside context budget"})
                continue
            size = passage_size(ref, item)
            ceiling = capacity if essential else capacity - reserve
            if not batches or record["batches"][-1]["input_estimate"] + size > ceiling:
                if base + size > ceiling or (batches and not essential):
                    record["excluded"].append({**ref, "reason": "context budget"})
                    if essential or not metric:
                        record["gaps"].append(f"{key} needs {item.evidence_id}. Shorten the excerpt or increase context.")
                    continue
                batches.append([])
                record["batches"].append(dict(input_estimate=base, target_id=key, evidence_ids=[]))
            seen.add(fingerprint)
            batches[-1].append(item)
            batch = record["batches"][-1]
            batch["input_estimate"] += size
            batch["evidence_ids"].append(item.evidence_id)
            record["included"].append({**ref, "batch": len(batches)})
            pool.append(item)
            for k in differences:
                if m.get(k):
                    differences[k].add(str(m[k]).casefold())
        if scope_lines:
            selected = {(e.evidence_id, e.metadata.get("line_start")) for e in pool}
            record["scope_context"] = [n for n in scope_lines if (n["evidence_id"], n["line"]) in selected]
        record["flags"] = [f"Different {k.replace('_', ' ')} values. Check comparability."
                           for k, values in differences.items() if len(values) > 1]
        record["evidence_ids"] = list(dict.fromkeys(e.evidence_id for e in pool))
        record["input_estimate"] = sum(b["input_estimate"] for b in record["batches"]) or base
        if not batches and base <= capacity:
            record["batches"].append(dict(input_estimate=base, target_id=key, evidence_ids=[]))
        return record, batches or [[]]
