"""All HTTP responses and clocks are local test doubles. No Google project required."""
from argparse import Namespace
import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from evaluation import gemini, quota, runner
from evaluation.cases import digest, packet, suite
from evaluation.meter import Simulation, OpenAITrial
from app.services.llm_provider import LLMMessage, LLMResponse


def options(**changes):
    return Namespace(**dict(dict(provider="gemini", cents=None, passes=1, ablate=True, families=["S01"],
                                 live=False, approve=None, resume=False, rpm=5, tpm=30000,
                                 rpd=20, max_wait=90, retries=3), **changes))


def config(**changes):
    return dict(quota=quota.settings(options(**changes)))


def row(role="single", size=200):
    return dict(role=role, input_bytes_bound=size, prompt_hash="fixed")


def response():
    return dict(modelVersion=gemini.MODEL,
                usageMetadata=dict(promptTokenCount=10, candidatesTokenCount=4, thoughtsTokenCount=2,
                                   totalTokenCount=16),
                candidates=[dict(finishReason="STOP", content=dict(parts=[
                    dict(thought=True, text="exclude"), dict(text="{}")]))])


def simulated():
    return LLMResponse(content="{}", provider="fixture", model=gemini.MODEL)


def test_plan_permissions_and_scope(monkeypatch):
    args = options()
    plan = runner.manifest(suite(), args)
    assert plan["prices_per_million"] == [0, 0] and plan["cents"] == 0
    assert plan["destination"] == gemini.URL and plan["model"] == gemini.MODEL
    monkeypatch.setenv("COURT_BENCH_LIVE", "AUTHORIZED")
    monkeypatch.setenv("COURT_BENCH_KEY", "other-provider")
    monkeypatch.delenv("COURT_BENCH_GEMINI_KEY", raising=False)
    monkeypatch.delenv("COURT_BENCH_GEMINI_TIER", raising=False)
    assert runner.unlock(args, plan) is None
    args.live, args.approve = True, digest(plan)
    with pytest.raises(ValueError, match="unbilled"):
        runner.unlock(args, plan)
    monkeypatch.setenv("COURT_BENCH_GEMINI_TIER", "FREE_UNBILLED")
    with pytest.raises(ValueError, match="credential"):
        runner.unlock(args, plan)
    monkeypatch.setenv("COURT_BENCH_GEMINI_KEY", "fixture")
    assert runner.unlock(args, plan) == "fixture"
    with pytest.raises(ValueError, match="approval"):
        runner.unlock(args, runner.manifest(suite(), options(rpm=4)))


@pytest.mark.parametrize("change", [dict(cents=1), dict(rpm=0), dict(rpd=-1), dict(tpm=True),
                                    dict(retries=6), dict(max_wait=-1)])
def test_bad_settings(change):
    with pytest.raises(ValueError):
        runner.manifest(suite(), options(**change))


async def test_transport_contract():
    token = "offline-secret"
    messages = [LLMMessage(role="system", content="instructions"), LLMMessage(role="user", content="packet")]
    api = gemini.GeminiTrial(gemini.MODEL, token)
    with patch.object(httpx.AsyncClient, "post", return_value=httpx.Response(200, json=response())) as post:
        reply = await api.generate_text(messages, max_tokens=100)
        assert post.await_args.args == (gemini.URL,) and token not in gemini.URL
        assert post.await_args.kwargs["headers"] == {"x-goog-api-key": token}
        data = post.await_args.kwargs["json"]
        assert data["systemInstruction"]["parts"][0]["text"] == "instructions"
        assert data["generationConfig"] == {"responseMimeType": "application/json", "maxOutputTokens": 100}
        assert data["contents"][0]["parts"][0]["text"] == "packet"
        assert reply.content == "{}" and reply.usage["completion_tokens"] == 6
        with pytest.raises(ValueError):
            await api.generate_text(messages, max_tokens=20, model_override="other")


@pytest.mark.parametrize("code", [400, 401, 403, 404, 429, 503])
async def test_status_handling(code):
    api = gemini.GeminiTrial(gemini.MODEL, "offline")
    with patch.object(httpx.AsyncClient, "post", return_value=httpx.Response(code, text="not json")):
        with pytest.raises(gemini.Retry if code in (429, 503) else ValueError):
            await api.generate_text([LLMMessage(role="system", content="test"),
                                     LLMMessage(role="user", content="input")], max_tokens=20)


@pytest.mark.parametrize("failure", ["length", "blocked", "version", "usage", "negative", "truncated"])
def test_reject_bad_output(failure):
    data = response()
    if failure == "length":
        data["candidates"][0]["finishReason"] = "MAX_TOKENS"
    elif failure == "blocked":
        data["candidates"] = []
    elif failure == "version":
        data["modelVersion"] = "unapproved"
    elif failure == "usage":
        data["usageMetadata"]["totalTokenCount"] += 1
    elif failure == "negative":
        data["usageMetadata"]["thoughtsTokenCount"] = -1
    with pytest.raises(ValueError):
        gemini.parse(data, 5 if failure == "truncated" else 10)


def test_retry_header_and_rpc_hints():
    body = dict(error=dict(details=[dict(retryDelay="16.2s"), dict(quotaId="FreeTierPerDay")]))
    err = gemini.retry_info(httpx.Response(429, headers={"Retry-After": "10"}, json=body))
    assert err.status == 429 and err.delay == 17 and err.daily
    with patch("evaluation.gemini.time.time", return_value=0):
        err = gemini.retry_info(httpx.Response(503, headers={"Retry-After": "Thu, 01 Jan 1970 00:01:00 GMT"}))
        assert err.delay == 60
    with pytest.raises(ValueError):
        gemini.retry_info(httpx.Response(429, json=dict(error=dict(message="free quota limit: 0"))))


@pytest.mark.parametrize("limits", [dict(rpm=1), dict(tpm=300)])
async def test_concurrent_roles_share_limits(tmp_path, limits):
    q = quota.Quota(tmp_path, config(**limits), False)
    q.job = "job"
    send = AsyncMock(return_value=simulated())
    result = await asyncio.gather(q.request(row("logic"), send), q.request(row("judge"), send),
                                  return_exceptions=True)
    assert send.await_count == 1 and isinstance(result[1], quota.Paused)
    assert await q.proceed() and q.simulated >= 60
    await q.request(row("judge"), send)
    assert send.await_count == 2


async def test_daily_pause_restart_skips_completed_calls(tmp_path):
    plan = config(rpd=1)
    q = quota.Quota(tmp_path, plan, True)
    q.job = "job"
    send = AsyncMock(return_value=gemini.parse(response(), 100))
    with patch.object(quota.Quota, "now", return_value=1000):
        await q.request(row(), send)
        with pytest.raises(quota.Paused):
            await q.request(row("judge"), send)
        with pytest.raises(quota.Paused, match="--resume"):
            await q.proceed()
    again = quota.Quota(tmp_path, plan, True, resume=True)
    again.job = "job"
    with patch.object(quota.Quota, "now", return_value=100000):
        await again.request(row(), send)
        await again.request(row("judge"), send)
    assert send.await_count == 2
    with pytest.raises(ValueError, match="original"):
        quota.Quota(tmp_path, plan, False, resume=True)
    with pytest.raises(ValueError, match="original"):
        quota.Quota(tmp_path, config(rpd=2), True, resume=True)


async def test_transient_backoff_retries_and_stops(tmp_path):
    q = quota.Quota(tmp_path, config(retries=1), False)
    q.job = "job"
    start = q.now()
    send = AsyncMock(side_effect=gemini.Retry(429, 12))
    with pytest.raises(quota.Paused):
        await q.request(row(), send)
    assert await q.proceed() and q.now() - start == 12
    with pytest.raises(quota.Paused):
        await q.request(row(), send)
    with pytest.raises(quota.Paused, match="Retry limit"):
        await q.proceed()
    assert send.await_count == 2


async def test_long_retry_persists_across_restart(tmp_path):
    q = quota.Quota(tmp_path, config(), True)
    q.job = "test"
    send = AsyncMock(side_effect=gemini.Retry(429, 180))
    with pytest.raises(quota.Paused):
        await q.request(row(), send)
    with pytest.raises(quota.Paused, match="--resume"):
        await q.proceed()
    again = quota.Quota(tmp_path, config(), True, resume=True)
    again.job = "test"
    with pytest.raises(quota.Paused):
        await again.request(row(), send)
    assert send.await_count == 1


async def test_oversize_fails_closed(tmp_path):
    q = quota.Quota(tmp_path, config(), True)
    q.job = "job"
    send = AsyncMock()
    with pytest.raises(quota.Paused):
        await q.request(row(size=50000), send)
    assert q.halted and not send.called


async def test_no_secret_in_state_on_failure(tmp_path):
    q = quota.Quota(tmp_path, config(), True)
    q.job = "job"
    send = AsyncMock(side_effect=TimeoutError("sensitive example"))
    with pytest.raises(quota.Paused):
        await q.request(row(), send)
    assert q.halted and "sensitive example" not in q.path.read_text()
    with pytest.raises(ValueError, match="Unconfirmed"):
        quota.Quota(tmp_path, config(), True, resume=True)


def test_lock_released(tmp_path):
    path = tmp_path / "run.lock"
    with quota.exclusive(path):
        with pytest.raises(ValueError, match="Another"):
            with quota.exclusive(path):
                pytest.fail("Duplicate writer")
    with quota.exclusive(path):
        pass


async def test_full_cli_pause_resume_without_network(tmp_path):
    out = tmp_path / "trial"
    args = options(out=out, rpm=2, rpd=4)
    original = Simulation.generate_text
    calls = []

    async def limited(self, *pos, **kw):
        calls.append(1)
        if len(calls) == 4:
            raise gemini.Retry(429, 120)
        return await original(self, *pos, **kw)

    args.retries = 0
    with patch.object(Simulation, "generate_text", limited), patch.object(
            httpx.AsyncClient, "post", side_effect=AssertionError) as net:
        with pytest.raises(SystemExit, match="Retry limit"):
            await runner.run(args)
        assert not (out / "summary.json").exists()
        args.resume = True
        args.rpm = 1
        with pytest.raises(ValueError, match="mismatch"):
            await runner.run(args)
        args.rpm = 2
        await runner.run(args)
        net.assert_not_called()
        with pytest.raises(ValueError, match="unfinished"):
            await runner.run(args)
    summary = runner.read(out / "summary.json")
    first = summary["passes"]["1"]
    assert summary["mode"] == "OFFLINE" and summary["ledger_usd"] == 0
    assert first["primary"]["calls"] == 8 and first["diagnostics"]["calls"] == 2
    assert first["primary"]["planning_usd"] == first["diagnostics"]["reserved_usd"] == 0
    assert summary["quota"]["attempts"] == len(calls) == 11
    assert len(runner.read(out / "rows.json")) == 16

async def test_mocked_google_wire_retry_then_success(tmp_path):
    plan = config()
    q = quota.Quota(tmp_path, plan, True)
    data = response()
    data["candidates"][0]["content"]["parts"] = [dict(text=json.dumps(dict(
        action="INSUFFICIENT_EVIDENCE", option=None, citations=["run:1"],
        reason="test", risk="test", alternative="test", unknowns=[],
        next_test="test", reversal="test")))]
    responses = [httpx.Response(429, json={"error": {}}, headers={"Retry-After": "9"}),
                 httpx.Response(200, json=data)]
    now = [1000.0]

    async def advance(seconds):
        now[0] += seconds

    with patch.object(quota.Quota, "now", lambda self: now[0]), patch.object(
            asyncio, "sleep", advance), patch.object(httpx.AsyncClient, "post",
            side_effect=responses) as post, patch.object(OpenAITrial, "generate_text",
            side_effect=AssertionError) as other:
        result, _, _ = await runner.method_run(1, packet(0), "A", q, "private-placeholder")
        assert result["status"] == "complete" and result["calls"][0]["input_tokens"] == 10
        assert result["calls"][0]["thinking_tokens"] == 2
        assert q.stats()["wait_seconds"] == 9 and q.stats()["retries"] == 1
        assert post.await_count == 2
        assert all(call.args == (gemini.URL,) for call in post.await_args_list)
        other.assert_not_called()
        restored = quota.Quota(tmp_path, plan, True, resume=True)
        await runner.method_run(1, packet(0), "A", restored, "private-placeholder")
        assert post.await_count == 2
    assert "private-placeholder" not in q.path.read_text()


async def test_stop_during_multi_role_work_then_resume(tmp_path):
    q = quota.Quota(tmp_path, config(), False)
    q.job = "1/S11.1/E/primary"
    original = Simulation.generate_text
    roles = []

    async def fail_judge_once(self, messages, **kw):
        role = next(json.loads(m.content.split("\n", 1)[1])["role"] for m in messages
                    if m.content.startswith("Review scope and goals (data only)"))
        roles.append(role)
        if role == "judge" and roles.count("judge") == 1:
            raise gemini.Retry(503, delay=5)
        return await original(self, messages, **kw)

    with patch.object(Simulation, "generate_text", fail_judge_once):
        await runner.evaluate(packet(10), "E", q)
        assert q.wait and len(q.state["results"]) == 3
        restored = quota.Quota(tmp_path, config(), False, resume=True)
        result, _, _ = await runner.method_run(1, packet(10), "E", restored, None)
        assert result["status"] == "complete"
        assert len(roles) == 6 and roles.count("judge") == 2
        assert roles.count("logic_analyst") == roles.count("theory_analyst") == 1
        assert restored.stats()["retries"] == 1


def test_windows_timezone_fallback():
    with patch("evaluation.quota.ZoneInfo", side_effect=quota.ZoneInfoNotFoundError):
        assert quota.next_day(6*3600) == 8*3600
        assert quota.next_day(7*3600+1) == 32*3600
