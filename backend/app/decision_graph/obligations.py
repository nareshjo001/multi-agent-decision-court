"""Resolve only confirmed source lines. Model opinions never set dependency status."""
from datetime import date
from hashlib import sha256
import json
import re

from app.decision_graph.checks import dated_observation, structure_only
from app.evidence.doc_ingestion import Rejected, check_text
from app.schemas.entities import Assumption, DependencyDecision
from app.schemas.enums import AssumptionStatus


def fingerprint(*items):
    return sha256(json.dumps(items, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def scope(case, item):
    return fingerprint(case.problem, case.proposed_decision, case.workload, case.context, item.statement,
                       sorted(item.dependent_claim_ids), sorted(c.statement for c in case.claims),
                       sorted(a.title for a in case.alternatives), case.current_system)


def reconcile(previous, statements, ids, protected, informational):
    """Match by explicit identity or unchanged text. Never assign proof by position."""
    old = {a.assumption_id: a for a in previous}
    if ids is not None and len(ids) != len(statements):
        raise Rejected("Review the identity of each assumption.")
    if len(set(s.casefold() for s in statements)) != len(statements):
        raise Rejected("Duplicate assumption. Keep one statement per dependency.")
    used, result = set(), []
    for i, text in enumerate(statements):
        key = ids[i] if ids is not None else None
        matches = [a for a in previous if a.statement.casefold() == text.casefold()]
        if key is None and len(matches) > 1:
            raise Rejected("Resolve ambiguous assumptions by ID.")
        if key is None and matches:
            key = matches[0].assumption_id
        if key is None:
            result.append(Assumption(statement=text, criticality=0 if informational(text) else 1))
            continue
        if key not in old or key in used or any(a.assumption_id != key for a in matches):
            raise Rejected("Unknown, conflicting or repeated assumption ID.")
        used.add(key)
        item = old[key].model_copy(deep=True)
        if text != item.statement:
            if (protected or item.confirmed_once) and item.criticality > 0 and informational(text):
                raise Rejected("Record a scope change before retiring a decision dependency.")
            item.statement = text
            item.criticality = 0 if informational(text) else 1
            # Keep an old pin until the scope check below invalidates it.
            item.status = AssumptionStatus.UNVERIFIED
        result.append(item)
    for key, item in old.items():
        if key not in used and (protected or item.confirmed_once) and (item.criticality or item.dependent_claim_ids):
            result.append(item.model_copy(deep=True))
    return result


def record_decisions(case, edits, prior_scope, reviewer):
    by_id = {a.assumption_id: a for a in case.assumptions}
    seen = set()
    active = {c.claim_id for c in case.claims}
    current_scope = decision_scope(case)
    established = {a.assumption_id for a in case.assumptions if a.confirmed_once}
    sources = {e.evidence_id: e for e in case.evidence if e.evidence_id in case.included_evidence_ids}
    for item in case.assumptions:
        item.confirmed_once = True
        if item.decision and item.decision.scope != scope(case, item):
            item.decision = DependencyDecision(action="reopen", reason="Scope changed. Confirm a fresh audit.",
                reviewer=reviewer, scope=scope(case, item), version=case.version + 1)
    for edit in edits:
        key = edit.assumption_id
        if key not in by_id or key in seen:
            raise Rejected("Review each existing dependency once.")
        seen.add(key)
        item = by_id[key]
        if edit.action == "reopen":
            item.decision = DependencyDecision(action="reopen", reviewer=reviewer,
                scope=scope(case, item), version=case.version + 1, reason="Reviewer requested fresh proof.")
            continue
        check_text(edit.reason)
        if len(edit.reason.strip()) < 10:
            raise Rejected("Explain the scope and coverage of this decision.")
        source = None
        if edit.action == "proposal_only":
            if item.dependent_claim_ids or not case.alternatives:
                raise Rejected("Shared claims cannot be exempted. Specify an independent alternative.")
        elif edit.action == "retire":
            if (key not in established or prior_scope == current_scope
                    or active.intersection(item.dependent_claim_ids)
                    or any(c.statement.casefold() == item.statement.casefold() for c in case.claims)):
                raise Rejected("Change the scope and remove dependent claims before retiring a dependency.")
        else:
            source = sources.get(edit.evidence_id)
            if not source or edit.line not in dict(lines(source)):
                raise Rejected("Choose an approved excerpt and an existing line in this version.")
        item.decision = DependencyDecision(
            action=edit.action, reason=edit.reason.strip(), reviewer=reviewer, version=case.version + 1,
            scope=scope(case, item), evidence_id=source.evidence_id if source else None,
            line=edit.line if source else None, snapshot=source.metadata.get("snapshot") if source else None,
            content_hash=fingerprint(source.content) if source else None)

    # Bind an automatic match to this approved excerpt. Replacements and edits require a new review.
    for item, result in zip(case.assumptions, resolve(case)):
        if item.decision is None and result["status"] == "supported":
            ref = result["citation"]
            source = sources[ref["evidence_id"]]
            item.decision = DependencyDecision(action="match", reason=result["reason"],
                version=case.version + 1, scope=scope(case, item), reviewer=reviewer,
                evidence_id=ref["evidence_id"], line=ref["line"], snapshot=ref["snapshot"],
                content_hash=fingerprint(source.content))


def decision_scope(case):
    return " ".join(case.proposed_decision.casefold().split())


def lines(source):
    return enumerate(source.content.splitlines(), start=source.metadata.get("line_start") or 1)


def eligible(case, source, line):
    m = source.metadata
    if (not m.get("snapshot") or not m.get("source_id") or not m.get("line_start")
            or line > (m.get("line_end") or 0) or m.get("incomplete_scope") or structure_only(m)
            or m.get("limitations") or (m.get("workload") and m["workload"] != case.workload)):
        return False
    environments = {e.metadata["environment"].casefold() for e in case.evidence
                    if e.evidence_id in case.included_evidence_ids and e.metadata.get("environment")
                    and e.metadata.get("origin") == "measurement"}
    if m.get("environment") and environments and m["environment"].casefold() not in environments:
        return False
    if m.get("observed_at") and not dated_observation(m["observed_at"]):
        return False
    try:
        return not m.get("valid_until") or date.fromisoformat(m["valid_until"]) >= date.today()
    except (TypeError, ValueError):
        return False


# Structured attestations must repeat the entire obligation and describe full coverage.
ATTESTED = re.compile(r"(.+?)\.\s+Verified by (?:a )?complete (?:inventory and rehearsal|reconciliation|audit|rehearsal)\.?", re.I)
NEGATIVE = re.compile(r"\b(?:failed?|failures?|not|never|partial(?:ly)?|incomplete|sampled?|except|only|"
                      r"unable|unverified|missing|unsupported|cannot|incompatible|excluded?|didn't|doesn't|"
                      r"unreconciled|lost|loss|mismatch|untested|unconfirmed|pending|incorrect|false|subset|some|pilot)\b"
                      r"|(?<!\d)(?:\d{1,2}(?:\.\d+)?)\s*%", re.I)
WITHDRAWN = re.compile(r"\b(?:withdraw\w*|discard\w*|misconfigur\w*|supersed\w*|retract\w*|invalid\w*|"
                       r"correction|outdated|expired|hypothetical|illustrative|example)\b", re.I)


def resolve(case):
    permitted = set(case.included_evidence_ids)
    pool = [s for s in case.evidence if s.evidence_id in permitted]
    withheld = {s.metadata.get("source_id") for s in case.evidence if s.evidence_id not in permitted}
    return [resolve_one(case, a, pool, withheld) for a in case.assumptions]


def resolve_one(case, item, pool, withheld):
    decision = item.decision
    base = dict(assumption_id=item.assumption_id, statement=item.statement,
                claims=item.dependent_claim_ids, version=case.version)

    def result(status, reason, citation=None, record=None):
        return dict(**base, status=status, reason=reason, citation=citation,
                    blocking=status in ("open", "contradicted", "proposal-only"),
                    decision=record.model_dump() if record else None)

    if not item.criticality and not item.dependent_claim_ids:
        return result("informational", "Recorded as nonblocking with an explanation.")
    if decision and decision.scope != scope(case, item):
        return result("open", "The decision scope changed. Review the evidence again.")
    if decision and decision.action == "proposal_only":
        return result("proposal-only", decision.reason, record=decision)
    if decision and decision.action == "reopen":
        return result("open", decision.reason, record=decision)
    if decision and decision.action == "retire":
        if not set(item.dependent_claim_ids).intersection(c.claim_id for c in case.claims):
            return result("retired", decision.reason, record=decision)
        return result("open", "A dependent claim is still active.")
    subject = item.statement.strip().rstrip(".").casefold()
    def terms(value):
        return {word.removesuffix("d").removesuffix("s") for word in re.findall(r"\w{4,}", value)
                if word not in {"every", "must", "with", "will", "that", "from"}}

    words = terms(subject)
    if not subject:
        return result("open", "Specify a meaningful dependency.")
    matches = []
    rejected = []
    for source in pool:
        meta = source.metadata
        for line, text in lines(source):
            text = text.strip()
            attested = ATTESTED.fullmatch(text)
            exact = attested and attested[1].strip().casefold() == subject
            linked = decision and source.evidence_id == decision.evidence_id and line == decision.line
            overlap = words.intersection(terms(text.casefold()))
            relevant = subject in text.casefold() or len(overlap) >= max(2, (len(words)+1)//2)
            if WITHDRAWN.search(text) and (relevant or re.search(r"\b(audit|results?|rehearsal|inventory)\b", text, re.I)):
                return result("open", "An approved source flags a withdrawal or correction. Reconcile it first.")
            if not (relevant or linked):
                continue
            if NEGATIVE.search(text) and relevant:
                return result("contradicted", "An adverse or incomplete observation requires review.",
                              dict(evidence_id=source.evidence_id, line=line, quote=text, snapshot=meta.get("snapshot")))
            if (decision and not linked) or (not decision and not exact):
                continue
            if (not eligible(case, source, line) or meta.get("source_id") in withheld
                    or WITHDRAWN.search(source.content) or NEGATIVE.search(source.content)):
                rejected.append("Evidence is stale, partial, withdrawn or outside the reviewed scope.")
                continue
            if linked and (not relevant or (decision.action == "match" and not exact)
                           or (decision.action == "confirm" and not exact and words - overlap)
                           or decision.snapshot != meta["snapshot"]
                           or decision.content_hash != fingerprint(source.content)
                           or not re.search(r"\b(verified|confirmed|reconciled|passed|tested|demonstrated)\b", text, re.I)
                           or (re.search(r"\b(all|every|entire)\b", subject) and
                               not re.search(r"\b(all|every|entire|complete)\b|100%", text, re.I))):
                rejected.append("Check the subject, coverage and original snapshot of the linked line.")
                continue
            matches.append(dict(evidence_id=source.evidence_id, line=line, quote=text,
                                snapshot=meta["snapshot"], source_id=meta["source_id"]))
    if rejected or len(matches) != 1:
        return result("open", rejected[0] if rejected else
                      "Select one unambiguous audit line." if matches else
                      "Supply current evidence for the full dependency and confirm its scope.")
    if decision and decision.action == "confirm":
        return result("reviewer-confirmed", decision.reason, matches[0], decision)
    return result("supported", "An approved complete audit explicitly covers this statement.", matches[0], decision)
