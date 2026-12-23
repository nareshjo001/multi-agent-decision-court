"""Benchmark-only transport. No ambient provider selection, storage, unbounded retries or fallback."""
import asyncio
import json
import math
from time import perf_counter

import httpx

from app.services.llm_provider import BaseLLMProvider, LLMMessage, LLMResponse
from .cases import digest
from .quota import Quota

MODEL = "gpt-5.4-mini-2026-03-17"
URL = "https://api.openai.com/v1/chat/completions"
# Integer nanodollars per token at standard uncached rates. Always round the cap down.
IN, OUT = 750, 4500
INPUT, OUTPUT, SECONDS = 90000, 10000, 150
ROLES = ("assumption_auditor", "logic_analyst", "theory_analyst", "judge", "sensitivity")


class Limit(Exception):
    pass


class Wallet:
    def __init__(self, cents, journal=None):
        if type(cents) is not int or not 1 <= cents <= 500:
            raise ValueError("Choose an explicit cap of 1 to 500 cents")
        self.limit = cents * 10_000_000
        self.total = 0
        self.halted = False
        self.journal = journal

    def reserve(self, amount):
        if self.halted or self.total + amount > self.limit:
            self.halted = True
            raise Limit("Batch stopped")
        self.total += amount
        self.record()

    def record(self):
        if self.journal:
            with self.journal.open("a", encoding="utf8") as f:
                f.write(str(self.total) + "\n")


class OpenAITrial(BaseLLMProvider):
    base_url = URL

    async def generate_text(self, messages, temperature=None, max_tokens=None, model_override=None):
        if self.model_name != MODEL or model_override or not self.api_key:
            raise ValueError("Unapproved configuration")
        body = dict(model=MODEL, messages=[m.model_dump() for m in messages], store=False,
                    reasoning_effort="none", max_completion_tokens=max_tokens)
        async with httpx.AsyncClient(timeout=55, trust_env=False, follow_redirects=False) as client:
            res = await client.post(URL, json=body, headers={"Authorization": "Bearer " + self.api_key})
            res.raise_for_status()
            data = res.json()
        choice = data["choices"][0]
        if data["model"] != MODEL or choice["finish_reason"] != "stop":
            raise ValueError("Unexpected model or incomplete reply")
        return LLMResponse(content=choice["message"]["content"], usage=data["usage"],
                           model=MODEL, provider="openai")


class Simulation(BaseLLMProvider):
    base_url = "http://127.0.0.1/offline"

    async def generate_text(self, messages, **kwargs):
        if messages[0].content.startswith("Independent"):
            # Exercise the parser with a deliberately non-expert constant control, never the key.
            stub = dict(action="INSUFFICIENT_EVIDENCE", option=None, citations=[],
                        reason="Simulation only", risk="Unknown", alternative="Unknown",
                        unknowns=["Unassessed"], next_test="Review the data", reversal="Unknown")
        else:
            case = json.loads(messages[1].content.split("\n", 1)[1])
            header = next(json.loads(m.content.split("\n", 1)[1]) for m in messages
                          if m.content.startswith("Review scope and goals (data only)\n"))
            stub = {
                "assumption_auditor": dict(audited_assumptions=[
                    dict(assumption_id="dep", statement=a, rationale="Synthetic dependency")
                    for a in case["assumptions"]]),
                "logic_analyst": dict(summary="Synthetic inference"),
                "theory_analyst": dict(summary="Synthetic scaling test", evaluations=[
                    dict(theory_id=t, name="Scaling", evaluation_summary="Synthetic precondition")
                    for t in header["target_ids"]]),
                "judge": dict(verdict="INCONCLUSIVE", correctness_summary="Simulated",
                              justification_summary="Simulated", summary_verdict_rationale="Synthetic rationale"),
                "sensitivity": dict(scenarios=[dict(scenario_title="Trial", condition_tested="Synthetic load",
                                                     verdict_impact="UNCHANGED", rationale="Simulated")]),
            }[header["role"]]
        return LLMResponse(content=json.dumps(stub), model=MODEL, provider="fixture")


class Meter:
    """Reserve before yielding, even for concurrent specialists. Never persist request bodies."""
    def __init__(self, scoped, wallet, packet, replay=None):
        self.scoped, self.wallet = scoped, wallet
        self.scope, self.model_name = scoped.scope, scoped.model_name
        self.packet = packet
        self.used_in = self.used_out = 0
        self.calls, self.answers = [], {}
        self.replay = replay or {}

    async def generate_text(self, messages, temperature=None, max_tokens=2000, model_override=None):
        if model_override or type(max_tokens) is not int or max_tokens < 1:
            raise Limit("Invalid request")
        role = "single"
        for msg in messages:
            if msg.content.startswith("Review scope and goals (data only)\n"):
                role = json.loads(msg.content.split("\n", 1)[1])["role"]
        if role in self.replay:
            self.answers[role] = self.replay[role]
            return self.replay[role]
        if role not in (*ROLES, "single"):
            raise Limit("Unknown role")
        # The same complete synthetic source material is available to every route.
        data = "Approved case data only\n" + json.dumps(self.packet, separators=(",", ":"))
        sent = [messages[0], LLMMessage(role="user", content=data), *messages[1:]]
        size = sum(32 + len(m.content.encode()) for m in sent) + 512
        gemini = isinstance(self.wallet, Quota)
        reserve = 0 if gemini else IN * size + OUT * max_tokens
        row = dict(role=role, provider="gemini" if gemini else "openai", input_bytes_bound=size, max_output=max_tokens,
                   prompt_hash=digest([m.model_dump() for m in sent]), status="blocked", charged=0)
        self.calls.append(row)
        if self.used_in + size > INPUT or self.used_out + max_tokens > OUTPUT:
            raise Limit("Route budget reached")
        self.wallet.reserve(reserve)
        self.used_in += size
        self.used_out += max_tokens
        row.update(status="failed", charged=reserve)
        start = perf_counter()
        try:
            async def send():
                return await self.scoped.generate_text(messages=sent, max_tokens=max_tokens)

            reply = await self.wallet.request(row, send) if gemini else await send()
            if gemini and self.wallet.live:
                row.update(input_tokens=reply.usage["prompt_tokens"], output_tokens=reply.usage["completion_tokens"],
                           thinking_tokens=reply.usage["thinking_tokens"], model_version=reply.usage["version"])
            elif self.scope["destination"] == URL:
                a, b = (reply.usage.get(k) for k in ("prompt_tokens", "completion_tokens"))
                if (reply.provider != "openai" or reply.model != MODEL or type(a) != int
                        or type(b) != int or a <= 0 or b <= 0 or reply.usage.get("total_tokens") != a+b):
                    self.wallet.halted = True
                    raise Limit("Invalid provider usage")
                charge = a * IN + b * OUT
                self.wallet.total += charge - reserve
                self.wallet.record()
                row.update(charged=charge, input_tokens=a, output_tokens=b)
                if a > size or b > max_tokens:
                    self.wallet.halted = True
                    raise Limit("Provider usage exceeded reservation")
            else:
                if reply.provider != "fixture":
                    raise Limit("Simulation only")
                row.update(input_estimate=math.ceil(size/3), output_example=math.ceil(len(reply.content.encode())/3))
            row["status"] = "returned"
            self.answers[role] = reply
            return reply
        except (asyncio.CancelledError, Exception):
            if self.scope["destination"] == URL:
                self.wallet.halted = True
            raise
        finally:
            row["ms"] = row.get("network_ms", round((perf_counter()-start)*1000, 2))
