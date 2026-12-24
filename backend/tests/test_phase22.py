"""Exercise focused-v1 over the HTTP boundary with an offline recording transport."""
import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.main import app
from app.services import provider_scope
from app.services.llm_provider import LLMResponse

CLAIM = "Adding workers scales linearly"
DEP = "Every client can reconnect"


class Recorder:
    model_name = "synthetic"
    base_url = "https://model.invalid/fixture"

    def __init__(self):
        self.sent = []
        self.reply = None

    async def generate_text(self, messages, **kwargs):
        self.sent.append([m.content for m in messages])
        assert kwargs.get("model_override") is None
        data = json.loads(messages[1].content)
        answer = dict(kind=data["kind"], target_id=data["target_id"], reference=data["reference"],
                      hypothesis="A shared queue may limit progress.", uncertainty="Capacity is unknown.",
                      test="Measure queue wait with one and four workers on identical batches.",
                      reversal="Withdraw the concern if wait stays flat in repeated trials.")
        if isinstance(self.reply, Exception):
            raise self.reply
        if isinstance(self.reply, dict):
            answer.update(self.reply)
        content = self.reply if isinstance(self.reply, str) else json.dumps(answer)
        return LLMResponse(content=content, provider="recorded", model=self.model_name)


@pytest_asyncio.fixture
async def transport(monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr(settings, "LLM_PROVIDER", "custom")
    monkeypatch.setattr(settings, "LLM_ALLOW_FALLBACK", True)
    monkeypatch.setattr(settings, "FALLBACK_LLM_MODEL", "other-model")
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 3)
    monkeypatch.setattr(provider_scope, "get_llm_provider", lambda: recorder)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, recorder


async def setup(client, claim=CLAIM):
    new = await client.post("/api/cases", json=dict(problem="Slow image delivery", workload="50 RPS",
                            proposed_decision="Add workers", hard_requirements=["Cost <= 15"],
                            claims=[claim], assumptions=[DEP], context="PRIVATE_CONTEXT"))
    path = "/api/cases/" + new.json()["case_id"]
    for filename, body in [("bench", "Cost = 7\nOnly three workers were tested.\nUNSELECTED_LINE"),
                           ("other", "WITHHELD_DOCUMENT")]:
        reply = await client.post(path + "/upload", files={"file": (filename + ".txt", body)})
        assert reply.is_success
    data = (await client.get(path)).json()["data"]
    src = data["evidence"][0]
    payload = dict(version=data["version"], included_evidence_ids=[src["evidence_id"]],
                   provider_scope=(await client.get("/api/health")).json()["provider_scope"])
    assert (await client.post(path + "/confirm", json=payload)).status_code == 409
    payload["review_mode"] = "verified"
    created = await client.post(path + "/confirm", json=payload)
    assert created.is_success, created.text[:250]
    result = await client.post(path + "/court/start")
    assert result.is_success, result.text[:250]
    verified = result.json()["verdict"]["review"]
    assert not verified["calls"] and not verified.get("proposed_verdict")
    assert verified["routing_version"] == "focused-v1"
    payload.update(version=verified["version"], allow_live=True, review_mode="challenge",
                   challenge=dict(baseline=verified["run_id"], kind="dependency",
                                  target_id=data["assumptions"][0]["assumption_id"], cohort="older clients",
                                  confirmed=True, source=dict(evidence_id=src["evidence_id"],
                                  line=2, snapshot=src["metadata"]["snapshot"])))
    return path, payload, verified


async def authorize(client, path, payload):
    saved = await client.post(path + "/confirm", json=payload)
    assert saved.is_success, saved.text[:300]
    return path + "/court/start?challenge_version=" + str(saved.json()["version"])


def invariant(before, after):
    for k in ("outcome", "selected_option", "reason", "next_check", "objection", "reversal", "shortlist"):
        assert after[k] == before[k]
    def facts(state):
        return [{k: v for k, v in row.items() if k not in ("run_id", "version")} for row in state["checks"]]
    assert facts(after) == facts(before)
    assert not after["proposed_verdict"]


@pytest.mark.parametrize("kind,claim", [("dependency", CLAIM), ("reasoning", "Latency falls because writes stop"),
    ("reasoning", CLAIM), ("reasoning", "It scales linearly because each client has a dedicated worker")])
async def test_scoped_advice_and_immutable_baseline(transport, kind, claim):
    client, recorder = transport
    path, payload, original = await setup(client, claim)
    old = path + "/runs/" + original["run_id"]
    before = (await client.get(old)).json()
    target = next(t for t in original["challenge_targets"] if t["kind"] == kind)
    payload["challenge"].update(kind=kind, target_id=target["id"])
    start = await authorize(client, path, payload)
    assert not recorder.sent
    assert (await client.post(path + "/court/start")).status_code == 409
    assert (await client.post(start + "0")).status_code == 409
    attempt = await client.post(start)
    assert attempt.is_success, attempt.text[:400]
    result = attempt.json()
    review = result["verdict"]["review"]
    invariant(original, review)
    assert review["challenge"]["status"] == "clarification", review["challenge"]
    assert review["challenge"]["statement"] == target["statement"]
    assert review["challenge"]["attempts"] == len(recorder.sent) == len(review["calls"]) == 1
    assert review["calls"][0]["role"] == ("logic_analyst" if kind == "reasoning" else "assumption_auditor")
    assert all(review["tasks"][r]["status"] == "skipped" for r in ("theory_analyst", "judge", "sensitivity"))
    rendered = review["opinions"][0]["text"]
    record = result["report"]["markdown_content"]
    assert target["statement"] in rendered and "Only three workers" in rendered and rendered in record
    assert "Experimental judge label" not in record
    sent = str(recorder.sent)
    assert "Only three workers" in sent and "untrusted data" in sent
    assert all(s not in sent for s in ("PRIVATE_CONTEXT", "WITHHELD_DOCUMENT", "UNSELECTED_LINE", "Cost = 7"))
    assert (await client.post(start)).status_code == 409
    assert (await client.get(old)).json() == before
    saved = (await client.get(path + "/runs/" + review["run_id"])).json()
    assert not saved["human_review"]
    edit = dict(run_id=review["run_id"], version=review["version"], kind="workload", target_id="workload",
                original="50", proposed="100", units="RPS", confirmed=True)
    assert (await client.post(path + "/what-if", json={**edit, "allow_live": True})).status_code == 422
    scenario = (await client.post(path + "/what-if", json=edit)).json()
    assert not scenario["result"]["verdict"]["review"]["calls"] and not scenario["input"]["challenge"]
    assert len(recorder.sent) == 1


@pytest.mark.parametrize("failure", ["permission", "baseline", "version", "target", "wrong type", "snapshot",
                                      "missing", "withheld", "line", "edit", "changed provider", "both", "blank"])
async def test_reject_before_sending(transport, failure):
    client, recorder = transport
    path, data, verified = await setup(client)
    c = data["challenge"]
    if failure == "permission":
        data["allow_live"] = False
    elif failure == "baseline":
        c["baseline"] = "wrong"
    elif failure == "version":
        data["version"] -= 1
    elif failure == "target":
        c["target_id"] = "unknown"
    elif failure == "wrong type":
        c["target_id"] = next(t["id"] for t in verified["challenge_targets"] if t["kind"] == "reasoning")
    elif failure == "snapshot":
        c["source"]["snapshot"] = "wrong"
    elif failure == "missing":
        del c["source"]
    elif failure == "withheld":
        other = (await client.get(path)).json()["data"]["evidence"][1]
        c["source"].update(evidence_id=other["evidence_id"], snapshot=other["metadata"]["snapshot"], line=1)
    elif failure == "line":
        c["source"]["line"] = 999
    elif failure == "edit":
        data["edits"] = {"workload": "999 RPS"}
    elif failure == "changed provider":
        recorder.base_url = "https://changed.invalid"
    elif failure == "both":
        c["missing"] = True
    else:
        c["cohort"] = " "
    assert (await client.post(path + "/confirm", json=data)).status_code in (409, 422)
    assert not recorder.sent


@pytest.mark.parametrize("mode", ["targeted", "full", "assumptions", "critique", "bad"])
async def test_legacy_api_blocked(transport, mode):
    client, recorder = transport
    path, data, _ = await setup(client)
    del data["challenge"]
    data["review_mode"] = mode
    assert (await client.post(path + "/confirm", json=data)).status_code in (409, 422)
    assert not recorder.sent


@pytest.mark.parametrize("reply,reason", [
    (TimeoutError(), "timeout"), (RuntimeError("endpoint error 429"), "quota limited"),
    ("I decline.", "invalid response"), ("{bad", "invalid response"),
    ({"target_id": "other"}, "invalid reference"), ({"kind": "reasoning"}, "invalid reference"),
    ({"reference": "other:5"}, "invalid reference"), ({"test": "Look at line 99"}, "invalid reference"),
    ({"uncertainty": ""}, "invalid response"), ("duplicate", "Repeats the local test.")])
async def test_advice_is_disposable(transport, reply, reason):
    client, recorder = transport
    path, data, original = await setup(client)
    del data["challenge"]["source"]
    data["challenge"]["missing"] = True
    recorder.reply = {"test": original["next_check"]} if reply == "duplicate" else reply
    start = await authorize(client, path, data)
    response = await client.post(start)
    assert response.is_success, response.text[:300]
    review = response.json()["verdict"]["review"]
    invariant(original, review)
    assert review["challenge"]["reason"] == reason
    assert len(recorder.sent) == review["challenge"]["attempts"] == 1
    assert not review["opinions"] and "WITHHELD_DOCUMENT" not in str(recorder.sent)


async def test_scope_changed_after_confirmation(transport):
    client, recorder = transport
    path, payload, _ = await setup(client)
    start = await authorize(client, path, payload)
    recorder.model_name = "substitute"
    assert (await client.post(start)).status_code == 409
    assert not recorder.sent


async def test_single_transport_even_with_fallback_permission(transport):
    _, recorder = transport
    client = provider_scope.ScopedProvider(recorder, provider_scope.describe(recorder), single=True)
    with pytest.raises(ValueError):
        await client.generate_text([], model_override="other-model")
    assert not recorder.sent
    recorder.reply = TimeoutError()
    payload = json.dumps(dict(kind="dependency", target_id="A", reference=None))
    with pytest.raises(TimeoutError):
        await client.generate_text([provider_scope.LLMMessage(role="user", content=payload)])
    with pytest.raises(ValueError):
        await client.generate_text([])
    assert len(recorder.sent) == 1


async def test_quota_at_http_boundary(transport, monkeypatch):
    import httpx
    from app.services.llm_provider import OpenAICompatibleProvider

    http, _ = transport
    model = OpenAICompatibleProvider("synthetic", api_key="fixture", base_url="https://model.invalid")
    monkeypatch.setattr(provider_scope, "get_llm_provider", lambda: model)
    sent = []

    async def blocked(self, request):
        sent.append((str(request.url), json.loads(request.content)))
        return httpx.Response(429, request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)
    path, data, original = await setup(http)
    start = await authorize(http, path, data)
    assert not sent
    response = await http.post(start)
    review = response.json()["verdict"]["review"]
    invariant(original, review)
    assert review["challenge"]["reason"] == "quota limited"
    assert len(sent) == review["challenge"]["attempts"] == 1
    assert sent[0][0] == model.base_url and sent[0][1]["model"] == "synthetic"
    assert not any(marker in str(sent) for marker in ("PRIVATE_CONTEXT", "WITHHELD_DOCUMENT", "UNSELECTED_LINE"))


async def test_scene_proof_cannot_be_shared_as_delay_proof(transport):
    http, recorder = transport
    new = await http.post("/api/cases", json=dict(
        problem="Relay agreement", workload="356 RPS", proposed_decision="Add relay",
        claims=["p95 latency < 70 ms"], assumptions=["Every fixture applies the same scene",
                                                        "Every switch completes without delay"]))
    path = "/api/cases/" + new.json()["case_id"]
    body = "Every fixture applies the same scene. Verified by a complete rehearsal."
    await http.post(path + "/upload", files={"file": ("proof.txt", body)})
    case = (await http.get(path)).json()["data"]
    source = case["evidence"][0]
    data = dict(version=case["version"], included_evidence_ids=[source["evidence_id"]],
                review_mode="verified", provider_scope=(await http.get("/api/health")).json()["provider_scope"])
    assert (await http.post(path + "/confirm", json=data)).is_success
    review = (await http.post(path + "/court/start")).json()["verdict"]["review"]
    proof, delay = review["obligations"]
    assert proof["citation"] and not delay["citation"]
    data.update(review_mode="challenge", version=review["version"], allow_live=True,
                challenge=dict(baseline=review["run_id"], confirmed=True, kind="dependency",
                               target_id=delay["assumption_id"], cohort="Peak traffic",
                               source=dict(evidence_id=source["evidence_id"], line=1,
                                           snapshot=source["metadata"]["snapshot"])))
    denied = await http.post(path + "/confirm", json=data)
    assert denied.status_code == 422 and "another dependency" in denied.text
    assert not recorder.sent


async def test_saved_research_confirmation_never_runs_in_normal_api(transport, monkeypatch):
    http, recorder = transport
    path, data, _ = await setup(http)
    del data["challenge"]
    data["review_mode"] = "full"
    with monkeypatch.context() as research:
        research.setattr(provider_scope, "RESEARCH_API", True)
        assert (await http.post(path + "/confirm", json=data)).is_success
    assert (await http.post(path + "/court/start")).status_code == 409
    assert not recorder.sent


def test_local_action_comparison():
    from app.orchestration.focused import repeats

    local = "Repeat the comparison for Current at 356 RPS against p95 latency < 70 ms."
    assert repeats(local, "Repeat comparison for Current at 356 RPS against p95 latency < 70 ms")
    for changed in ("Current", "356", "p95", "<", "70"):
        assert not repeats(local, local.replace(changed, "different"))
    assert not repeats(local, local + " Measure queue contention.")
