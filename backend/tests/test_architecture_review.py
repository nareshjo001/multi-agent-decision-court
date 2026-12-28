"""Synthetic technical review controls. No provider or persistent database."""
import pytest
from test_intake import client  # noqa: F401

from app.decision_graph.checks import LIMIT, normalize_limit, quantity, assess
from app.orchestration.court_orchestrator import CourtOrchestrator
from evaluation.cases import as_case
from app.schemas.entities import Requirement

REPORT = 'Forklift Market | SYNTHETIC architecture rehearsal | 2026-12-18\nSix engineers, one on-call rotation. Two of the last four releases delayed checkout fixes because a catalog change had to roll back with them. The candidate split gives orders, inventory and catalog separate releases. The modular build keeps one deployment, adds module boundaries and moves catalog indexing off the checkout thread.\nWe replayed 600 requests per second in staging for 30 minutes per build after warm-up, using 80% browsing, 15% cart changes and 5% checkouts. Checkout p95 latency was 418 ms on the current monolith, 218 ms with microservices and 264 ms on the modular monolith.\nThe November sandbox bills were $2900 for the current monolith, $4650 for microservices and $3290 for the modular monolith. These are monthly infrastructure costs for parallel environments, without engineering labor.\nWith the same failed release, the current monolith took 8 manual operational steps and 19 minutes to restore. Microservices needed 11 steps and 7 minutes. The modular monolith took 6 steps and 9 minutes. The drill ended when successful checkouts recovered.\nThe services pilot could ship catalog independently but required tracing, queue monitoring and a second deployment pipeline. The modular build still shares its release window. One drill per build, no production traffic or regional outage.'
REPLAY = 'SYNTHETIC | Checkout replay, staging, 2026-12-18\nCurrent | p95 latency = 418 ms\np95 latency = 218 ms\nModular monolith | p95 latency = 264 ms'
OPS = 'SYNTHETIC | November sandbox billing and December rollback drill\nCurrent | Monthly cost = $2900\nMonthly cost = $4650\nModular monolith | Monthly cost = $3290\nCurrent | Operational steps = 8\nOperational steps = 11\nModular monolith | Operational steps = 6\nCurrent | Rollback time = 19 min\nRollback time = 7 min\nModular monolith | Rollback time = 9 min'
LIMITS = ["p95 latency < 300 ms", "Monthly cost <= $4000", "Operational steps <= 8", "Rollback time <= 10 min"]
PREFERENCE = "Prefer independent catalog releases"


def forklift(mode="report"):
    sources = {"run": REPORT.splitlines() if mode != "rows" else REPLAY.splitlines()}
    if mode == "both":
        sources["speed"] = REPLAY.splitlines()
    if mode != "report":
        sources["ops"] = OPS.splitlines()
    case = as_case(dict(id="forklift-" + mode, version=1, workload="600 RPS",
                        proposal="Split orders, inventory and catalog into microservices",
                        problem="Slow checkout and coupled releases", alternative="Modular monolith",
                        assumptions=[], claims=LIMITS[:1], hard=LIMITS, sources=sources,
                        measurement=dict(origin="measurement", workload="600 RPS", units="ms",
                                         environment="staging", time_window="30 minutes", percentile="p95",
                                         methodology="Warm replay", observed_at="2026-12-18")))
    case.current_system = "Current monolith"
    case.requirements.append(Requirement(req_id="pref", description=PREFERENCE, is_critical=False))
    case.review_mode = "verified"
    for item in case.evidence[1:]:
        item.metadata.update({k:v for k,v in case.evidence[0].metadata.items() if k in ("workload","units","environment","time_window","percentile","methodology","observed_at","origin")})
    return case


@pytest.mark.parametrize("duration,op,passes", [
    ("540 s", "<", True), ("9 min", "<", True), ("0.15 h", "<", True),
    ("600 seconds", "<=", True), ("600 s", "<", False), ("19 minutes", "<=", False),
])
def test_drill(duration, op, passes):
    case = forklift()
    case.requirements[-2].description = "Rollback time " + op + " 10 min"
    source = case.evidence[0]
    source.content = "Rollback time = " + duration
    def result():
        return assess(case, "test", case.requirements[-2], [source])
    assert not result().citations
    source.metadata["definitions"] = {"rollback time": "failed release to checkout recovery, single drill"}
    assert result().citations[0].meets is passes
    for metric in ("mean recovery time", "recovery time", "regional outage time"):
        source.content = metric + " = " + duration
        assert not result().citations


@pytest.mark.parametrize("label,valid", [
    ("Deployment frequency >= 3 deployments/week", True), ("Deployments per week >= 4", True),
    ("Deployments per week >= 3/month", False), ("Manual interventions per release <= 1", True),
    ("Manual interventions per release <= 0.5", False), ("Manual interventions <= 3", False),
    ("Mean recovery time < 5 min", True), ("Rollback time < 9", False), ("Latency per release < 2", False),
])
def test_definition(label, valid):
    match = LIMIT.fullmatch(normalize_limit(label))
    assert bool(match and quantity(match)) is valid


from app.evidence.observations import Interpretation, candidates, record, Rejected
from app.intake import as_draft


def approve(case, judgments=False):
    draft = as_draft(case)
    p = candidates(draft, case.evidence, case.version)
    edits = dict(readings=[dict(key=r["key"], option=r["option"]) for r in p["readings"]],
                 definitions={"rollback time": "Failed release to restored checkouts, one drill each"})
    if judgments:
        key = next(line["key"] for line in p["lines"] if line["line"] == 6)
        edits["judgments"] = [dict(key=key, option=option, criterion=PREFERENCE, stance=status, reason=reason)
                              for option, status, reason in [
                                  ("Proposal", "supports", "Catalog shipped independently in the pilot"),
                                  ("Modular monolith", "opposes", "Still shares the release window")]]
    record(case, draft, Interpretation(**edits), "owner")
    return case


async def run(case, prior=None, force=False):
    court = CourtOrchestrator()
    court.baseline, court.force_full = prior, force
    result = await court.execute_court_session(case.model_copy(deep=True), run_id="run-" + str(case.version))
    assert result.verdict.review["calls"] == []
    return result


async def test_narrative_parity():
    case = forklift()
    draft = as_draft(case)
    p = candidates(draft, case.evidence, 1)
    assert len(p["readings"]) == 12
    assert all(r["option"] and r["quote"][r["start"]:r["end"]] == r["raw"] for r in p["readings"])
    assert not any(r["citations"] for r in (await run(case)).verdict.review["checks"])
    expected = {("Current", "418", "2900", "8", "1140"), ("Proposal", "218", "4650", "11", "420"),
                ("Modular monolith", "264", "3290", "6", "540")}
    for mode in ("report", "rows", "both"):
        result = await run(approve(forklift(mode)))
        review = result.verdict.review
        assert review["outcome"] == "NOT_JUSTIFIED"
        refs = [c for r in review["checks"] if r["hard"] for c in r["citations"]]
        actual = {(c["option"], c["metric"], c["value"]) for c in refs}
        assert actual == {(name, metric, val) for name, *values in expected for metric, val in zip(
            ("p95 latency", "monthly cost", "operational steps", "rollback time"), values)}
        if mode == "report":
            assert {c["location"]["quote_line"] for c in refs} == {3, 4, 5}
            assert all(c["location"]["raw"] in c["quote"] for c in refs)


def test_no_invented_or_stale_proof():
    case = forklift()
    item = case.evidence[0]
    draft = as_draft(case)
    item.content = ("Modular monolith recorded p95 latency of 0.15 s. Current logged 410 ms.\n"
                    "Observed 124 ms.\nProposal did not reach 10 ms.\nTarget 140 ms.\n"
                    "Forecast 90 ms.\nWithdrawn 222 ms.")
    rows = candidates(draft, [item], 1)["readings"]
    assert [r["option"] for r in rows] == ["Modular monolith", "Current", ""]
    edits = Interpretation(readings=[dict(key=rows[0]["key"], option="Modular monolith")])
    with pytest.raises(Rejected):
        record(case, draft, Interpretation(readings=[dict(key="fabricated", option="Proposal")]), "owner")
    item.content = item.content.replace("0.15", "0.13")
    with pytest.raises(Rejected):
        record(case, draft, edits, "owner")
    item.metadata["path"] = "config.yaml"
    assert not candidates(draft, [item], 1)["readings"]


async def test_pilot_and_scope():
    case = approve(forklift(), True)
    result = await run(case)
    r = result.verdict.review
    assert r["outcome"] == "NOT_JUSTIFIED" and not r["selected_option"]
    assert "$650/month over" in r["reason"] and "3 steps over" in r["reason"]
    assert r["investigation"]["option"] == "Modular monolith"
    assert "shares the release" in r["investigation"]["summary"]
    assert "60 seconds" in r["investigation"]["summary"]
    assert len(r["questions"]) == 3
    assert any(e["properties"].get("purpose") == "judgment" for e in result.graph_data["edges"])
    case.requirements[-1].is_critical = True
    assert not (await run(case)).verdict.review["investigation"]["option"]


@pytest.mark.parametrize("change", ["cap", "recovery", "withdraw", "disagree", "workload", "unconfirmed"])
async def test_equivalent_rechecks(change):
    case = approve(forklift("rows"))
    prior = (await run(case)).verdict.review
    case.version += 1
    if change == "cap":
        case.requirements[1].description = "Monthly cost <= $5000"
    elif change == "recovery":
        case.requirements[3].description = "Rollback time <= 8 min"
    elif change == "withdraw":
        case.included_evidence_ids.remove("ops")
    elif change == "workload":
        case.workload = "1200 RPS"
    elif change == "unconfirmed":
        case.evidence[-1].metadata.pop("definitions")
    else:
        item = case.evidence[-1]
        item.content += "\nModular monolith | Rollback time = 12 min"
        item.metadata["line_end"] += 1
    after = (await run(case, prior)).verdict.review
    full = (await run(case, prior, True)).verdict.review
    for field in ("checks", "outcome", "reason", "comparison_table", "investigation", "next_check", "unknowns"):
        assert after.get(field) == full.get(field)
    if change == "cap":
        assert after["impact"]["recomputed"] == ["R1"]
        assert "Operational steps" in after["reason"]
        assert after["investigation"]["option"] == "Modular monolith"
    else:
        assert not after.get("investigation", {}).get("option")
    if change in ("recovery", "disagree", "unconfirmed"):
        assert "Rollback time" in after["investigation"]["summary"]


async def test_redis_and_index_boundaries():
    from test_local_evaluation import build
    original = build("index")
    original.review_mode = "verified"
    first = original.model_copy(deep=True)
    first.included_evidence_ids = ["current", "cache", "ops", "indexOps"]
    second = original.model_copy(deep=True)
    second.included_evidence_ids = ["index", "fresh"]
    for case in (first, second):
        assert (await run(case)).verdict.review["outcome"] == "INSUFFICIENT_EVIDENCE"
    baseline = (await run(original)).verdict.review
    assert baseline["selected_option"] == "Index only"
    for key, expected in [(160, None), (161, "Index only"), ("load", None), ("ops", None)]:
        case = original.model_copy(deep=True)
        case.version += 1
        if key == "load":
            case.workload = "1000 RPS"
        elif key == "ops":
            case.included_evidence_ids = ["current", "cache", "index", "fresh"]
        else:
            case.requirements[0].description = f"p95 latency < {key} ms"
        result = (await run(case, baseline)).verdict.review
        assert result["selected_option"] == expected
        assert not any(c["value"] == "90" for r in result["checks"] for c in r["citations"])
        full = (await run(case, baseline, True)).verdict.review
        for field in ("checks", "outcome", "reason", "comparison_table", "investigation", "next_check"):
            assert result.get(field) == full.get(field)


async def test_unordered_choices():
    from app.schemas.entities import Alternative
    case = approve(forklift("rows"))
    case.alternatives.append(Alternative(alt_id="other", title="Other", description="Other"))
    for item in case.evidence:
        item.content += "\n" + "\n".join(s.replace("Modular monolith", "Other").replace("3290", "3800")
                                         .replace("264 ms", "205 ms") for s in item.content.splitlines()
                                         if s.startswith("Modular monolith"))
        item.metadata["line_end"] = len(item.content.splitlines())
    for _ in range(2):
        result = (await run(case)).verdict.review["investigation"]
        assert not result["option"] and "priority" in result["summary"]
        case.alternatives.reverse()
    case.comparison_priority = "latency"
    assert (await run(case)).verdict.review["investigation"]["option"] == "Other"
    case.comparison_priority = "cost"
    assert (await run(case)).verdict.review["investigation"]["option"] == "Modular monolith"
    case.evidence[0].content = case.evidence[0].content.replace("418 ms", "215 ms")
    case.evidence[1].content = case.evidence[1].content.replace("19 min", "9 min")
    assert "Retain" in (await run(case)).verdict.review["investigation"]["summary"]
    case.requirements[1].description = "Monthly cost <= $2000"
    assert "No eligible" in (await run(case)).verdict.review["investigation"]["summary"]


@pytest.mark.parametrize("metric,unit,period", [
    ("Manual interventions per release", "2", "three releases"),
    ("Deployments per week", "2", "one week"),
])
def test_scope_and_period(metric, unit, period):
    case = forklift()
    source = case.evidence[0]
    case.requirements[0].description = metric + " >= 2"
    source.content = metric + " = " + unit
    source.metadata.update(time_window=period, definitions={metric.lower(): "Invoice service, same build"})
    def verified():
        return assess(case, "test", case.requirements[0], [source]).citations
    assert verified()
    if "week" in metric:
        source.metadata["time_window"] = "a month"
        assert not verified()
        source.metadata["time_window"] = period
    source.content += " hours"
    assert not verified()
    source.content = metric + " = -1"
    assert not verified()


async def test_stale_and_replaced_source_and_what_if(client):
    from test_intake import create, upload, approval
    case = forklift()
    draft = as_draft(case).model_dump()
    path = await create(client, draft)
    meta = {k: case.evidence[0].metadata[k] for k in (
        "origin", "observed_at", "workload", "environment", "methodology", "time_window", "units", "percentile")}
    response = await upload(client, path, "drill.txt", REPORT, meta)
    assert response.is_success
    body = await approval(client, path)
    selected = body["included_evidence_ids"]
    preview = (await client.post(path + "/observations", params={"version": body["version"]},
                                 json=dict(draft=draft, included=selected))).raise_for_status().json()
    readings = [dict(key=r["key"], option=r["option"]) for r in preview["readings"]]
    edits = dict(definitions={"rollback time": "one failed release to restored checkout"}, readings=readings)
    assert (await client.post(path + "/confirm", json={**body, "interpretation": edits,
                                                       "included_evidence_ids": []})).status_code == 422
    body["interpretation"] = edits
    (await client.post(path + "/confirm", json=body)).raise_for_status()
    assert (await client.post(path + "/confirm", json=body)).status_code == 409
    trial = (await client.post(path + "/court/start")).raise_for_status().json()
    review = trial["verdict"]["review"]
    assert review["investigation"]["option"] == "Modular monolith"
    saved = path + "/runs/" + review["run_id"]
    original = (await client.get(saved + "/record")).content
    assert review["investigation"]["summary"].encode() in original
    targets = (await client.get(saved + "/scenarios")).json()["targets"]
    for label, proposed, expected in [("Monthly cost", "5000", "Modular monolith"), ("Rollback time", "8", None)]:
        target = next(t for t in targets if t["label"].startswith(label)).copy()
        target.pop("label")
        scenario = (await client.post(path + "/what-if", json=dict(
            **target, version=review["version"], run_id=review["run_id"], proposed=proposed, confirmed=True)))
        changed = scenario.raise_for_status().json()["result"]["verdict"]["review"]
        assert changed["investigation"]["option"] == expected and changed["calls"] == []
        assert len(changed["impact"]["reused"]) == 5
    replace = dict(replace_id=selected[0], version=review["version"])
    new = REPORT.replace("264 ms", "409 ms")
    digest = (await upload(client, path, "drill.txt", new, meta, preview=True, **replace)).json()["snapshot"]
    (await upload(client, path, "drill.txt", new, meta, snapshot=digest, **replace)).raise_for_status()
    newer = await approval(client, path)
    assert (await client.post(path + "/confirm", json=dict(**newer, interpretation=edits))).status_code == 422
    assert (await client.get(saved + "/record")).content == original


async def test_confirmed_and_pending_conflict():
    case = forklift()
    source = case.evidence[0]
    source.content += "\nModular monolith needed 14 minutes to restore after a failed release."
    source.metadata["line_end"] += 1
    approve(case)
    review = (await run(case)).verdict.review
    assert not review["investigation"]["option"]
    assert "disputed" in review["investigation"]["summary"]
    confirmed = source.metadata["observations"]
    edits = Interpretation(readings=[dict(key=r["key"], option=r["option"]) for r in confirmed[:-1]],
                           definitions=source.metadata["definitions"])
    record(case, as_draft(case), edits, "owner")
    review = (await run(case)).verdict.review
    assert not review["investigation"]["option"]
    assert any("Unconfirmed rollback" in s for row in review["checks"] for s in row["gaps"])


def test_explicit_span_only():
    case = forklift()
    item = case.evidence[0]
    item.content = "The drill finished in 555 seconds.\nThe drill was expected to take 5 minutes."
    draft = as_draft(case)
    reading, = candidates(draft, [item], 1)["readings"]
    assert not reading["option"] and reading["raw"] == "555 seconds"
    edits = Interpretation(readings=[dict(key=reading["key"], option="Current")],
                           definitions={"rollback time": "single release failure until restored"})
    record(case, draft, edits, "owner")
    ref, = assess(case, "test", case.requirements[3], [item]).citations
    assert ref.option == "Current" and ref.value == "555"
    draft.workload = "900 RPS"
    with pytest.raises(Rejected):
        record(case, draft, edits, "owner")
