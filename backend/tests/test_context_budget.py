"""A10–A12. All measurements, decisions and provider calls are synthetic."""
import asyncio
import json

import httpx
import pytest
from pydantic import BaseModel

from app.agents.risk_analyst import RiskAssessmentItem
from app.config import settings
from app.decision_graph.checks import assess
from app.decision_graph.context import ContextSelector
from app.decision_graph.graph_engine import DecisionGraph
from app.decision_graph.review import GraphReview
from app.evidence.doc_ingestion import DocumentChunk, DocumentParser
from app.main import app
from app.rag.retrieval import BM25Retriever
from app.schemas.entities import Claim, DecisionCase, Requirement
from app.services.call_budget import BudgetError, RunBudget, TaskProvider
from app.services.llm_provider import (
    LLMMessage, LLMResponse, execute_structured_prompt, get_llm_provider,
)
from app.services.provider_scope import ScopedProvider, describe
from app.services.structured_output import parse_float_safe


def item(text, name):
    return DocumentParser.parse_file(text.encode(), name + ".txt")[0].to_evidence()


def example():
    linked = item("First test\nSpend = 8", "linked")
    contrary = item("Other run\nCost = 15", "unexpected")
    duplicate = item("Spend = 8", "duplicate")
    other = item("Unrelated design notes", "noise")
    hidden = item("Cost = 42", "withheld")
    return DecisionCase(
        review_mode="full",
        problem="Search performance", proposed_decision="Add cache", intake_version=2,
        confirmed=True, version=4, case_id="CASE-demo",
        claims=[Claim(claim_id="C-price", statement="Cost <= 10", source_evidence_ids=[linked.evidence_id])],
        constraints=[Requirement(req_id="R-distant", description="Throughput >= 250 RPS")],
        evidence=[linked, contrary, duplicate, other, hidden],
        included_evidence_ids=[e.evidence_id for e in (linked, contrary, duplicate, other)],
    )


def review(case):
    return GraphReview(case, "RUN-demo", DecisionGraph.from_case(case))


def test_a10_corpus_updates():
    chunks = [DocumentChunk(str(i), "source", text) for i, text in enumerate(
        ["cost ceiling", "cost cost for peak traffic", "latency regression after release", "unrelated"])]
    one, many = BM25Retriever(), BM25Retriever()
    one.index_chunks(chunks)
    many.index_chunks(chunks[:2])
    many.index_chunks([])
    many.index_chunks(chunks[2:])
    assert one.avg_doc_len == many.avg_doc_len == 3
    assert one.idf == many.idf and one.retrieve("cost latency") == many.retrieve("cost latency")
    many.remove_chunks({"2"})
    assert not many.retrieve("latency") and "latency" not in many.idf
    many.remove_chunks({"0", "1", "3"})
    assert not many.chunks and not many.avg_doc_len
    many.index_chunks(chunks)
    assert many.retrieve("cost") == one.retrieve("cost")


def test_a10_same_budget_and_reviewer(capsys):
    case = example()
    state = review(case)
    linked, contrary, duplicate, noise, hidden = case.evidence
    assert hidden.evidence_id not in state.sources
    selector = ContextSelector(case, state.graph, state.sources)
    claim = case.claims[0]
    assert contrary.evidence_id not in state.graph.selection(claim.claim_id)["evidence_ids"]
    for keyword in (True, False):
        selection, packets = selector.select(claim, keyword_only=keyword)
        pool = [e for p in packets for e in p]
        result = assess(case, "RUN-demo", claim, pool)
        assert hidden.evidence_id not in json.dumps(selection)
        assert noise.evidence_id not in selection["evidence_ids"]
        assert selection["hard_ids"] == ["R-distant"]
        assert selection["limit"] == settings.LLM_CONTEXT_TOKENS
        assert len(result.citations) == (1 if keyword else 2)
        assert [c.relation for c in result.citations].count("CONTRADICTS") == 1
        assert all(c.location["quote_line"] == 2 for c in result.citations)
        with capsys.disabled():
            print("A10", selection["rules"], "passages", len(result.citations), "of 2, contradictions 1,",
                  "irrelevant 0, missing constraints 0, estimated input", selection["input_estimate"])
    assert any(e["reason"] == "duplicate passage" for e in selection["excluded"])
    assert any("INFORMS" in p and "REQUIRES R-distant" in p for p in selection["paths"])
    state.merge(state.assessments(True), True)
    assert state.rows[0]["conflict"] and state.rows[0]["status"] == "UNKNOWN"
    assert not state.errors
    assert not any(e.strength for e in case.evidence)
    case.version += 1
    case.included_evidence_ids.remove(contrary.evidence_id)
    after = review(case)
    assert contrary.evidence_id not in json.dumps(after.state())
    assert after.selection["C-price"]["scope"]["version"] == 5
    assert state.selection["C-price"]["scope"]["version"] == 4


def test_a10_independent_contrary_alias_and_graph_scope():
    case = example()
    case.evidence[1].content = "Budget = 11"
    case.claims.append(Claim(claim_id="C-sibling", statement="Unrelated", source_evidence_ids=[
        case.evidence[3].evidence_id]))
    case.evidence[1].metadata.update(revision="v2", environment="prod", workload="peak", observed_at="2026-05-02")
    case.evidence[0].metadata.update(revision="v1", environment="test", workload="idle", observed_at="2026-04-01")
    state = review(case)
    record = state.selection["C-price"]
    assert case.evidence[3].evidence_id not in record["evidence_ids"]
    assert any(p["reason"] == ["counter-search", "exact measurement"] for p in record["included"])
    assert len(record["flags"]) == 4
    assert any(not c.meets for c in state.assessments(True)[0].citations)


def test_a11_split_recombine_and_recheck(monkeypatch):
    case = example()
    monkeypatch.setattr(settings, "LLM_OUTPUT_TOKENS", 200)
    monkeypatch.setattr(settings, "LLM_CONTEXT_TOKENS", 1550)
    state = review(case)
    record = state.selection["C-price"]
    assert not state.errors and len(record["batches"]) == 2
    assert all(b["input_estimate"] + 200 <= 1550 for b in record["batches"])
    results = state.assessments(True)
    state.merge(results, True)
    assert state.rows[0]["conflict"] and not state.errors
    second = review(case)
    partial = second.assessments(True)
    partial[0].citations.pop()
    second.merge(partial, True)
    assert second.errors
    monkeypatch.setattr(settings, "LLM_CONTEXT_TOKENS", 350)
    blocked = review(case)
    assert blocked.errors and "hard constraints" in blocked.errors[0]
    assert blocked.selection["C-price"]["hard_ids"] == ["R-distant"]
    assert any(r["reason"] == "context budget" for r in blocked.selection["C-price"]["excluded"])


@pytest.mark.asyncio
async def test_a11_api_six_targets_unlinked_conflict_and_tiny_limit(monkeypatch, research_api):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            decision = await client.post("/api/cases", json={
                "problem": "Slow search", "proposed_decision": "Cache", "claims": ["Cost <= 10"],
                "hard_requirements": [f"Cost <= {i}" for i in range(8, 14)]})
            path = "/api/cases/" + decision.json()["case_id"]
            for name, data in [("one.txt", b"Cost = 8"), ("two.txt", b"Cost = 15"),
                               ("private.txt", b"Cost = 500")]:
                assert (await client.post(path + "/upload", files={"file": (name, data)})).status_code == 200
            draft = (await client.get(path)).json()["data"]
            ids = [e["evidence_id"] for e in draft["evidence"]]
            approved = await client.post(path + "/confirm", json={
                "version": draft["version"], "review_mode": "full", "included_evidence_ids": ids[:2], "claim_sources": [ids[:1]],
                "provider_scope": (await client.get("/api/health")).json()["provider_scope"]})
            assert approved.status_code == 200
            trial = (await client.post(path + "/court/start")).json()
            record = trial["verdict"]["review"]
            assert len(record["checks"]) == 7 and record["checks"][0]["conflict"]
            assert record["outcome"] == "NOT_JUSTIFIED"
            assert ids[2] not in json.dumps(record)
            assert all(len(c["hard_ids"]) == 6 and c["mode"] == "DEMO" and
                       c["usage_source"] == "estimate" for c in record["calls"])
            assert record["calls"][-1]["role"] == "sensitivity"
            assert (await client.get(path + "/verdict")).json()["verdict"]["review"] == record
            monkeypatch.setattr(settings, "LLM_CONTEXT_TOKENS", 40)
            assert (await client.post(path + "/court/start")).status_code == 503
            partial = (await client.get(path + "/findings")).json()["review"]
            assert partial["errors"] and not partial["calls"]
            assert (await client.get(path + "/runs")).json()["runs"][0]["status"] == "INCOMPLETE"
            assert (await client.post(path + "/review", json={"notes": "approve"})).status_code == 409
            print("A11", trial["run_id"], "verified 7 targets, 6 mandatory, hidden source excluded, tiny limit blocked")


class Row(BaseModel):
    target: str


class Batch(BaseModel):
    results: list[Row]


IDS = list("abcdef")
FULL = json.dumps({"results": [{"target": key} for key in IDS]})


class Transport:
    model_name = "primary"
    base_url = "https://approved.invalid/test"

    def __init__(self, replies, reported=True):
        self.replies, self.calls = iter(replies), []
        self.reported = reported

    async def generate_text(self, **kwargs):
        self.calls.append(kwargs)
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, LLMResponse):
            return reply
        return LLMResponse(content=reply, provider="stub", model="primary",
                           usage={"total_tokens": 75, "private": "ignore"} if self.reported else {})


async def invoke(provider, **kw):
    return await execute_structured_prompt(provider, [LLMMessage(role="user", content="Review")],
                                           Batch, coverage=("results", "target", IDS), **kw)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [FULL[:-2], FULL[:-1], FULL[:55],
    json.dumps({"results": [{"target": k} for k in "abcde"]}),
    repr({"results": [{"target": k} for k in "abcdee"]}),
    repr({"results": [{"target": k} for k in "abcdex"]}),
    LLMResponse(model="x", provider="stub", content=FULL, raw_response={"choices": [{"finish_reason": "length"}]}),
])
async def test_a12_truncated_or_wrong_ids(bad, monkeypatch):
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 0)
    fake = Transport([bad, FULL])
    with pytest.raises(ValueError, match="invalid response"):
        await invoke(fake)
    assert len(fake.calls) == 1


@pytest.mark.asyncio
async def test_a12_limits_fallback_and_usage(monkeypatch):
    for key, value in dict(LLM_TIMEOUT_SECONDS=7, TEMPERATURE=0.43, LLM_OUTPUT_TOKENS=700,
                           LLM_MAX_RETRIES=2, LLM_ALLOW_FALLBACK=True, LLM_PROVIDER="openai",
                           FALLBACK_LLM_MODEL="backup").items():
        monkeypatch.setattr(settings, key, value)
    for name in ("openrouter", "huggingface", "openai", "custom"):
        assert get_llm_provider(name).timeout == 7
    with pytest.raises(ValueError):
        get_llm_provider("typo")
    fake = Transport([RuntimeError("hidden error"), FULL[:-3], FULL.replace("}", ",}")])
    scope = describe(fake)
    assert scope["fallback"] == "backup"
    calls = []
    provider = TaskProvider(ScopedProvider(fake, scope), RunBudget(calls), example(), "tester", IDS)
    timeouts = []
    original = asyncio.wait_for

    async def clock(coro, timeout):
        timeouts.append(timeout)
        return await original(coro, timeout)

    monkeypatch.setattr(asyncio, "wait_for", clock)
    result = await invoke(provider)
    assert len(result.results) == 6 and timeouts == [7, 7, 7]
    assert [call["model_override"] for call in fake.calls] == [None, None, "backup"]
    assert [call["status"] for call in calls] == ["provider error", "invalid response", "complete"]
    assert calls[-1]["usage"] == {"total_tokens": 75}
    assert calls[-1]["usage_source"] == "provider"
    assert "hidden error" not in json.dumps(calls)
    for call in fake.calls:
        assert call["temperature"] == 0.43 and call["max_tokens"] == 700
        sent = str(call["messages"])
        assert "at most 5" not in sent and "R-distant" in sent and "Add cache" in sent
    with pytest.raises(ValueError, match="Unconfirmed"):
        await invoke(provider, fallback_model="elsewhere")
    fake.base_url = "https://changed.invalid/test"
    with pytest.raises(ValueError):
        await provider.generate_text(messages=[], model_override="backup")
    assert len(fake.calls) == 3


@pytest.mark.asyncio
async def test_a12_seven_second_timeout(monkeypatch):
    monkeypatch.setattr(settings, "LLM_TIMEOUT_SECONDS", 7)
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 0)
    cancelled = asyncio.Event()

    class Slow:
        model_name = "synthetic"

        async def generate_text(self, **kwargs):
            try:
                await asyncio.sleep(30)
            finally:
                cancelled.set()

    started = asyncio.get_running_loop().time()
    with pytest.raises(ValueError, match="timeout"):
        await invoke(Slow())
    elapsed = asyncio.get_running_loop().time() - started
    assert 6.9 <= elapsed < 12 and cancelled.is_set()
    print(f"A12 cancelled slow provider at {elapsed:.2f} s")


@pytest.mark.asyncio
async def test_a12_limits_shared_across_roles(monkeypatch):
    fake = Transport([FULL, FULL], reported=False)
    calls = []
    ledger = RunBudget(calls)
    provider = TaskProvider(fake, ledger, example(), "investigate", IDS)
    await invoke(provider)
    assert calls[0]["usage_source"] == "estimate" and not calls[0].get("usage")
    monkeypatch.setattr(settings, "LLM_RUN_TOKEN_LIMIT", ledger.charged + 1)
    with pytest.raises(BudgetError, match="token limit"):
        await invoke(TaskProvider(fake, ledger, example(), "judge", IDS))
    monkeypatch.setattr(settings, "LLM_RUN_TOKEN_LIMIT", 200000)
    monkeypatch.setattr(settings, "LLM_RUN_COST_LIMIT_USD", 0.001)
    monkeypatch.setattr(settings, "LLM_USD_PER_MILLION_TOKENS", None)
    with pytest.raises(BudgetError, match="rate"):
        await invoke(provider)
    monkeypatch.setattr(settings, "LLM_USD_PER_MILLION_TOKENS", 20)
    with pytest.raises(BudgetError, match="cost limit"):
        await invoke(provider)
    assert len(fake.calls) == 1 and all(c["status"] == "blocked" for c in calls[1:])


@pytest.mark.asyncio
async def test_a12_live_never_becomes_demo(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "custom")
    fake = Transport([LLMResponse(content=FULL, provider="mock", model="demo")])
    scoped = ScopedProvider(fake, describe(fake))
    with pytest.raises(BudgetError, match="simulated"):
        await invoke(scoped)
    assert len(fake.calls) == 1


@pytest.mark.parametrize("raw, expected", [("1%", .01), ("0.5%", .005), ("50 percent", .5),
                                            ("100%", 1), (0.2, .2), ("0%", 0)])
def test_a12_percentage(raw, expected):
    assert parse_float_safe(raw) == expected
    assert RiskAssessmentItem(risk_id="r", description="load", probability=raw).probability == expected


@pytest.mark.parametrize("raw", ["30", 42, "1/3", "-1%", "101%", "5 to 8", True, "1 ms"])
def test_a12_ambiguous_scores(raw):
    with pytest.raises(ValueError, match="Ambiguous"):
        parse_float_safe(raw)


def test_a12_convert_compatible_units_only():
    case = example()
    case.workload = "300 RPS"
    claim = Claim(statement="p95 latency <= 200 ms")
    ev = item("p95 latency = 0.18 s", "timer")
    ev.metadata.update(origin="measurement", methodology="fixed replay", environment="lab",
                       observed_at="2025-01-01", time_window="10 min", percentile="p95", workload="300 RPS", units="s")
    check = assess(case, "run", claim, [ev])
    assert check.citations[0].meets and float(check.citations[0].value) == 180
    ev.metadata["units"] = "ms"
    assert not assess(case, "run", claim, [ev]).citations


@pytest.mark.asyncio
async def test_a12_duplicate_result_field_and_overreported_usage(monkeypatch):
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 0)
    with pytest.raises(ValueError, match="invalid response"):
        await invoke(Transport(['{"results": [], ' + FULL[1:]]))
    fake = Transport([FULL])
    ledger = RunBudget([])
    await invoke(TaskProvider(fake, ledger, example(), "tester", IDS))
    assert ledger.charged == 75
    over = LLMResponse(model="primary", provider="stub", content=FULL, usage={"total_tokens": 500000})
    with pytest.raises(BudgetError, match="reported usage"):
        await invoke(TaskProvider(Transport([over]), ledger, example(), "tester", IDS))


@pytest.mark.asyncio
async def test_a12_approval_does_not_authorize_a_new_model(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 0)
    monkeypatch.setattr(settings, "LLM_ALLOW_FALLBACK", False)
    fake = Transport([FULL])
    scope = describe(fake)
    assert "fallback" not in scope
    monkeypatch.setattr(settings, "LLM_ALLOW_FALLBACK", True)
    with pytest.raises(ValueError):
        await invoke(ScopedProvider(fake, scope))
    assert not fake.calls


@pytest.mark.asyncio
async def test_a11_late_advisory_limit_preserves_verified_result(monkeypatch):
    from app.orchestration.court_orchestrator import CourtOrchestrator, IncompleteCourt
    from app.services.llm_provider import MockLLMProvider

    run = CourtOrchestrator(MockLLMProvider("synthetic"))
    first = await run.execute_court_session(example(), "RUN-fits")
    calls = first.verdict.review["calls"]
    assert all(c["scope"]["version"] == 4 and c["target_ids"] for c in calls)
    judge = next(c for c in calls if c["role"] == "judge")
    assert len(judge["source_ranges"]) == 2
    monkeypatch.setattr(settings, "LLM_RUN_TOKEN_LIMIT",
                        sum(c["input_estimate"] + c["output_reserve"] for c in calls) - 1)
    retained = (await run.execute_court_session(example(), "RUN-stop")).verdict.review
    assert retained["calls"][-1]["status"] == "blocked"
    assert retained["outcome"] == first.verdict.review["outcome"]
    assert retained["checks"] and retained["tasks"]["policy"]["status"] == "complete"
    assert retained["tasks"][retained["calls"][-1]["role"]]["status"] == "failed"


def test_a10_new_version_and_overlapping_passages():
    case = example()
    case.included_evidence_ids = [case.evidence[0].evidence_id]
    old = review(case)
    assert len(old.assessments(True)[0].citations) == 1
    added = item("Spend = 8\nCost = 12", "added")
    case.version += 1
    case.evidence.append(added)
    case.included_evidence_ids.append(added.evidence_id)
    latest = review(case)
    assert len(latest.assessments(True)[0].citations) == 2
    assert len(old.assessments(True)[0].citations) == 1
    assert latest.selection["C-price"]["scope"]["version"] == 5
    assert old.selection["C-price"]["scope"]["version"] == 4
