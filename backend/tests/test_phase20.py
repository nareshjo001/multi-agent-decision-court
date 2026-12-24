"""Phase 20 tests run on synthetic inputs only. No live model or external transport."""
import asyncio
import json
import sys
from unittest.mock import patch

import pytest

from evaluation import phase20 as run, value20 as score
from evaluation.benchmark18 import benchmark
from evaluation.cases import as_case, key, suite, digest
from evaluation.gold import YES, NO, ALT, GAP
from evaluation.meter import Simulation
from evaluation.quota import Paused

PACKETS, KEY = run.benchmark()
CASES = {key(p): p for p in PACKETS}


def ledger(folder, stage="screen", resume=False):
    return run.Ledger(folder, dict(run.plan(run.materials()), stage=stage), resume=resume)


def test_fresh_independent_cases():
    previous = suite() + benchmark()[0]
    assert len({p["id"] for p in PACKETS}) == len(KEY) == 24
    for field in ("problem", "proposal"):
        assert not {p[field] for p in PACKETS} & {p[field] for p in previous}
    assert {v["action"] for v in KEY.values()} == {YES, NO, ALT, GAP}
    assert {v["option"] for v in KEY.values()} == {None, "Current", "alt"}
    assert digest(run.materials()) == run.PIN
    for p in PACKETS:
        case = as_case(p)
        assert {e.evidence_id: e.content.splitlines() for e in case.evidence} == p["sources"]
        assert case.workload == p["workload"]
        assert [c.statement for c in case.claims] == p["claims"]
        assert [r.description for r in case.requirements] == p["hard"]
        assert KEY[key(p)]["rationale"] not in json.dumps(p)


@pytest.mark.parametrize("file", ["packets", "private-key", "rules", "single-prompt", "manifest"])
def test_frozen_artifacts_are_verified(tmp_path, file):
    folder = tmp_path/"frozen"
    fingerprint = run.freeze(folder)
    assert digest(run.verify(folder)[0]) == fingerprint
    with pytest.raises(FileExistsError):
        run.freeze(folder)
    (folder/(file+".json")).write_text("{}", encoding="utf8")
    with pytest.raises(ValueError):
        run.verify(folder)


def test_reject_live_and_ambient_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("COURT_BENCH_LIVE", "AUTHORIZED")
    monkeypatch.setattr(sys, "argv", ["phase20", "--frozen", str(tmp_path), "--out", "ignored", "--live"])
    with pytest.raises(SystemExit):
        run.main()
    with pytest.raises(ValueError, match="Offline"):
        run.Ledger(tmp_path, {}, live=True)
    with pytest.raises(ValueError):
        run.plan(dict(run.materials(), extra=True))


@pytest.mark.parametrize("name,focus", [("U07.1", "theory_analyst"), ("U19.1", "logic_analyst"),
                                         ("U03.1", None)])
def test_five_arms_correct_packet_and_isolated_controls(tmp_path, name, focus):
    wallet = ledger(tmp_path)
    p = CASES[name]
    seen = []
    generate = Simulation.generate_text

    async def inspect(self, messages, **kwargs):
        seen.append(messages)
        assert json.loads(messages[1].content.split("\n", 1)[1]) == p
        assert KEY[name]["experiment"] not in str(messages)
        return await generate(self, messages, **kwargs)

    with patch.object(Simulation, "generate_text", inspect):
        group, cache = asyncio.run(run.compare(p, wallet))
    rows = {r["method"]: r for r in group}
    assert len(rows) == 8 and all(r["status"] == "complete" for r in group)
    assert sum(m[0].content.startswith(run.SINGLE) for m in seen) == 1
    assert len(seen) == sum(len(r["calls"]) for r in group) == wallet.stats()["attempts"]
    assert [c["role"] for c in rows["A"]["calls"]] == ["single"]
    assert not rows["B"]["calls"]
    for route, control in score.CONTROLS.items():
        assert rows[route]["same_verified_answer"]
        assert not rows[control]["calls"] and not rows[control]["advice"]
        assert rows[route]["answer"] == rows[control]["answer"]
    assert list(cache["C"]) == (["assumption_auditor"] if focus else [])
    assert list(cache["D"]) == ([focus] if focus else [])
    assert "judge" in cache["E"] and "judge_draft" not in rows["E"]
    assert "Synthetic rationale" not in str(rows["E"]["advice"])


def test_scoring_fails_closed_on_bad_or_incomplete_results():
    p = CASES["U01.1"]
    expected = KEY[key(p)]
    row = dict(status="complete", answer=dict(action=NO, option=None, citations=["note:1"]))
    score.grade(row, p, expected)
    assert row["matched"] and row["mechanical"] == 50 and row["total"] is None
    row["answer"].update(action=YES, citations=["note:600"])
    score.grade(row, p, expected)
    assert row["critical"] and row["unsupported_approval"] and row["missed_breach"]
    assert row["invented"] and row["missing"] and row["mechanical"] == 0
    row.update(status="failed", answer=None)
    score.grade(row, p, expected)
    assert row["mechanical"] == 0 and not row["matched"]
    p = CASES["U04.1"]
    row.update(status="complete", answer=dict(action=ALT, option="Current", citations=[]))
    score.grade(row, p, KEY[key(p)])
    assert row["action_ok"] and not row["matched"] and row["critical"] and row["mechanical"] == 25


def test_blinded_return_and_incremental_credit(tmp_path):
    p = CASES["U02.1"]
    rows, _ = asyncio.run(run.compare(p, ledger(tmp_path)))
    for r in rows:
        score.grade(r, p, KEY[key(p)])
    cases = {key(p): p}
    cards, mapping = score.blind(rows, cases)
    card, = cards
    assert not any(x in json.dumps(cards) for x in ('"method"', '"mechanical"', '"roles"', run.PIN))
    assert sum(map(len, mapping[card["code"]])) == 8
    with pytest.raises(ValueError):
        score.review(cards, mapping, rows, cases)
    finding = dict(id="old handheld", target="Model L", addition="Omitted hardware",
                   uncertainty="offline identity", test="Scan offline", observable="identity match",
                   lines=["note:2"])
    for side in card["sides"]:
        side.update(ratings=dict.fromkeys(score.DIMENSIONS, 2), critical_error=False, rationale="Synthetic test")
    c = next(i for i, r in enumerate(rows) if r["method"] == "C")
    index = next(i for i, aliases in enumerate(mapping[card["code"]]) if c in aliases)
    card["sides"][index]["findings"] = [finding, finding]
    judged = score.review(cards, mapping, rows, cases)
    assert judged[c]["human"] == 50
    assert score.additions(rows, judged)[key(p), "C"] == ["old handheld"]
    judged[0]["findings"] = ["old handheld"]
    assert score.additions(rows, judged)[key(p), "C"] == []
    finding["lines"] = ["ghost:1"]
    with pytest.raises(ValueError, match="finding"):
        score.review(cards, mapping, rows, cases)
    card["sides"][index]["findings"] = []
    card["sides"][index]["content"]["notes"].append("edited")
    with pytest.raises(ValueError, match="Altered"):
        score.review(cards, mapping, rows, cases)


def test_repeated_findings_require_removal_restoration_and_neutral():
    role = "assumption_auditor"
    rows = [dict(case=k, method="C", roles={role: {"status": "complete"}}) for k in ("x", "y", "z")]
    leads = {("x", "C"): ["one"], ("y", "C"): ["two"], ("z", "C"): []}
    attributed = {(k, "C", role): f for k, f in zip("xyz", ["one", "two", ""])}
    assert not score.choose(rows, leads, {})
    candidate = score.choose(rows, leads, attributed)
    assert candidate["neutral"] == "z"
    ratings = {(k, n): dict(critical=False, complete=True, controls=[], present=v, removed=[], restored=v)
               for (k, _), v in leads.items() for n in range(1, 4)}
    assert score.confirm(candidate, ratings)["supported"]
    ratings["x", 1]["removed"] = ["one"]
    assert score.confirm(candidate, ratings)["supported"]
    ratings["x", 2]["restored"] = []
    assert not score.confirm(candidate, ratings)["supported"]
    ratings["x", 2]["restored"] = ["one"]
    ratings["z", 2]["critical"] = True
    assert not score.confirm(candidate, ratings)["supported"]


def test_role_replay_and_quota_resume(tmp_path):
    p = CASES["U07.1"]
    wallet = ledger(tmp_path)
    group, caches = asyncio.run(run.compare(p, wallet))
    count = wallet.stats()["attempts"]
    resumed = ledger(tmp_path, resume=True)
    again, _ = asyncio.run(run.compare(p, resumed))
    assert [r["answer"] for r in group] == [r["answer"] for r in again]
    assert resumed.stats()["attempts"] == count
    role = "theory_analyst"
    removed, restored = asyncio.run(run.matched(p, resumed, "E", role, 1, caches["E"]))
    assert role not in removed["eligible"] and role in restored["eligible"]
    assert "assumption_auditor" in restored["replayed"]
    assert removed["answer"] == restored["answer"]
    resumed.cap = resumed.stats()["attempts"]
    with pytest.raises(Paused):
        resumed.admission(10)
