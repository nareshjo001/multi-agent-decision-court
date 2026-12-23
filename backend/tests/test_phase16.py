"""Phase 16 runs only synthetic fixtures. No credential or external transport needed."""
import asyncio
from argparse import Namespace
from copy import deepcopy
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from evaluation.cases import suite, digest, key, packet
from evaluation.engine import checked, evaluate
from evaluation.gold import answer, YES, GAP
from evaluation.graph import diagnose
from evaluation.meter import IN, OUT, MODEL, URL, Limit, Meter, OpenAITrial, Wallet
from evaluation.runner import import_comparison, manifest, unlock, read, run, write
from evaluation.score import apply_ratings, costs, grade, mark
from app.services.llm_provider import LLMMessage, LLMResponse
from app.config import settings


def options(**kw):
    return Namespace(**dict(dict(cents=500, passes=1, ablate=True, live=False, approve=None,
                                 families=["S01"]), **kw))


def test_frozen_inputs_and_key():
    cases = suite()
    manifest(cases, options())
    assert len({key(p) for p in cases}) == 24
    for p in cases:
        assert not {"answer", "review_note", "decisive", "action", "group"} & p.keys()
        for ref in answer(p)["decisive"]:
            src, i = ref.split(":")
            assert p["sources"][src][int(i)-1]
    cases[0]["sources"]["run"][0] = "unexpected input"
    with pytest.raises(ValueError):
        manifest(cases, options())


def test_live_requires_fingerprint_gate_and_dedicated_key(monkeypatch):
    plan = manifest(suite(), options())
    monkeypatch.setenv("COURT_BENCH_KEY", "fixture")
    monkeypatch.delenv("COURT_BENCH_LIVE", raising=False)
    assert unlock(options(), plan) is None
    live = options(live=True, approve=digest(plan))
    with pytest.raises(ValueError):
        unlock(live, plan)
    monkeypatch.setenv("COURT_BENCH_LIVE", "AUTHORIZED")
    assert unlock(live, plan) == "fixture"
    for field in ("model", "destination", "code", "cents", "families", "passes", "omit_roles"):
        with pytest.raises(ValueError):
            unlock(live, {**plan, field: None})
    monkeypatch.delenv("COURT_BENCH_KEY")
    with pytest.raises(ValueError):
        unlock(live, plan)


@pytest.mark.parametrize("bad", [0, -1, 501, True, 1.2])
def test_invalid_cap(bad):
    with pytest.raises(ValueError):
        Wallet(bad)


async def test_single_call_no_label_leak_or_second_debit():
    wallet = Wallet(500)
    p = packet(0)
    raw, _, _ = await evaluate(p, "A", wallet)
    assert raw["status"] == "complete" and len(raw["calls"]) == 1
    balance = wallet.total
    local, _, _ = await evaluate(p, "B", wallet)
    result = checked(p, raw, local)
    assert result["fallback"] and not result["calls"] and wallet.total == balance
    approved = checked(p, local, local)
    assert approved["advice"] and not approved["fallback"]
    changed = deepcopy(local)
    changed["answer"]["citations"] = ["run:999"]
    assert checked(p, changed, local)["fallback"]
    assert settings.LLM_PROVIDER == "mock"


async def test_malformed_or_failed_response_retained():
    with patch("evaluation.engine.Simulation.generate_text", return_value=LLMResponse(
            provider="fixture", model=MODEL, content="bad JSON")):
        r, _, _ = await evaluate(packet(0), "A", Wallet(500))
        assert r["status"] == "failed" and not r["answer"]
        r, _, _ = await evaluate(packet(0), "E", Wallet(500))
        assert r["status"] == "partial" and r["answer"] and "judge" in r["failures"]
        assert all(s == "invalid response" for _, s in r["attempts"])


async def test_model_http_contract_without_network():
    client = OpenAITrial(MODEL, "fixture")
    data = dict(model=MODEL, usage=dict(prompt_tokens=21, completion_tokens=10, total_tokens=31),
                choices=[dict(finish_reason="stop", message=dict(content="{}"))])
    response = httpx.Response(200, json=data, request=httpx.Request("POST", URL))
    with patch.object(httpx.AsyncClient, "post", return_value=response) as post:
        reply = await client.generate_text([LLMMessage(role="user", content="fixture")], max_tokens=40)
        assert reply.usage["total_tokens"] == 31
        body = post.await_args.kwargs["json"]
        assert post.await_args.args == (URL,) and body["max_completion_tokens"] == 40
        assert body["model"] == MODEL and not body["store"] and "fixture" not in str(reply.usage)
        data["choices"][0]["finish_reason"] = "length"
        post.return_value = httpx.Response(200, json=data, request=httpx.Request("POST", URL))
        with pytest.raises(ValueError):
            await client.generate_text([], max_tokens=1)


async def test_overlapping_reservations_and_failure_cost():
    provider = AsyncMock()
    provider.scope = {"destination": URL}
    provider.generate_text.side_effect = TimeoutError()
    wallet = Wallet(1)
    clients = [Meter(provider, wallet, packet(1)) for _ in range(2)]
    results = await asyncio.gather(*(c.generate_text([LLMMessage(role="user", content="test")],
                                                     max_tokens=1500) for c in clients), return_exceptions=True)
    assert all(isinstance(e, (Limit, TimeoutError)) for e in results)
    assert wallet.halted and 0 < wallet.total <= wallet.limit
    assert provider.generate_text.await_count == 1
    assert costs([c.calls[0] for c in clients])["blocked"] == 1


@pytest.mark.parametrize("usage,ok", [
    (dict(prompt_tokens=100, completion_tokens=25, total_tokens=125), True),
    (dict(prompt_tokens=100), False),
    (dict(prompt_tokens=100, completion_tokens=50, total_tokens=150), False),
    (dict(prompt_tokens=100, completion_tokens=-1, total_tokens=99), False),
])
async def test_real_usage_accounting_with_fake_provider(usage, ok):
    wallet = Wallet(50)
    provider = AsyncMock()
    provider.scope = {"destination": URL}
    provider.generate_text.return_value = LLMResponse(content="{}", usage=usage, provider="openai", model=MODEL)
    client = Meter(provider, wallet, packet(0))
    call = client.generate_text([LLMMessage(role="user", content="fixture")], max_tokens=30)
    if ok:
        await call
        assert wallet.total == 100*IN + 25*OUT
        assert costs(client.calls)["usage_usd"] == wallet.total/1e9
    else:
        with pytest.raises(Limit):
            await call
        assert wallet.halted and wallet.total > 0


async def test_specialist_omission_replay_and_restore():
    p = packet(10)
    full, _, cache = await evaluate(p, "E", Wallet(500))
    assert len(cache) == 5
    less, _, _ = await evaluate(p, "E", Wallet(500), omit="logic_analyst",
                                replay={k: cache[k] for k in ("theory_analyst", "assumption_auditor")})
    assert less["roles"]["logic_analyst"]["status"] == "skipped"
    assert [c["role"] for c in less["calls"]] == ["judge", "sensitivity"]
    restored, _, _ = await evaluate(p, "E", Wallet(500))
    assert full["advice"] == restored["advice"] != less["advice"]
    with pytest.raises(ValueError):
        await evaluate(p, "E", Wallet(500), omit="policy")


async def test_graph_reuse_and_noise():
    w = Wallet(500)
    original, prior = await diagnose(packet(0), w)
    revised, _ = await diagnose(packet(0, True), w, prior)
    assert original["graph"]["action"] != revised["graph"]["action"]
    assert revised["cached"]["same_as_graph"] and revised["cached"]["reused"]
    noisy, _ = await diagnose(packet(0, noise=24), w)
    assert noisy["graph"]["bytes_selected"] < noisy["flat"]["bytes_selected"]
    assert w.total == 0


async def test_batch_and_blinding(tmp_path):
    out = tmp_path / "trial"
    with patch("evaluation.meter.OpenAITrial.generate_text", side_effect=AssertionError) as transport:
        await run(options(out=out))
        transport.assert_not_called()
    rows = read(out / "rows.json")
    report = read(out / "summary.json")
    assert report["mode"] == "OFFLINE" and not report["stopped"]
    first = report["passes"]["1"]
    assert first["methods"]["C"]["calls"] == 0 and first["methods"]["C"]["fallback"] == 2
    assert first["methods"]["D"]["total_of_100"] is None
    cards, mapping = read(out / "blind.json"), read(out / "mapping-private.json")
    for card in cards:
        assert not {"method", "omit", "expected", "auto", "calls", "correct"} & card.keys()
        card.update(critical_error=False, ratings=dict.fromkeys(card["ratings"], 2))
    with pytest.raises(ValueError):
        apply_ratings(rows, mapping, cards[:-1])
    apply_ratings(rows, mapping, cards)
    assert max(r["total"] for r in rows) == 100
    assert all(a["case"] in read(out / "packets.json") for a in rows)
    assert "fixture" not in json.dumps(read(out / "plan.json"))
    template = read(out / "responses-template.json")
    template.update(model="offline stand-in", date="fixture")
    template["answers"]["S01.1"] = json.dumps(rows[0]["answer"])
    comparison = tmp_path / "comparison"
    write(tmp_path / "manual.json", template)
    import_comparison(out, tmp_path / "manual.json", comparison)
    result = read(comparison / "summary.json")["passes"]["1"]
    assert result["methods"]["ChatGPT"]["statuses"] == {"complete": 1, "failed": 1}
    assert result["methods"]["ChatGPT"]["usage_usd"] is None
    with pytest.raises(FileExistsError):
        await run(options(out=out))


def test_wrong_citation_unsafe_approval_and_revision_scoring():
    p = packet(4, True)
    row = dict(answer=dict(action=YES, option=None, citations=["bogus:999"]), case=key(p),
               method="A", omit=None, **{"pass": 1})
    mark(p, row)
    assert row["critical"] and row["missed_breach"] and row["invented"] and not row["correct"]
    row["answer"] = dict(action=GAP, option=None, citations=[])
    grade([row], {key(p): p})
    assert not row["revision_ok"] and row["auto"] == 0

async def test_refuse_when_cap_cannot_cover_request():
    with patch("evaluation.engine.Simulation.generate_text", side_effect=AssertionError) as transport:
        wallet = Wallet(1)
        r, _, _ = await evaluate(packet(0), "A", wallet)
        assert r["status"] == "failed" and wallet.halted and wallet.total == 0
        assert r["calls"][0]["status"] == "blocked"
        transport.assert_not_called()


async def test_repeats_have_separate_denominators(tmp_path):
    from evaluation.runner import batch, repeatability
    from evaluation.score import summarize
    cases = suite()[:2]
    rows = await batch(cases, options(passes=3), Wallet(500), None, tmp_path)
    grade(rows, {key(p): p for p in cases})
    assert repeatability(rows) == {}
    summary = summarize(rows)
    assert list(summary) == [1, 2, 3]
    assert all(s["methods"]["E"]["n"] == 2 for s in summary.values())
    assert "A-E" in summary[1]["pairs"]
    rows[0]["status"] = "failed"
    assert repeatability(rows)


async def test_no_ambient_credentials_or_permitted_fallback(monkeypatch):
    monkeypatch.setattr(settings, "LLM_ALLOW_FALLBACK", True)
    with pytest.raises(ValueError):
        await evaluate(packet(0), "D", Wallet(500))
    monkeypatch.setattr(settings, "LLM_ALLOW_FALLBACK", False)
    monkeypatch.setattr(settings, "ACCESS_MODE", "shared")
    with pytest.raises(ValueError):
        await evaluate(packet(0), "D", Wallet(500))
