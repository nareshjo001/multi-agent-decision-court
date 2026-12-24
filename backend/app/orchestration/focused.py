"""One optional, unverified challenge against an already checked case version."""
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.evidence.doc_ingestion import Rejected, check_text, sanitize_untrusted_text
from app.services.llm_provider import LLMMessage, execute_structured_prompt

REASONING = re.compile(
    r"\b(because|therefore|causes?|guarantees?|improves?|faster|reduces?|always|independent\w*|"
    r"linear(?:ly)?|scalability|scal(?:e|es|ing)|extrapolat\w*|amdahl|little's law|consensus)\b", re.I)
ROLES = {"dependency": "assumption_auditor", "reasoning": "logic_analyst"}


def targets(case, obligations):
    options = [dict(kind="dependency", id=a["assumption_id"], statement=a["statement"])
               for a in obligations if a["blocking"]]
    options.extend(dict(kind="reasoning", id=c.claim_id, statement=c.statement)
                   for c in case.claims if REASONING.search(c.statement))
    return options


def selected_line(case, request):
    source = request.source
    if bool(source) == request.missing:
        raise Rejected("Choose one approved line or explicitly flag missing evidence.")
    if not source:
        return None
    item = next((e for e in case.evidence if e.evidence_id == source.evidence_id
                 and e.evidence_id in case.included_evidence_ids), None)
    if not item or item.metadata.get("snapshot") != source.snapshot:
        raise Rejected("The selected line is outside this review.")
    meta = item.metadata
    offset = source.line - (meta.get("line_start") or 1)
    lines = item.content.splitlines()
    if (not 0 <= offset < len(lines) or source.line > (meta.get("line_end") or 0)
            or not lines[offset].strip() or len(lines[offset]) > 1200):
        raise Rejected("Select a nonempty reviewed line of at most 1200 characters.")
    quote = sanitize_untrusted_text(lines[offset], preserve_spacing=True)
    if not quote.strip() or quote != lines[offset]:
        raise Rejected("The selected line cannot be shared as shown.")
    check_text(quote)
    return dict(**source.model_dump(), quote=quote)


def bind_challenge(case, req, review):
    request = req.challenge
    if (not case.confirmed or req.edits.model_fields_set or req.dependency_reviews
            or req.claim_sources is not None or req.assumption_ids is not None
            or req.complexity_reason or req.comparison_priority
            or sorted(req.included_evidence_ids) != sorted(case.included_evidence_ids)):
        raise Rejected("Review edits locally before requesting a challenge.")
    option = next((x for x in targets(case, review["obligations"])
                   if (x["kind"], x["id"]) == (request.kind, request.target_id)), None)
    if not option:
        raise Rejected("Choose an open dependency or a causal or scaling claim from this review.")
    check_text(request.cohort)
    check_text(option["statement"])
    ref = selected_line(case, request)
    if ref:
        for dep in review["obligations"]:
            proof = dep.get("citation")
            if (proof and proof["evidence_id"] == ref["evidence_id"] and proof["line"] == ref["line"]
                    and dep["assumption_id"] != request.target_id):
                raise Rejected("That proof belongs to another dependency.")
    case.review_mode = "challenge"
    case.challenge = request


class Advice(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True,
                              str_min_length=1, str_max_length=600)
    kind: Literal["dependency", "reasoning"]
    target_id: str
    reference: str | None
    hypothesis: str
    uncertainty: str
    test: str
    reversal: str


def repeats(local, proposed):
    # The response is already bound to one target. Preserve option names,
    # conditions, quantities, units and operators when comparing its action.
    def terms(text):
        tokens = re.findall(r"[^\W\d_]+\d*|[-+]?\d+(?:\.\d+)?|[<>]=?|[=/%≤≥]", text.casefold())
        return [x for x in tokens if x not in {"the", "a", "an", "please"}]

    expected, candidate = terms(local), terms(proposed)
    if not candidate or expected == candidate:
        return True
    return any(terms(sentence) == candidate for sentence in re.split(r"(?<=[.!?])\s+", local))


def demo(request, reference):
    dependency = request.kind == "dependency"
    return Advice(kind=request.kind, target_id=request.target_id, reference=reference,
                  hypothesis=("An untested group could behave differently." if dependency else
                              "A shared resource could explain the apparent change."),
                  uncertainty=("Coverage across groups is unknown." if dependency else
                               "A single sample cannot establish a scaling curve or a cause."),
                  test=("Repeat the same operation separately for each affected group." if dependency else
                        "Hold the input mix fixed and vary worker count while recording contention."),
                  reversal=("Withdraw the concern if every affected group passes the same check." if dependency else
                            "Reconsider if the effect repeats across worker counts with contention controlled."))


async def challenge(plan, verdict):
    case = plan.case
    request = case.challenge
    role = ROLES[request.kind]
    task = plan.tasks[role]
    choice = next((x for x in plan.court["challenge_targets"] if x["id"] == request.target_id
                   and x["kind"] == request.kind), None)
    info = dict(role=role, target=request.target_id, kind=request.kind, cohort=request.cohort,
                baseline=request.baseline, simulated=case.provider_scope.get("mode") == "DEMO",
                attempts=0, status="skipped", statement=choice["statement"] if choice else "")
    plan.court["challenge"] = info
    if not choice or task["status"] == "skipped":
        info["reason"] = "Target no longer eligible."
        return

    async def ask():
        ref = selected_line(case, request)
        info["source"] = ref
        reference = f"{ref['evidence_id']}:{ref['line']}" if ref else None
        if info["simulated"]:
            reply = demo(request, reference)
        else:
            client = plan.client(role)
            # Do not include the case header, provider history or other selected excerpts.
            client.header = dict(role=role, target_ids=[request.target_id])
            if ref:
                client.evidence_ids = [ref["evidence_id"]]
                client.ranges = [request.source.model_dump()]
            data = dict(target_id=request.target_id, kind=request.kind, statement=choice["statement"],
                        cohort=request.cohort, workload=case.workload, reference=reference,
                        excerpt=ref["quote"] if ref else None)
            instruction = ("Challenge this declared dependency for the affected cohort. Identify the missing coverage."
                           if request.kind == "dependency" else
                           "Test causal reasoning and extrapolation. Identify changing variables, shared resources, "
                           "sample count and a controlled comparison. One reading cannot establish a scaling curve.")
            messages = [LLMMessage(role="system", content=instruction +
                        " Give one hypothesis, explicit uncertainty, a discriminating test and an observable reversal. "
                        "Echo the exact kind, target_id and reference (null if absent). Never invent a reference, "
                        "threshold, verdict or measurement. No IDs or citations inside prose."),
                        LLMMessage(role="user", content=json.dumps(data, ensure_ascii=False))]
            reply = await execute_structured_prompt(client, messages, Advice, max_retries=0, max_tokens=900)
        if (reply.target_id, reply.kind, reply.reference) != (request.target_id, request.kind, reference):
            raise ValueError("Out-of-scope advice")
        parts = [reply.hypothesis, reply.uncertainty, reply.test, reply.reversal]
        for part in parts:
            check_text(part)
            if re.search(r"\b(?:[\w-]+:\d+|line\s+\d+|(?:ALT|E|C|REQ|ASM|CASE|RUN)-[\w-]+)\b", part, re.I):
                raise ValueError("Unbound reference in advice")
        return reply

    reply = await plan.run(role, ask)
    info["attempts"] = int(getattr(plan.provider, "sent", False))
    if reply is None:
        entry = next((c for c in plan.review.calls if c["role"] == role), {})
        status = getattr(plan.provider, "failure", None) or entry.get("status", "unavailable")
        if status == "complete":
            status = "invalid reference"
            entry["status"] = "invalid response"
        info.update(status="unavailable", reason=status)
        task["effect"] = f"Optional advice unavailable ({status}). Verified checks remain unchanged."
        return
    if repeats(verdict.review["next_check"], reply.test):
        info.update(status="suppressed", reason="Repeats the local test.")
        task["effect"] = info["reason"]
        return
    info.update(status="clarification", reason="Unverified. No independent gain established.",
                hypothesis=reply.hypothesis, uncertainty=reply.uncertainty, test=reply.test, reversal=reply.reversal)
    # Include statement and source in the text consumed by anonymous display adapters.
    source = (f"{reply.reference} · {info['source']['quote']}" if reply.reference else "Evidence missing")
    text = (f"Target — {info['statement']} · Group — {request.cohort} · {source}\n"
            f"Hypothesis — {reply.hypothesis}\nUncertainty — {reply.uncertainty}\n"
            f"Test — {reply.test}\nReconsider — {reply.reversal}")
    plan.court["opinions"].append(dict(role=role, target=request.target_id, status="UNVERIFIED", text=text))
    task["effect"] = info["reason"]
