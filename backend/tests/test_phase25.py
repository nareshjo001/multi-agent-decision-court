"""Editable suggestions and local limit preview."""
import pytest
from test_intake import client  # noqa: F401 — shared offline application fixture


NOTES = ("Search takes 380 ms at p95 on PostgreSQL at 600 requests per second. "
         "We want to add Redis to get p95 below 150 ms. We cannot serve stale prices. "
         "A covering index might be enough. Our 90 ms Redis test used only 60 requests per second.")


def test_prose_is_not_proof():
    from app.intake import Submission, build_case
    case = build_case(Submission(raw_text=NOTES))
    assert case.current_system == "PostgreSQL" and case.workload == "600 RPS"
    assert case.proposed_decision == "add Redis" and case.target_metric == "p95 latency < 150 ms"
    assert case.alternatives[0].title == "covering index"
    assert case.raw_text == NOTES and not case.claims and not case.evidence
    assert "freshness" in case.known_gaps[0] and "60 requests" in case.known_gaps[1]


def test_conflicting_and_negated_suggestions():
    from app.intake import Submission, build_case
    case = build_case(Submission(raw_text=NOTES + " Also 300 RPS. We want to add Redis to get p95 below 90 ms."))
    assert not case.workload and not case.target_metric
    assert not case.claims and not case.requirements and not case.confirmed
    case = build_case(Submission(raw_text="Workload: 90 RPS\nTarget: Cost < 12\n" + NOTES))
    assert case.workload == "90 RPS" and case.target_metric == "Cost < 12"
    assert len(case.known_gaps) >= 4
    case = build_case(Submission(raw_text="We do not want to add Redis to get p95 below 50 ms."))
    assert case.known_gaps and not case.target_metric and not case.claims


@pytest.mark.asyncio
@pytest.mark.parametrize("goal,units,claim,hard", [
    ("p95 latency < 175 ms", "", True, False),
    ("p95 latency below 175", "ms", True, False),
    ("p95 latency <= 175 ms", "", False, True),
    ("p99 latency < 175 ms", "", False, False),
    ("unknown", "", None, None),
    ("not p95 latency < 175 ms", "", None, None),
])
async def test_preview(client, goal, units, claim, hard):
    response = await client.post("/api/cases/preview/target", json=dict(
        target_metric=goal, units=units, claims=["p95 latency < 0.175 s"],
        hard_requirements=["p95 latency <= 175 ms"]))
    if claim is None:
        assert response.status_code == 422
    else:
        assert response.status_code == 200
        assert response.json()["claim"] is claim and response.json()["hard"] is hard
        assert response.json()["limit"].endswith("ms")
