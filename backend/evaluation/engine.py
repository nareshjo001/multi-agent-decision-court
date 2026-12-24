"""Run in a dedicated process. Scoped patches never touch a running app or its database."""
import asyncio
from contextlib import ExitStack
import json
from time import perf_counter
from unittest.mock import patch

from pydantic import BaseModel, ConfigDict
from typing import Literal

from app.main import app as _app  # initialize application modules without starting the server
from app.config import settings
from app.orchestration.court_orchestrator import CourtOrchestrator
from app.orchestration.routing import ReviewPlan
from app.services import provider_scope
from app.services.structured_output import extract_json_candidate
from app.services.llm_provider import LLMMessage
from .cases import as_case, key
from .gemini import GeminiTrial, MODEL as GEMINI
from .quota import Quota
from .meter import MODEL, OUTPUT, SECONDS, Meter, ROLES, OpenAITrial, Simulation


class Advice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_min_length=1)
    action: Literal["JUSTIFIED", "NOT_JUSTIFIED", "INSUFFICIENT_EVIDENCE",
                    "SIMPLER_ALTERNATIVE", "CONDITIONALLY_JUSTIFIED"]
    option: Literal["alt", "Current"] | None
    citations: list[str]
    reason: str
    risk: str
    alternative: str
    unknowns: list[str]
    next_test: str
    reversal: str


PROMPT = """Independent senior architect. Review the proposed change. Give the best case for
and against it. Check every claim, dependency, workload, conflicting or withdrawn reading and
hard limit. A failed hard limit rejects the proposal. Missing decisive proof requires more
evidence. Require a measured need over Current. Prefer a passing lower-effort alternative.
Never infer an unmeasured causal benefit. Identify the strongest objection, a useful next
test and exactly what would reverse the decision. Use only supplied data. Unprefixed
measurements concern the proposal. Select option alt or Current only for SIMPLER_ALTERNATIVE,
otherwise null. Cite decisive evidence as source:line, e.g. run:2 (one-based). Return just
a JSON object with this schema. """ + json.dumps(Advice.model_json_schema())


def parse_advice(content):
    a = Advice.model_validate_json(extract_json_candidate(content))
    if (a.action == "SIMPLER_ALTERNATIVE") != bool(a.option):
        raise ValueError("Option mismatch")
    return a.model_dump()


def references(p):
    return {f"{src}:{i}" for src, lines in p["sources"].items() for i in range(1, len(lines)+1)}


def local_answer(state):
    refs = sorted({f"{c['evidence_id']}:{c['location']['quote_line']}"
                   for row in state["checks"] for c in row["citations"]} |
                  {f"{c['evidence_id']}:{c['line']}"
                   for row in state["checks"] for c in row["context"]} |
                  {f"{ref['evidence_id']}:{ref['line']}"
                   for item in state.get("obligations", []) if (ref := item["citation"])})
    return dict(action=state["outcome"], option=state.get("selected_option_id"), citations=refs,
                reason=state["reason"], risk=state["objection"], alternative=state["alternatives"],
                unknowns=state["unknowns"], next_test=state["next_check"], reversal=state["reversal"])


def supported_numbers(packet, draft, local):
    """Only allow new numeric reasoning as verbatim, subject-qualified observations."""
    import re
    # A verified explanation can be replayed without treating generated prose as fact.
    if draft == local:
        return True
    for field in ("reason", "risk", "alternative", "unknowns", "next_test", "reversal"):
        value = draft.get(field, "")
        for text in value if isinstance(value, list) else [value]:
            if not re.search(r"\d", str(text)):
                continue
            ref = re.fullmatch(r"(.+) \(([^:()]+):([1-9]\d*)\)", str(text))
            if not ref or f"{ref[2]}:{ref[3]}" not in draft["citations"]:
                return False
            if packet["sources"][ref[2]][int(ref[3])-1] != ref[1]:
                return False
    return True


def checked(p, raw, local):
    # Always use the production decision policy. Retain the model's draft as unverified advice
    # only when its citations resolve to checked lines and the option and action agree.
    result = dict(local, method="C", calls=[], depends_on="A", fallback=True)
    a, b = raw["answer"], local["answer"]
    if a and b:
        refs = set(a["citations"])
        verified = set(b["citations"])
        extra = (refs & references(p)) - verified
        if extra:
            # Independently recheck the approved packet. A draft cannot extend the
            # evidence set or supply an obligation missing from the confirmed case.
            from app.decision_graph.obligations import resolve
            from app.decision_graph.checks import assess
            case = as_case(p)
            rechecked = {f"{ref['evidence_id']}:{ref['line']}" for item in resolve(case)
                         if (ref := item["citation"])}
            for target in [*case.claims, *case.requirements]:
                check = assess(case, "draft-check", target, case.evidence)
                rechecked.update(f"{c.evidence_id}:{c.location['quote_line']}" for c in check.citations)
            result["additional_references"] = {ref: "review required" if ref in rechecked
                                               else "unsupported" for ref in sorted(extra)}
        if (refs and refs == verified and refs <= references(p)
                and (a["action"], a["option"]) == (b["action"], b["option"])
                and supported_numbers(p, a, b)):
            result.update(fallback=False, advice=[a])
    result["ms"] = round(raw["ms"] + local["ms"], 3)
    return result


async def evaluate(p, method, wallet, token=None, *, omit=None, replay=None, prior=None):
    if method not in ("A", "B", "D", "E", "L", "assumptions", "critique") or (omit and omit not in ROLES):
        raise ValueError("Unknown method or optional role")
    if settings.ACCESS_MODE != "local" or settings.LLM_ALLOW_FALLBACK:
        raise ValueError("Use local mode without fallback")
    start = perf_counter()
    gemini = isinstance(wallet, Quota)
    model = GEMINI if gemini else MODEL
    if gemini and wallet.live != bool(token) and method not in ("B", "L"):
        raise ValueError("Gemini mode mismatch")
    trial = GeminiTrial if gemini else OpenAITrial
    backend = trial(model, token) if token else Simulation(model)
    case = as_case(p)
    case.review_mode = dict(A="verified", B="verified", L="verified", D="targeted", E="full",
                            assumptions="assumptions", critique="critique")[method]
    result = dict(case=key(p), method=method, omit=omit, answer=None, advice=[], roles={},
                  proposed=None, status="failed", calls=[])
    state = None
    with ExitStack() as stack:
        stack.enter_context(patch.multiple(settings, LLM_PROVIDER="openai" if token and not gemini else "custom",
                                           LLM_MODEL=model, LLM_MAX_RETRIES=0, LLM_OUTPUT_TOKENS=2000,
                                           LLM_CONTEXT_TOKENS=96000, LLM_RUN_TOKEN_LIMIT=100000,
                                           LLM_TIMEOUT_SECONDS=170 if gemini else 60, LLM_RUN_COST_LIMIT_USD=None,
                                           LLM_USD_PER_MILLION_TOKENS=None))
        stack.enter_context(patch.object(provider_scope, "get_llm_provider", return_value=backend))
        case.provider_scope = provider_scope.describe()
        view, scoped = provider_scope.for_review(case)
        client = Meter(scoped, wallet, p, replay)
        result["calls"] = client.calls
        if method == "B":
            stack.enter_context(patch("app.orchestration.routing.priorities", return_value=[]))
        if omit:
            original = ReviewPlan.run

            async def skip(plan, role, action, **kwargs):
                if role == omit:
                    plan.tasks[role].update(status="skipped", reason="Controlled omission")
                    return None
                return await original(plan, role, action, **kwargs)

            stack.enter_context(patch.object(ReviewPlan, "run", skip))
        try:
            async with asyncio.timeout(SECONDS):
                if method == "A":
                    reply = await client.generate_text([LLMMessage(role="system", content=PROMPT)],
                                                       max_tokens=OUTPUT)
                    result.update(answer=parse_advice(reply.content), status="complete")
                else:
                    court = CourtOrchestrator(client)
                    court.baseline = prior
                    run = await court.execute_court_session(view, run_id="bench-" + key(p) + method)
                    state = run.verdict.review
                    roles = {r: dict(status=t["status"], trigger=t["reason"]) for r, t in state["tasks"].items()}
                    failed = [r for r, t in roles.items() if t["status"] in ("failed", "blocked")]
                    advice = [x["text"] for x in state["opinions"]] + state["suggestions"]
                    result["disputes"] = [dict(objection=d["objection"], response=d["response"],
                                               concession=d["concession"]) for d in state["disputes"]]
                    result["opinions"] = state["opinions"]
                    result["suggestions"] = state["suggestions"]
                    if "judge" in client.answers and roles["judge"]["status"] == "complete":
                        parsed = json.loads(extract_json_candidate(client.answers["judge"].content))
                        result["judge_draft"] = parsed["verdict"]
                        advice.extend([parsed["summary_verdict_rationale"], *parsed.get("recommended_next_actions", [])])
                    result.update(answer=local_answer(state), proposed=state["proposed_verdict"],
                                  roles=roles, advice=advice, status="partial" if failed else "complete",
                                  failures=failed, attempts=[(x["role"], x["status"]) for x in state["calls"]])
        except Exception as exc:
            result["error"] = type(exc).__name__
    result["ms"] = round((perf_counter() - start)*1000, 3)
    if gemini and wallet.halted:
        result["status"] = "failed"
    return result, state, client.answers
