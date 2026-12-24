"""Phase 21. Exercise the published local path without giving it the answer key."""
from copy import deepcopy
import json

import pytest

from app.orchestration.court_orchestrator import CourtOrchestrator
from evaluation.cases import as_case, key
from evaluation.engine import local_answer
from evaluation.phase20 import benchmark
from evaluation.value20 import grade

PACKETS, EXPECTED = benchmark()
CASES = {key(p): p for p in PACKETS}
GAPS = ["U02.1", "U07.1", "U13.1", "U19.1", "U23.1"]


def case_for(name, notes=None):
    p = deepcopy(CASES[name])
    if notes is not None:
        p["sources"]["note"] = notes
    case = as_case(p)
    case.review_mode = "verified"
    return case


async def run(case, prior=None):
    court = CourtOrchestrator()
    court.baseline = prior
    trial = await court.execute_court_session(case.model_copy(deep=True), run_id=f"local-{case.version}")
    assert not trial.verdict.review["calls"]
    return trial


def explanations(review):
    return [n for row in review["checks"] for n in row["context"] if n.get("purpose")]


@pytest.mark.parametrize("name", CASES)
async def test_frozen_actions_options_and_references(name):
    case = case_for(name)
    trial = await run(case)
    review = trial.verdict.review
    result = dict(status="complete", answer=local_answer(review))
    expected = EXPECTED[name]
    grade(result, CASES[name], expected)
    assert result["matched"] and not result["critical"]
    assert result["covered"], result["missing"]
    assert set(expected["contradictory"]) <= set(result["answer"]["citations"])
    if name in GAPS:
        refs = explanations(review)
        assert refs and review["outcome"] == "INSUFFICIENT_EVIDENCE"
        for ref in refs:
            item = next(e for e in case.evidence if e.evidence_id == ref["evidence_id"])
            assert ref["snapshot"] == item.metadata["snapshot"] and ref["source_id"] == item.metadata["source_id"]
            assert ref["reason"] and ref["quote"] == item.content.splitlines()[ref["line"] - 1]
            assert ref["reason"] in trial.report.markdown_content and ref["quote"] in trial.report.markdown_content
            edges = trial.graph_data["edges"]
            finding = "F-" + review["run_id"] + "-" + ref["target_id"]
            assert any(e["source"] == "REC-" + review["run_id"] and e["target"] == finding for e in edges)
            assert any(e["source"] == finding and e["target"] == ref["evidence_id"]
                       and e["properties"] == ref for e in edges)
            assert not any(c["evidence_id"] == ref["evidence_id"] and c["location"]["quote_line"] == ref["line"]
                           for r in review["checks"] for c in r["citations"])


@pytest.mark.parametrize("name,words", [
    ("U02.1", ["model l", "model s"]), ("U07.1", ["gpu", "exporters"]),
    ("U13.1", ["180 rps", "1800 rps", "86"]), ("U19.1", ["color", "monochrome"]),
    ("U23.1", ["shared teachers", "340"]), ("U05.1", ["365", "350", "370", "9", "8"]),
    ("U12.1", ["transfer", "contention"]), ("U14.1", ["cue boundaries", "97"]),
    ("U22.1", ["same scene", "66", "2 steps"]), ("U20.1", ["priority", "digest", "current"])
])
async def test_actionable_local_challenge(name, words):
    r = (await run(case_for(name))).verdict.review
    text = " ".join(r[k] for k in ("reason", "objection", "next_check", "reversal")).lower()
    assert all(w in text for w in words), text
    assert r["objection"] != r["reason"]


@pytest.mark.parametrize("name", GAPS)
async def test_hidden_and_irrelevant_notes_never_supply_explanations(name):
    lines = ["The unrelated billing trial used model Q.", *CASES[name]["sources"]["note"],
             "A different team sampled the billing system."]
    case = case_for(name, lines)
    case.case_id = "different-project"
    notes = [n for n in explanations((await run(case)).verdict.review) if n["evidence_id"] == "note"]
    assert {n["line"] for n in notes} == set(range(2, len(lines)))
    case.included_evidence_ids.remove("note")
    hidden = await run(case)
    assert all(n["evidence_id"] != "note" for n in explanations(hidden.verdict.review))
    assert lines[1] not in hidden.report.markdown_content


@pytest.mark.parametrize("name", GAPS)
async def test_context_withdrawal_selective_matches_fresh(name):
    case = case_for(name)
    before = (await run(case)).verdict.review
    saved = json.dumps(before, sort_keys=True)
    case.included_evidence_ids.remove("note")
    case.version += 1
    after = (await run(case, before)).verdict.review
    fresh = (await run(case)).verdict.review
    assert after["impact"]["mode"] == "selective" and after["impact"]["reused"]
    assert local_answer(after) == local_answer(fresh)
    assert after["checks"] == fresh["checks"]
    assert saved == json.dumps(before, sort_keys=True)


@pytest.mark.parametrize("name", ["U01.1", "U04.1", "U13.1", "U20.1"])
async def test_reopen_scenario_and_adoption_on_disposable_worker(name, monkeypatch, tmp_path):
    from contextlib import asynccontextmanager

    from httpx import AsyncClient, ASGITransport
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.main import app
    from app.models import database

    @asynccontextmanager
    async def worker():
        engine = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "history.sqlite").as_posix())
        monkeypatch.setattr(database, "engine", engine)
        monkeypatch.setattr(database, "async_session", async_sessionmaker(engine, expire_on_commit=False))
        try:
            async with app.router.lifespan_context(app):
                async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
                    yield http
        finally:
            await engine.dispose()

    p = CASES[name]
    async with worker() as http:
        async def post(url, **kwargs):
            response = await http.post(url, **kwargs)
            assert response.is_success, response.text[:500]
            return response.json()

        case = await post("/api/cases", json=dict(
            problem=p["problem"], proposed_decision=p["proposal"], current_system="Current",
            alternatives=[p["alternative"]], workload=p["workload"], claims=p["claims"],
            assumptions=p["assumptions"], hard_requirements=p["hard"]))
        path = "/api/cases/" + case["case_id"]
        for source, lines in p["sources"].items():
            meta = p["measurement"] if source == "run" else {}
            await post(path + "/upload", files={"file": (source + ".txt", "\n".join(lines))},
                       data={"metadata": json.dumps(meta)})

        async def confirm():
            draft = (await http.get(path)).json()
            await post(path + "/confirm", json=dict(
                review_mode="verified", version=draft["version"],
                provider_scope=(await http.get("/api/health")).json()["provider_scope"],
                included_evidence_ids=[e["evidence_id"] for e in draft["data"]["evidence"]]))

        await confirm()
        original = (await post(path + "/court/start"))["verdict"]["review"]
        assert original["outcome"] == EXPECTED[name]["action"] and not original["calls"]
        if name == "U20.1":
            assert len(original["shortlist"]) == 2
        history = path + "/runs/" + original["run_id"]
        saved = (await http.get(history)).json()
        for n in explanations(original):
            assert n["reason"] in saved["record"] and n["snapshot"] in saved["record"]
        cost = next(r for r in original["checks"] if r["label"] == "Cost <= 15")
        scenario = await post(path + "/what-if", json=dict(
            run_id=original["run_id"], version=original["version"], kind="requirement",
            target_id=cost["target_id"], original="15", proposed="4", units="unit not specified", confirmed=True))
        prediction = scenario["result"]["verdict"]["review"]
        assert not prediction["calls"] and prediction["outcome"] == "NOT_JUSTIFIED"
        link = history + "/scenarios/" + scenario["scenario_id"]
        adopted = await post(link + "/adopt")
        assert not adopted["data"]["confirmed"]
        await confirm()
        selective = (await post(path + "/court/start"))["verdict"]["review"]
        full = (await post(path + "/court/start?full=true"))["verdict"]["review"]
        assert selective["impact"]["reused"] and full["impact"]["mode"] == "full"
        assert not selective["calls"] and not full["calls"]
        assert local_answer(prediction) == local_answer(selective) == local_answer(full)
        for field in ("checks", "obligations", "disputes", "shortlist"):
            def comparable(r):
                return [{k: v for k, v in row.items() if k != "run_id"} for row in r[field]]
            assert comparable(selective) == comparable(full)
    async with worker() as restarted:
        assert (await restarted.get(history)).json() == saved
        assert (await restarted.get(link)).json() == scenario
        assert (await restarted.get(history + "/record")).text == saved["record"]



@pytest.mark.parametrize("meta", [
    {"incomplete_scope": True}, {"valid_until": "2000-01-01"}, {"path": "example.ts"},
    {"snapshot": None}, {"line_end": 1}, {"workload": "999 RPS"}
])
async def test_unusable_or_partial_pair_cannot_explain_a_hold(meta):
    case = case_for("U19.1")
    next(e for e in case.evidence if e.evidence_id == "note").metadata.update(meta)
    result = (await run(case)).verdict.review
    assert not explanations(result)
    assert result["outcome"] == "INSUFFICIENT_EVIDENCE"


@pytest.mark.parametrize("name,lines", [
    ("U07.1", ["All renderers share one GPU.", "Only two renderers were tested."]),
    ("U23.1", ["Only separate teams were measured.", "Shared staff impose cross-team constraints."]),
    ("U02.1", ["Pilot used version 2.", "Version 2 is still deployed."]),
    ("U19.1", ["Baseline used blue cards.", "The proposed run used blue cards."]),
    ("U19.1", ["Baseline used blue cards.", "Baseline used red cards.", "The proposed run used white cards."]),
    ("U19.1", ["Baseline used blue cards.", "The proposed run used red cards.", "Results withdrawn."]),
    ("U13.1", ["Only a rehearsal crowd was sampled for another system."]),
])
async def test_similar_but_unrelated_or_ambiguous_notes(name, lines):
    review = (await run(case_for(name, lines))).verdict.review
    assert all(n["evidence_id"] != "note" for n in explanations(review))


async def test_renamed_workers_reversed_lines_and_changed_revision():
    case = case_for("U07.1", ["Only three renderers were benchmarked.", "All renderers share one accelerator."])
    case.case_id = "local-render"
    case.claims[1].statement = "Renderers scale independently"
    case.assumptions[0].statement = "The accelerator has capacity for six renderers"
    original = (await run(case)).verdict.review
    assert "three renderers" in original["objection"] and "six renderers" in original["next_check"]
    note = next(e for e in case.evidence if e.evidence_id == "note")
    note.metadata.update(revision="new", snapshot="different", line_start=12, line_end=13)
    case.version += 1
    updated = (await run(case, original)).verdict.review
    assert updated["impact"]["mode"] == "selective" and "C1" in updated["impact"]["recomputed"]
    assert {n["line"] for n in explanations(updated)} == {12, 13}
    assert all(n["snapshot"] == "different" and n["revision"] == "new" for n in explanations(updated))
    assert updated["checks"] == (await run(case)).verdict.review["checks"]


async def test_shared_reviewer_gets_context_without_owner_file_details():
    from types import SimpleNamespace

    from app.services.decision_record import evidence_view

    trial = await run(case_for("U13.1"))
    run_data = SimpleNamespace(snapshot_json=trial.model_dump_json())
    shared = evidence_view(run_data)
    refs = [n for r in shared["checks"] for n in r["context"] if n.get("purpose") == "excluded"]
    assert any(n["line"] == 2 and "180 RPS" in n["reason"] for n in refs)
    assert all("location" not in n and "path" not in n and "source_id" not in n for n in refs)


async def test_inclusive_boundaries_and_budget_scope():
    exact = (await run(case_for("U03.1"))).verdict.review
    assert "cost 15" in exact["objection"] and "steps 8" in exact["objection"]
    scoped = (await run(case_for("U09.1"))).verdict.review
    assert "excluding transfer 13" in scoped["objection"] and "19 usd" not in scoped["objection"]
    case = case_for("U06.1")
    from app.agents.sensitivity_engine import WhatIfRequest, apply_change, scenario_targets
    for row, proposed, expected in [("R0", "10", "JUSTIFIED"), ("R1", "5", "NOT_JUSTIFIED")]:
        target = next(t for t in scenario_targets(case) if t["target_id"] == row)
        target.pop("label")
        change = WhatIfRequest(**target, confirmed=True, proposed=proposed)
        simulated = apply_change(case, change)
        assert (await run(simulated)).verdict.review["outcome"] == expected
