"""One local, editable intake representation for both entry modes."""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.evidence.observations import Interpretation, record
from app.evidence.doc_ingestion import DocumentParser, Rejected, check_text
from app.schemas.entities import Alternative, Challenge, Claim, DecisionCase, Requirement


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = None
    current_system: str | None = None
    problem: str | None = None
    proposed_decision: str | None = None
    context: str | None = None
    target_metric: str | None = None
    units: str | None = None
    workload: str | None = None
    requirements: list[str] = []
    hard_requirements: list[str] = []
    constraints: list[str] = []
    assumptions: list[str] = []
    alternatives: list[str] = []
    known_gaps: list[str] = []
    claims: list[str] = []

    @field_validator("*", mode="after", check_fields=False)
    @classmethod
    def clean(cls, value, info):
        if info.field_name in Draft.model_fields:
            if isinstance(value, list):
                return [s.strip() for s in value if s.strip()]
            if isinstance(value, str):
                return value.strip() or None
        return value


class Submission(Draft):
    raw_text: str | None = None


class DependencyEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assumption_id: str
    action: Literal["confirm", "retire", "reopen", "proposal_only"]
    reason: str = Field("", max_length=500)
    evidence_id: str | None = None
    line: int | None = Field(None, ge=1)


class Confirmation(BaseModel):
    interpretation: Interpretation = Field(default_factory=Interpretation)
    assumption_ids: list[str | None] | None = None
    dependency_reviews: list[DependencyEdit] = Field(default_factory=list, max_length=128)
    model_config = ConfigDict(extra="forbid")
    version: int
    provider_scope: dict[str, str]
    allow_live: bool = Field(False, strict=True)
    challenge: Challenge | None = None
    comparison_priority: Literal["", "latency", "cost", "operational steps"] = ""
    complexity_reason: str = Field("", max_length=240)
    review_mode: Literal["verified", "challenge", "assumptions", "critique", "targeted", "full"] = "verified"
    included_evidence_ids: list[str]
    edits: Draft = Field(default_factory=Draft)
    claim_sources: list[list[str]] | None = None


class SourceInfo(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_max_length=240)
    origin: Literal["file", "paste", "measurement"] = "file"
    path: str | None = None
    revision: str | None = None
    workload: str | None = None
    environment: str | None = None
    time_window: str | None = None
    units: str | None = None
    percentile: str | None = None
    observed_at: str | None = None
    valid_until: str | None = None
    methodology: str | None = None


LABELS = {
    "system": "current_system", "symptom": "problem", "proposal": "proposed_decision",
    "change": "proposed_decision", "proposed change": "proposed_decision",
    "metric": "target_metric", "target": "target_metric", "gaps": "known_gaps",
    "soft requirements": "requirements", "hard budget": "hard_requirements",
    "budget": "hard_requirements", "evidence": "evidence",
    **{k.replace("_", " "): k for k in Draft.model_fields},
}


def check_fields(fields):
    if len(fields.model_dump_json()) > 60_000:
        raise Rejected("Draft exceeds 60,000 characters.")
    for value in fields.model_dump().values():
        for item in value if isinstance(value, list) else [value]:
            if item:
                check_text(item)


RATE = r"(\d+(?:\.\d+)?)\s*(?:requests per second|rps)\b"


def suggest_prose(sentences, values, inferred):
    """Promote only bounded phrases to editable fields. Leave ambiguous notes as gaps."""
    def suggest(key, value):
        if key not in values:
            values[key] = value
            inferred.add(key)
        elif values[key].casefold() != value.casefold():
            gap("Check against supplied " + key.replace("_", " ") + " — " + value)

    def gap(value):
        values.setdefault("known_gaps", []).append(value)
        inferred.add("known_gaps")

    loads, goals = set(), set()
    for sentence in sentences:
        phrase = sentence.rstrip(".")
        rates = re.findall(RATE, phrase, re.I)
        if re.fullmatch(r"Our \d+(?:\.\d+)? ms [\w -]+ test used (?:only )?" + RATE, phrase, re.I):
            gap("Test only. Supply a source and repeat at the intended load — " + sentence)
            continue
        loads.update(rates)
        system = re.fullmatch(r".+ takes \d+(?:\.\d+)? ms at p\d{2} on ([\w.-]+) at " + RATE, phrase, re.I)
        change = re.fullmatch(r"(?:we |i )?(?:propose|plan to|want to) (.+?) to get "
                              r"(p\d{2}) (below|under|at most) (\d+(?:\.\d+)?) ms", phrase, re.I)
        option = re.fullmatch(r"(?:a |an )?([\w -]+) might be enough", phrase, re.I)
        if re.search(r"\b(?:cannot|never|not|no|won't|can't)\b", phrase, re.I):
            gap(("Define the mandatory freshness limit — " if "stale" in phrase.lower()
                 else "Clarify this condition — ") + sentence)
        elif system:
            suggest("current_system", system[1])
            suggest("problem", sentence)
        elif change:
            suggest("proposed_decision", change[1])
            op = "<=" if change[3].lower() == "at most" else "<"
            goals.add(f"{change[2]} latency {op} {change[4]} ms")
        elif option:
            values.setdefault("alternatives", []).append(option[1])
            inferred.add("alternatives")
        else:
            gap("Review wording — " + sentence)
    if len(loads) == 1:
        suggest("workload", next(iter(loads)) + " RPS")
    elif loads:
        gap("Confirm the intended load in RPS — " + ", ".join(sorted(loads)))
    if len(goals) == 1:
        suggest("target_metric", next(iter(goals)))
    elif goals:
        gap("Choose the target — " + " or ".join(sorted(goals)))


def extract_labels(text):
    """Only copy actual phrases. Unlabelled prose becomes a suggestion to review."""
    values, lines, evidence = {}, [], []
    # Keep the sentence verbatim when inferring a category from prose.
    inferred = set()
    prose = []
    section = None
    for n, original in enumerate(text.splitlines(), 1):
        line = original.strip()
        if not line:
            continue
        label, sep, rest = line.partition(":")
        key = label.lower()
        name = LABELS.get(key) or LABELS.get(key + "s")
        if sep and name:
            section = name
            line = rest.strip()
            if key in ("budget", "hard budget") and line:
                line = original.strip()
        elif section in (None, "claims", "target_metric", "workload", "problem", "proposed_decision"):
            for sentence in re.split(r"(?<=[.!?])\s+", line):
                if (re.search(RATE, sentence, re.I) or
                        re.search(r"\b(?:to get p\d+|might be enough|cannot|never|not|no|won't|can't)\b", sentence, re.I)):
                    prose.append(sentence)
                    continue
                key = "claims"
                if re.search(r"\b(must|cannot exceed|shall|required to)\b", sentence, re.I):
                    key = "hard_requirements"
                elif re.search(r"\b(should|prefer|ideally)\b", sentence, re.I):
                    key = "requirements"
                elif re.match(r"(?:we |i )?(?:assume|expect)\b", sentence, re.I):
                    key = "assumptions"
                elif re.match(r"(?:we |i )?(?:propose|plan to|want to)\b", sentence, re.I):
                    values.setdefault("proposed_decision", sentence)
                    inferred.add("proposed_decision")
                values.setdefault(key, []).append(sentence)
                inferred.add(key)
                if key == "claims":
                    lines.append(n)
            continue
        elif section not in ("requirements", "hard_requirements", "constraints",
                             "assumptions", "alternatives", "known_gaps", "evidence"):
            section = "claims"
        if not line:
            continue
        if section == "evidence":
            evidence.append((n, line))
        elif isinstance(Draft.model_fields[section].default, list):
            for part in line.split(";"):
                item = re.sub(r"^(?:[-*]|\d+[.)])\s+", "", part.strip())
                if item:
                    values.setdefault(section, []).append(item)
                    if section == "claims":
                        lines.append(n)
        else:
            values[section] = (values.get(section, "") + " " + line).strip()
    suggest_prose(prose, values, inferred)
    return values, lines, evidence, inferred


def preserve_ids(previous, current, label, identifier):
    """Keep unchanged targets through reordering and single-field corrections."""
    remaining = list(previous)
    labels = [getattr(item, label) for item in current]
    for i, item in enumerate(current):
        match = next((old for old in remaining if getattr(old, label) == labels[i]), None)
        if (not match and len(previous) == len(current) and previous[i] in remaining
                and getattr(previous[i], label) not in labels):
            match = previous[i]
        if match:
            setattr(item, identifier, getattr(match, identifier))
            remaining.remove(match)


def informational(text):
    # Require a recorded reason for treating the item as nonblocking.
    return bool(re.fullmatch(r"Informational: .+ because .+", text.strip(), re.I))


def apply_fields(case, draft, assumption_ids=None):
    from app.decision_graph.obligations import reconcile
    check_fields(draft)
    if not draft.problem or not draft.proposed_decision:
        raise Rejected("Supply a symptom and a proposed change.")
    for name, value in draft.model_dump().items():
        if not isinstance(value, list):
            setattr(case, name, value)
    case.title = draft.title or draft.proposed_decision[:120]
    previous = case.requirements, case.constraints, case.assumptions, case.alternatives
    case.requirements = [Requirement(description=s, is_critical=hard)
                         for hard, items in ((True, draft.hard_requirements), (False, draft.requirements))
                         for s in items]
    case.constraints = [Requirement(description=s, is_constraint=True, is_critical=True)
                        for s in draft.constraints]
    # Unclassified dependencies are unresolved until the reviewer explicitly records their impact.
    case.assumptions = reconcile(previous[2], draft.assumptions, assumption_ids,
                                 case.confirmed, informational)
    case.alternatives = [Alternative(title=s, description=s) for s in draft.alternatives]
    preserve_ids(previous[0], case.requirements, "description", "req_id")
    preserve_ids(previous[1], case.constraints, "description", "req_id")
    preserve_ids(previous[3], case.alternatives, "title", "alt_id")
    case.known_gaps = list(dict.fromkeys(draft.known_gaps))


def build_case(req: Submission):
    check_fields(req)
    raw = req.raw_text or ""
    values, lines, evidence, inferred = extract_labels(raw)
    for key, value in req.model_dump(exclude={"raw_text"}).items():
        if isinstance(value, list):
            values.setdefault(key, []).extend(value)
        elif value:
            if key in inferred and values.get(key) != value and key in ("workload", "target_metric"):
                values["known_gaps"].append("Confirm " + key.replace("_", " ") + " against " + values[key])
            values[key] = value
            inferred.discard(key)
    if raw.strip():
        suggestion = next(iter(values["claims"]), None) or values.get("proposed_decision")
        if not suggestion and (values["hard_requirements"] or values["requirements"]):
            suggestion = (values["hard_requirements"] or values["requirements"])[0]
        suggestion = suggestion or raw.strip().splitlines()[0]
        for key in ("problem", "proposed_decision"):
            if not values.get(key) and suggestion:
                values[key] = suggestion
                inferred.add(key)
        if not values["claims"] and values.get("proposed_decision") and not values["known_gaps"] and not values.get("target_metric"):
            values["claims"] = [values["proposed_decision"]]
            inferred.add("claims")
    draft = Draft(**values)
    case = DecisionCase(problem="", proposed_decision="", raw_text=raw or None, intake_version=2,
                        inferred_fields=sorted(inferred))
    apply_fields(case, draft)
    for i, statement in enumerate(draft.claims):
        case.claims.append(Claim(statement=statement, original_statement=statement,
                                 origin="suggested" if i < len(lines) or "claims" in inferred else "supplied",
                                 source_line=lines[i] if i < len(lines) else None))
    for n, excerpt in evidence:
        if len(excerpt) > 4000 or len(case.evidence) >= 24:
            raise Rejected("Use a separate source for long or numerous narrative excerpts.")
        chunk = DocumentParser.parse_file(excerpt.encode(), "narrative.txt")[0]
        chunk.metadata.update(line_start=n, line_end=n, origin="narrative")
        case.evidence.append(chunk.to_evidence())
    return case


def as_draft(case):
    values = {k: getattr(case, k) for k in Draft.model_fields if hasattr(case, k)}
    values.update(
        requirements=[r.description for r in case.requirements if not r.is_critical],
        hard_requirements=[r.description for r in case.requirements if r.is_critical],
        constraints=[r.description for r in case.constraints],
        assumptions=[a.statement for a in case.assumptions],
        alternatives=[a.title for a in case.alternatives],
        claims=[c.statement for c in case.claims],
    )
    return Draft(**values)


def confirm(case, req, reviewer="local"):
    from app.decision_graph.obligations import decision_scope, record_decisions
    prior_scope = decision_scope(case)
    if case.confirmed:
        for item in case.assumptions:
            item.confirmed_once = True
    fields = as_draft(case).model_dump()
    fields.update(req.edits.model_dump(exclude_unset=True))
    draft = Draft(**fields)
    apply_fields(case, draft, req.assumption_ids)
    allowed = {e.evidence_id for e in case.evidence}
    selected = set(req.included_evidence_ids)
    if not selected <= allowed:
        raise Rejected("Selection includes an unknown excerpt.")
    if req.claim_sources is not None and len(req.claim_sources) != len(draft.claims):
        raise Rejected("Review the source selection for each claim.")
    updated = []
    unused = {c.claim_id: c for c in case.claims}
    for i, text in enumerate(draft.claims):
        prior = next((c for c in unused.values() if c.statement == text), None)
        if (prior is None and len(draft.claims) == len(case.claims)
                and case.claims[i].statement not in draft.claims):
            prior = unused.get(case.claims[i].claim_id)
        if prior:
            unused.pop(prior.claim_id)
        claim = prior.model_copy(deep=True) if prior else Claim(statement=text, original_statement=text)
        claim.statement = text
        if prior and text != prior.statement:
            claim.origin = "corrected"
        if req.claim_sources is not None:
            claim.source_evidence_ids = req.claim_sources[i]
        if not set(claim.source_evidence_ids) <= selected:
            raise Rejected("Claim references must point to selected excerpts in this version.")
        updated.append(claim)
    if req.provider_scope["mode"] == "LIVE":
        for item in case.evidence:
            if item.evidence_id in selected:
                if not item.metadata.get("snapshot"):
                    raise Rejected("Reimport legacy excerpts before sharing them with a live provider.")
                check_text(item.content)
                check_text(item.source_reference or "")
    case.claims = updated
    case.included_evidence_ids = sorted(selected)
    record(case, draft, req.interpretation, reviewer)
    record_decisions(case, req.dependency_reviews, prior_scope, reviewer)
    case.provider_scope = req.provider_scope
    case.comparison_priority = req.comparison_priority
    case.complexity_reason = req.complexity_reason.strip()
    case.review_mode = req.review_mode
    case.challenge = None
    case.confirmed = True
    case.intake_version = 2
    case.inferred_fields = []
