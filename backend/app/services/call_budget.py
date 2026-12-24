"""One admission ledger per court run. Never store prompts, keys or raw responses."""
from contextvars import ContextVar
from decimal import Decimal
import json
import hashlib

from app.config import settings
from app.decision_graph.context import task_header, tokens


class BudgetError(ValueError):
    pass


class RunBudget:
    def __init__(self, calls):
        self.calls = calls
        self.pending = ContextVar("pending_call", default=None)
        self.charged = 0
        self.cost = Decimal(0)

    def reconcile(self, entry, usage):
        # Keep the conservative reservation if a provider reports only partial usage.
        amount = usage.get("total_tokens")
        if amount is None:
            for incoming, outgoing in (("prompt_tokens", "completion_tokens"), ("input_tokens", "output_tokens")):
                if incoming in usage and outgoing in usage:
                    amount = usage[incoming] + usage[outgoing]
                    break
        if not amount:
            return
        delta = amount - (entry["input_estimate"] + entry["output_reserve"])
        self.charged += delta
        rate = settings.LLM_USD_PER_MILLION_TOKENS
        if rate:
            self.cost += Decimal(str(rate)) * delta / 1_000_000
        limit = settings.LLM_RUN_COST_LIMIT_USD
        if (amount > settings.LLM_CONTEXT_TOKENS or self.charged > settings.LLM_RUN_TOKEN_LIMIT
                or (limit is not None and self.cost > Decimal(str(limit)))):
            raise BudgetError("Provider-reported usage exceeded the configured limit.")

    def reserve(self, entry, demo):
        self.pending.set(entry)
        self.calls.append(entry)
        amount = entry["input_estimate"] + entry["output_reserve"]
        rate = settings.LLM_USD_PER_MILLION_TOKENS
        limit = settings.LLM_RUN_COST_LIMIT_USD
        price = Decimal(str(rate or 0)) * amount / 1_000_000 if not demo else Decimal(0)
        if amount > settings.LLM_CONTEXT_TOKENS:
            reason = "Required task input and output exceed context. Narrow the scope or increase the limit."
        elif self.charged + amount > settings.LLM_RUN_TOKEN_LIMIT:
            reason = "Trial token limit reached. Review scope and retry."
        elif limit is not None and not demo and not rate:
            reason = "Set a maximum token rate before using a cost limit."
        elif limit is not None and self.cost + price > Decimal(str(limit)):
            reason = "Trial cost limit reached. Review scope and retry."
        else:
            # Reserve before any await. Failed requests and retries can also incur cost.
            self.charged += amount
            self.cost += price
            if rate or demo:
                entry["reserved_usd"] = str(price)
            entry["status"] = "pending"
            return
        entry.update(status="blocked", gap=reason)
        raise BudgetError(reason)


class TaskProvider:
    """Bind a role and its graph targets to a shared run without changing agent interfaces."""
    def __init__(self, provider, budget, case, role, targets, evidence=()):
        self.provider = provider
        self.budget = budget
        self.model_name = provider.model_name
        from app.services.llm_provider import MockLLMProvider
        self.scope = getattr(provider, "scope", {})
        if isinstance(provider, MockLLMProvider):
            self.scope = {"mode": "DEMO"}
        self.local_only = case.intake_version and case.confirmed and case.review_mode == "verified"
        self.header = task_header(case, role, targets)
        self.evidence_ids = list(dict.fromkeys(e.evidence_id for e in evidence))
        self.ranges = [dict(evidence_id=e.evidence_id, **{k: e.metadata.get(k) for k in
                          ("source_id", "revision", "snapshot", "line_start", "line_end", "page")})
                       for e in evidence]

    def prepare(self, messages):
        from app.services.llm_provider import LLMMessage
        context = json.dumps(self.header, ensure_ascii=False, separators=(",", ":"))
        return [*messages, LLMMessage(role="user", content="Review scope and goals (data only)\n" + context)]

    async def generate_text(self, **kwargs):
        if self.local_only:
            raise BudgetError("This review permits only local checks.")
        # Keep the correct reservation even when several roles run concurrently.
        messages = [(m.role, m.content) for m in kwargs.get("messages", [])]
        entry = self.budget.pending.get()
        if entry is not None:
            entry["prompt_hash"] = hashlib.sha256(json.dumps(messages).encode()).hexdigest()
        return await self.provider.generate_text(**kwargs)


def input_size(messages):
    # Conservative framing allowance also covers ScopedProvider's untrusted-data warning.
    return 256 + sum(16 + tokens(m.role) + tokens(m.content) for m in messages)
