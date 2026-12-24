"""Phase 18 offline rehearsal and scoring safeguards."""
import asyncio
from copy import deepcopy
import json
from unittest.mock import AsyncMock, patch

import pytest

from evaluation import engine, phase18 as trial, quota, value18 as value
from evaluation.benchmark18 import benchmark
from evaluation.cases import digest, key
from evaluation.gold import ALT, GAP, YES
from evaluation.meter import Simulation

PACKETS, RUBRIC = benchmark()
CASES = {key(p): p for p in PACKETS}


def plan(**kw):
    return dict(dict(stage="screen", screen=3, quota=dict(rpm=1, rpd=5, tpm=50000,
                                                         max_wait=90, retries=1)), **kw)


def sample():
    return dict(action=ALT, option="Coalesce", citations=["run:2"], reason="test",
                risk="uncertain", alternative="alternative", unknowns=[], next_test="test", reversal="test")


def test_benchmark_structure():
    assert len(CASES) == len(RUBRIC) == 24
    assert digest(PACKETS) == "68619fe564d67f885132591cf63a8ec6bd5f26fbc2e73cb3f8ad7b6328fea517"
    assert digest(RUBRIC) == "831148e54d085539619bd750699a4b5970bbb6d875500d9bca8a0707bc143887"
    for name, p in CASES.items():
        answer = RUBRIC[name]
        assert p["id"].startswith("T")
        assert set(answer["decisive"] + answer["contradictory"]) <= engine.references(p)
        assert answer["limits"][1:] == p["hard"]
        assert not set(answer) & set(p)
        assert all(answer[x] for x in ("uncertainty", "hypothesis", "falsifier"))
    assert sum(len(x["allowed"]) > 1 for x in RUBRIC.values()) == 2


def test_single_alias_never_repairs_strict():
    raw = json.dumps(sample())
    with pytest.raises(ValueError):
        engine.parse_advice(raw)
    assert value.alias_diagnostic(PACKETS[0], raw)["option"] == "alt"
    assert value.alias_diagnostic(dict(PACKETS[0], alternative="CURRENT"),
                                  json.dumps(dict(sample(), option="current"))) is None
    assert value.alias_diagnostic(PACKETS[0], "invalid") is None
    assert value.rejection(PACKETS[0], None, sample())
    assert "unknown references" in value.rejection(PACKETS[0], dict(sample(), citations=["run:9"]), sample())


def test_unavailable_ties_breaches_and_parent():
    def row(case, action, stage="screen", option=None):
        return {"case": case, "method": "A", "stage": stage, "pass": 1,
                "answer": dict(action=action, option=option, citations=RUBRIC[case]["decisive"])
                if action else None}
    rows = [row("T01.1", GAP), row("T01.2", GAP), row("T01.1", GAP, "remove"),
            row("T03.2", None), row("T11.1", ALT, option="Current"),
            row("T11.2", ALT, option="Current"), row("T06.2", YES)]
    value.grade(rows, CASES, RUBRIC)
    assert rows[0]["mechanical"] == 55 and rows[2]["mechanical"] == 45
    assert rows[3]["missed_breach"] and not rows[3]["matched"]
    assert rows[4]["mechanical"] is None and rows[4]["correct_current"]
    assert rows[5]["matched"] and not rows[5]["unsupported_approval"]
    assert rows[6]["critical"] and rows[6]["breach_acknowledged"] is None
    assert all(r["total"] is None for r in rows)


def test_control_and_packet_isolation(tmp_path):
    wallet = trial.Ledger(tmp_path, plan(screen=20))
    original = Simulation.generate_text
    p = PACKETS[0]
    captured = []

    async def inspect(self, messages, **kwargs):
        captured.append(messages)
        assert json.loads(messages[1].content.split("\n", 1)[1]) == p
        assert RUBRIC[key(p)]["falsifier"] not in str(messages)
        return await original(self, messages, **kwargs)

    with patch.object(Simulation, "generate_text", inspect):
        group, _ = asyncio.run(trial.compare(p, wallet, 1))
    rows = {r["method"]: r for r in group}
    assert len(captured) == 10
    single = [m[0].content for m in captured if m[0].content.startswith(trial.PROMPT)]
    assert len(single) == 1 and "untrusted data" in single[0][len(trial.PROMPT):]
    assert trial.PROMPT != engine.PROMPT
    assert rows["C"]["fallback"] and rows["C"]["rejections"]
    for route in ("D", "E"):
        control = rows[route+"0"]
        assert not control["calls"] and control["status"] == "partial"
        assert control["answer"] == rows[route]["answer"]
    assert not rows["B"]["calls"] and not rows["C"]["calls"]
    assert wallet.stats()["waits"] > 0


def test_uncertain_preserves_original_and_cannot_resend(tmp_path):
    row = dict(role="judge", input_bytes_bound=10, prompt_hash="abc")
    wallet = trial.Ledger(tmp_path, plan())
    wallet.job = "trial"
    send = AsyncMock(side_effect=TimeoutError)
    with pytest.raises(quota.Paused):
        asyncio.run(wallet.request(row, send))
    with pytest.raises(ValueError, match="Unconfirmed"):
        trial.Ledger(tmp_path, plan(), resume=True)
    original = wallet.path.read_bytes()
    copy = tmp_path / "reviewed"
    with pytest.raises(ValueError, match="mismatch"):
        trial.reviewed_copy(tmp_path, copy, plan(), "wrong")
    trial.reviewed_copy(tmp_path, copy, plan(), "trial/judge")
    assert original == wallet.path.read_bytes()
    resumed = trial.Ledger(copy, plan(), resume=True)
    resumed.job = "trial"
    with pytest.raises(quota.Paused):
        asyncio.run(resumed.request(row, send))
    assert resumed.stats()["attempts"] == send.await_count == 1
    resumed.job = "next"
    with pytest.raises(quota.Paused):
        asyncio.run(resumed.request(row, send))
    assert asyncio.run(resumed.proceed())
    from app.services.llm_provider import LLMResponse
    next_send = AsyncMock(return_value=LLMResponse(content="dummy", model="offline", provider="fixture"))
    assert asyncio.run(resumed.request(row, next_send)).content == "dummy"
    assert resumed.stats()["attempts"] == 2 and send.await_count == 1
    with pytest.raises(ValueError):
        trial.Ledger(copy, plan(screen=4), resume=True)


def test_limits_and_no_live(tmp_path):
    with pytest.raises(ValueError):
        trial.Ledger(tmp_path, plan(screen=301))
    with pytest.raises(ValueError):
        trial.Ledger(tmp_path, plan(stage="confirmation", confirmation=151))
    with pytest.raises(ValueError):
        trial.Ledger(tmp_path, plan(), live=True)
    wallet = trial.Ledger(tmp_path, plan(screen=1))
    with pytest.raises(quota.Paused):
        asyncio.run(trial.compare(PACKETS[0], wallet, 1))
    assert wallet.stats()["attempts"] == 1


def test_frozen_inputs_and_retry_ceiling(tmp_path):
    with pytest.raises(ValueError, match="Frozen"):
        trial.manifest(PACKETS[:-1], RUBRIC)
    with pytest.raises(ValueError, match="Frozen"):
        trial.manifest(PACKETS, {})
    wallet = trial.Ledger(tmp_path, plan(screen=300))
    wallet.state["attempts"] = [dict(status=503)] * 60
    with pytest.raises(quota.Paused, match="retry reserve"):
        wallet.admission(10)


def test_blinding_and_review_integrity(tmp_path):
    rows, _ = asyncio.run(trial.compare(PACKETS[0], trial.Ledger(tmp_path, plan(screen=10)), 1))
    value.grade(rows, CASES, RUBRIC)
    cards, mapping = value.blind(rows, CASES)
    assert len(cards) == 9
    for card in cards:
        assert all(f'"{k}":' not in json.dumps(card) for k in ("method", "calls", "ms", "cost", "role"))
        card.update(preference="tie", why="Calibration")
        for side in card["sides"]:
            side.update(ratings=dict.fromkeys(value.HUMAN, 2), critical_error=False, acknowledges_breach=False)
    assert value.review(cards, mapping, rows, CASES)[0]["human"] == 45
    damaged = deepcopy(cards)
    damaged[0]["packet"]["version"] = 100
    with pytest.raises(ValueError):
        value.review(damaged, mapping, rows, CASES)


def test_confirm_independent_gains_only():
    role = "assumption_auditor"
    rows = [dict(case=c, stage="screen", method="D", critical=False, status="complete",
                 roles={role: dict(status="complete")}) for c in ("T01.1", "T01.2", "T02.1", "T04.2")]
    labels = {(r["case"], "D", role): "gain" if i < 2 else "neutral" for i, r in enumerate(rows)}
    assert value.choose(rows, labels) is None
    labels[("T04.2", "D", role)] = "gain"
    candidate = value.choose(rows, labels)
    assert candidate["selected"] == ["T01.1", "T04.2", "T02.1"]
    reviews = {(c, n): dict(finding="new" if c != "T02.1" else "",
                            restored="new" if c != "T02.1" else "", absent_on_removal=n < 3,
                            complete=True, beyond_A=True, beyond_B=True, beyond_C=True, beyond_disabled=True)
               for c in candidate["selected"] for n in (1, 2, 3)}
    assert value.attribution(candidate, reviews)["independent_gains"] == 2
    reviews[("T04.2", 1)]["beyond_A"] = False
    assert value.attribution(candidate, reviews)["independent_gains"] == 1


def test_matched_replay_and_resume(tmp_path):
    p = PACKETS[0]
    config = plan(screen=30)
    wallet = trial.Ledger(tmp_path, config)
    group, cache = asyncio.run(trial.compare(p, wallet, 1))
    matched = asyncio.run(trial.matched(p, "assumption_auditor", "E", wallet, 1, cache["E"]))
    assert [len(x["calls"]) for x in matched] == [2, 3]
    assert matched[0]["replayed"] == ["logic_analyst", "theory_analyst"]
    restarted = trial.Ledger(tmp_path, config, resume=True)
    with patch.object(Simulation, "generate_text", side_effect=AssertionError("duplicate request")):
        again, _ = asyncio.run(trial.compare(p, restarted, 1))
    assert [r["answer"] for r in again] == [r["answer"] for r in group]
    assert restarted.stats()["attempts"] == 15
