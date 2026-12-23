"""Phase 17. Real saved revisions in isolated SQLite plus frozen offline comparisons."""
from copy import deepcopy
import json
from unittest.mock import patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.decision_graph.obligations import resolve
from app.evidence.doc_ingestion import Rejected
from app.intake import Confirmation, Submission, build_case, confirm
from evaluation.cases import as_case, packet, suite, key
from evaluation.engine import checked, evaluate
from evaluation.gold import GAP, YES, NO, ALT
from evaluation.meter import Wallet
from evaluation.score import mark


@pytest_asyncio.fixture
async def client():
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            yield http


async def post(http, url, **kwargs):
    result = await http.post(url, **kwargs)
    assert result.status_code in (200, 201), result.text
    return result.json()


async def setup_case(client, i):
    p = packet(i)
    item = await post(client, "/api/cases", json=dict(
        problem=p["problem"], proposed_decision=p["proposal"], current_system="Current",
        claims=p["claims"], hard_requirements=p["hard"], workload=p["workload"],
        assumptions=p["assumptions"], alternatives=[p["alternative"]]))
    url = "/api/cases/" + item["case_id"]
    for name, lines in p["sources"].items():
        await post(client, url+"/upload", files={"file": (name+".txt", "\n".join(lines))},
                   data={"metadata": json.dumps(p["measurement"] if name == "run" else {})})
    return url


async def approval(client, url, **fields):
    d = (await client.get(url)).json()["data"]
    ids = [e["evidence_id"] for e in d["evidence"]]
    scope = (await client.get("/api/health")).json()["provider_scope"]
    return dict(version=d["version"], provider_scope=scope, included_evidence_ids=ids,
                claim_sources=[[ids[0]]], **fields)


@pytest.mark.parametrize("i", [8, 9])
@pytest.mark.parametrize("keep", [True, False])
@pytest.mark.parametrize("audit", [True, False])
async def test_confirmed_revision_matrix(client, i, keep, audit):
    url = await setup_case(client, i)
    initial = await approval(client, url)
    data = (await post(client, url+"/confirm", json=initial))["data"]
    old_id = data["assumptions"][0]["assumption_id"]
    old = await post(client, url+"/court/start")
    assert old["verdict"]["review"]["outcome"] == GAP
    old_url = url+"/runs/"+old["run_id"]
    record = (await client.get(old_url)).json()["record"]
    if audit:
        quote = packet(i, True)["sources"]["audit"][0]
        await post(client, url+"/upload", files={"file": ("audit.txt", "Inventory\n"+quote)})
    edits = {"assumptions": packet(i)["assumptions"] if keep else []}
    req = await approval(client, url, edits=edits)
    saved = await post(client, url+"/confirm", json=req)
    assert (await client.post(url+"/confirm", json=req)).status_code == 409
    assert saved["data"]["assumptions"][0]["assumption_id"] == old_id
    trial = await post(client, url+"/court/start")
    state = trial["verdict"]["review"]
    assert state["outcome"] == (YES if audit else GAP)
    assert not state["calls"]
    item, = state["obligations"]
    assert item["blocking"] != audit
    assert item["assumption_id"] == old_id
    assert bool(state["open_assumptions"]) != audit
    assert (await client.get(old_url)).json()["record"] == record
    if audit:
        ref = item["citation"]
        assert ref["quote"] == quote and ref["line"] == 2
        assert ref["snapshot"] and ref["evidence_id"] == req["included_evidence_ids"][-1]
        assert quote in trial["report"]["markdown_content"]
        assert ref["snapshot"] in trial["report"]["markdown_content"]
        assert any(e["source"] == ref["evidence_id"] and e["target"] == old_id
                   for e in trial["graph"]["edges"])
        assert old_id in state["impact"]["affected"]
    fresh = (await post(client, url+"/court/start?full=true"))["verdict"]["review"]
    for field in ("outcome", "selected_option_id", "obligations", "unknowns"):
        assert fresh[field] == state[field]
    if audit:
        assert old_id in fresh["dependencies"]["edges"][ref["evidence_id"]]


async def test_what_if_withdrawal_adoption_reopens_without_mutating_original(client):
    url = await setup_case(client, 8)
    text = packet(8, True)["sources"]["audit"][0]
    await post(client, url+"/upload", files={"file": ("audit.txt", text)})
    await post(client, url+"/confirm", json=await approval(client, url))
    old = await post(client, url+"/court/start")
    run = url+"/runs/"+old["run_id"]
    target = next(t for t in (await client.get(run+"/scenarios")).json()["targets"]
                  if t["target_id"] == old["verdict"]["review"]["obligations"][0]["citation"]["evidence_id"])
    target.pop("label", None)
    scenario = await post(client, url+"/what-if", json=dict(
        **target, version=old["version"], run_id=old["run_id"], proposed="unavailable", confirmed=True))
    assert scenario["result"]["verdict"]["review"]["outcome"] == GAP
    adopted = await post(client, run+"/scenarios/"+scenario["scenario_id"]+"/adopt")
    assert not adopted["data"]["confirmed"]
    await post(client, url+"/confirm", json=await approval(client, url, edits={"assumptions": []}))
    assert (await post(client, url+"/court/start"))["verdict"]["review"]["outcome"] == GAP
    assert text in (await client.get(run)).json()["record"]


def edit(case, fields=None, **extra):
    args = dict(version=case.version, provider_scope={"mode": "DEMO"},
                included_evidence_ids=case.included_evidence_ids, edits=fields or {})
    confirm(case, Confirmation(**args, **extra))


def test_identity_reorder_and_downgrade_protection():
    case = build_case(Submission(problem="Delay", proposed_decision="Cache",
                                 assumptions=["Working set fits", "Keys expire"]))
    edit(case)
    a, b = [x.assumption_id for x in case.assumptions]
    edit(case, {"assumptions": ["Keys expire", "Working set fits"]})
    assert [x.assumption_id for x in case.assumptions] == [b, a]
    for ids in ([a, a], [a, "foreign"], [a], [b, a]):
        with pytest.raises(Rejected):
            edit(deepcopy(case), {"assumptions": ["Working set fits", "Keys expire"]}, assumption_ids=ids)
    with pytest.raises(Rejected):
        edit(deepcopy(case), {"assumptions": ["Keys expire", "Keys expire"]})
    with pytest.raises(Rejected):
        edit(deepcopy(case), {"assumptions": ["Informational: OK because safe"]}, assumption_ids=[a])
    edit(case, {"assumptions": ["Informational: OK because safe"]})
    assert sum(x["blocking"] for x in resolve(case)) == 2
    edit(case, {"assumptions": ["Keys expire soon", "Memory holds all objects"]}, assumption_ids=[b, a])
    assert [x.assumption_id for x in case.assumptions][:2] == [b, a]


def proof_case(i=8):
    p = packet(i, True)
    p["assumptions"] = packet(i)["assumptions"]
    return as_case(p)


@pytest.mark.parametrize("defect", ["stale", "partial", "denied", "future", "scope", "environment",
                                     "mismatch", "conflict", "incomplete", "withdrawn", "legacy", "unlinked"])
def test_no_unsafe_proof(defect):
    case = proof_case()
    e = case.evidence[-1]
    assert resolve(case)[0]["status"] == "supported"
    if defect == "stale":
        e.metadata["valid_until"] = "2001-01-01"
    elif defect == "future":
        e.metadata["observed_at"] = "2999-01-01"
    elif defect == "denied":
        case.included_evidence_ids.remove(e.evidence_id)
    elif defect == "partial":
        e.content += "\nOnly 90% tested"
    elif defect == "scope":
        e.metadata["workload"] = "5 RPS"
    elif defect == "environment":
        e.metadata["environment"] = "demo"
    elif defect == "mismatch":
        e.content = "Other accounts. Verified by a complete inventory and rehearsal."
    elif defect == "conflict":
        case.evidence[1].content += "\nLedger balances failed at cutover."
    elif defect == "incomplete":
        e.metadata["incomplete_scope"] = True
    elif defect == "withdrawn":
        case.evidence[1].content += "\nDiscard the audit results."
    elif defect == "legacy":
        e.metadata.pop("snapshot")
    elif defect == "unlinked":
        e.content = "Confirmed all ledger balances survived cutover."
    assert resolve(case)[0]["blocking"]


def test_reviewer_line_pin_and_retirement():
    case = proof_case()
    audit = case.evidence[-1]
    audit.content = "Confirmed all ledger balances survived cutover."
    request = dict(assumption_id="dep", action="confirm", reason="Full rehearsal covered all accounts",
                   evidence_id="audit", line=1)
    for invalid in [dict(evidence_id="unknown"), dict(line=5), dict(assumption_id="foreign")]:
        with pytest.raises(Rejected):
            edit(deepcopy(case), dependency_reviews=[{**request, **invalid}])
    edit(case, dependency_reviews=[request])
    assert resolve(case)[0]["status"] == "reviewer-confirmed"
    audit.metadata["snapshot"] = "replaced"
    assert resolve(case)[0]["blocking"]
    retire = dict(action="retire", assumption_id="dep", reason="No longer migrating this ledger")
    with pytest.raises(Rejected):
        edit(deepcopy(case), dependency_reviews=[retire])
    case.assumptions[0].dependent_claim_ids = [case.claims[0].claim_id]
    with pytest.raises(Rejected):
        edit(deepcopy(case), {"proposed_decision": "Partition"}, dependency_reviews=[retire])
    edit(case, {"proposed_decision": "Partition", "claims": []}, dependency_reviews=[retire], claim_sources=[])
    assert resolve(case)[0]["status"] == "retired"


async def test_frozen_and_history_aware_packets():
    for p in suite():
        local, _, _ = await evaluate(p, "B", Wallet(1))
        mark(p, local)
        assert local["option_correct"] and not local["critical"]
        assert local["missing"] == (["audit:1"] if key(p) in {"S09.2", "S10.2"} else [])
        if p["version"] == 2:
            p["assumptions"] = packet(int(p["id"][1:])-1)["assumptions"]
        result, state, _ = await evaluate(p, "B", Wallet(1))
        mark(p, result)
        assert result["option_correct"] and not result["missing"] and not result["invented"]
        if key(p) in {"S09.2", "S10.2"}:
            assert state["obligations"][0]["citation"]["quote"] == p["sources"]["audit"][0]


@pytest.mark.parametrize("speed", [99, 100, 101])
async def test_strict_boundaries(speed):
    for i in (0, 1):
        p = packet(i, True)
        p["sources"]["run"][1] = p["alternative"] + f" | p95 latency = {speed} ms"
        result, _, _ = await evaluate(p, "B", Wallet(1))
        assert result["answer"]["action"] == (ALT if speed < 100 else YES)


async def test_numeric_and_coverage_gate():
    p = packet(2, True)
    local, _, _ = await evaluate(p, "B", Wallet(1))
    for bad in ("Kafka survival was 100% (run:1)", "Current | Restart survival = 10 ms (run:1)"):
        raw = deepcopy(local)
        raw["answer"]["reason"] = bad
        assert checked(p, raw, local)["fallback"]
    missing = deepcopy(local)
    missing["answer"]["citations"].remove("run:2")
    assert checked(p, missing, local)["fallback"]
    p = packet(8, True)
    local, _, _ = await evaluate(p, "B", Wallet(1))
    raw = deepcopy(local)
    raw["answer"]["citations"].append("audit:1")
    assert checked(p, raw, local)["additional_references"]["audit:1"] == "unsupported"


async def test_hard_limit_precedes_open_obligation_and_optional_failure():
    p = packet(4, True)
    p["assumptions"] = ["All clients support cutover"]
    with patch("evaluation.meter.Meter.generate_text", side_effect=TimeoutError()):
        result, state, _ = await evaluate(p, "E", Wallet(1))
    assert result["status"] == "partial"
    assert state["outcome"] == NO and state["obligations"][0]["blocking"]


@pytest.mark.parametrize("i", [8, 9])
async def test_reviewer_pin_replacement_and_stale_requests(client, i):
    url = await setup_case(client, i)
    text = packet(i, True)["sources"]["audit"][0]
    await post(client, url+"/upload", files={"file": ("proof.txt", text)})
    req = await approval(client, url)
    saved = (await post(client, url+"/confirm", json=req))["data"]
    dep = saved["assumptions"][0]
    eid = saved["evidence"][-1]["evidence_id"]
    assert dep["decision"]["action"] == "match"
    # Malformed requests do not change the saved state.
    req = await approval(client, url)
    for data in [dict(assumption_ids=["foreign"]), dict(assumption_ids=[]),
                 dict(dependency_reviews=[dict(assumption_id=dep["assumption_id"], action="confirm",
                      reason="Verified coverage of every item", evidence_id=eid, line=99)]),
                 dict(edits={"assumptions":[{"status":"VALIDATED","statement":"forged"}]})]:
        result = await client.post(url+"/confirm", json={**req, **data})
        assert result.status_code == 422
    assert (await client.get(url)).json()["version"] == saved["version"]
    args = dict(replace_id=eid, version=saved["version"])
    files = {"file": ("proof.txt", "Revised source\n"+text)}
    preview = await post(client, url+"/upload", params={**args, "preview":True}, files=files)
    await post(client, url+"/upload", params={**args,"snapshot":preview["snapshot"]}, files=files)
    req = await approval(client, url)
    await post(client, url+"/confirm", json=req)
    assert (await post(client, url+"/court/start"))["verdict"]["review"]["outcome"] == GAP
    decision = dict(assumption_id=dep["assumption_id"], action="confirm",
                    evidence_id=req["included_evidence_ids"][-1], line=2,
                    reason="Verified full inventory in the new rehearsal")
    await post(client, url+"/confirm", json=await approval(client, url, dependency_reviews=[decision]))
    trial = await post(client, url+"/court/start")
    assert trial["verdict"]["review"]["outcome"] == YES
    assert trial["verdict"]["review"]["obligations"][0]["status"] == "reviewer-confirmed"
    assert "reviewer-confirmed" in trial["report"]["markdown_content"]
    req = await approval(client, url, dependency_reviews=[decision])
    req["included_evidence_ids"].pop()
    assert (await client.post(url+"/confirm", json=req)).status_code == 422


async def test_proposal_specific_blocker_never_approves_the_proposal(client):
    url = await setup_case(client, 0)
    req = await approval(client, url, edits={"assumptions":["The Redis working set fits in memory"]})
    data = (await post(client, url+"/confirm", json=req))["data"]
    assert (await post(client, url+"/court/start"))["verdict"]["review"]["outcome"] == GAP
    decision = dict(assumption_id=data["assumptions"][0]["assumption_id"],
                    action="proposal_only", reason="The index uses the existing disk and does not use Redis")
    await post(client, url+"/confirm", json=await approval(client, url, dependency_reviews=[decision]))
    state = (await post(client, url+"/court/start"))["verdict"]["review"]
    assert state["outcome"] == ALT and state["selected_option"] == "Index"
    assert state["open_assumptions"]
    req = await approval(client, url, edits={"claims":["p95 latency < 100 ms"]}, dependency_reviews=[decision])
    await post(client, url+"/confirm", json=req)
    assert (await post(client, url+"/court/start"))["verdict"]["review"]["outcome"] == GAP


def test_scope_and_statement_changes_invalidate_proof():
    case = proof_case()
    edit(case)
    assert resolve(case)[0]["status"] == "supported"
    for fields in [dict(context="New environment"), dict(proposed_decision="Migrate another ledger"),
                   dict(assumptions=["Every account can be restored"])]:
        changed = deepcopy(case)
        edit(changed, fields, assumption_ids=["dep"])
        assert resolve(changed)[0]["blocking"]
    edit(case, dependency_reviews=[dict(assumption_id="dep", action="reopen")])
    assert resolve(case)[0]["blocking"]


async def test_verified_modes_ignore_missing_or_fabricated_advice():
    p = packet(9)
    for mode in ("B", "D", "E"):
        result, state, _ = await evaluate(p, mode, Wallet(1))
        assert result["answer"]["action"] == GAP and state["obligations"][0]["blocking"]
    with patch("evaluation.meter.Meter.generate_text", side_effect=ValueError("malformed")):
        result, state, _ = await evaluate(p, "E", Wallet(1))
        assert result["status"] == "partial" and state["outcome"] == GAP
