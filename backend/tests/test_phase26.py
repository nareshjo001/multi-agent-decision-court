"""The same observed line may play two roles but may not stand for a different test."""
from copy import deepcopy

import pytest

from app.main import app  # noqa: F401 — initialize the same modules as the application
from app.services.report_generator import evidence_summary


def ref():
    return dict(evidence_id="a", source_id="s", snapshot="1", revision="v1",
                location=dict(path="proof.txt", quote_line=2, workload="80 RPS"), option="A",
                quote="A | p95 latency = 121 ms", meets=True)


def summary(a, b):
    return evidence_summary(dict(checks=[
        dict(label="p95 latency < 150 ms", hard=False, kind="claim", citations=[a]),
        dict(label="p95 latency < 100 ms", hard=True, kind="requirement", citations=[b])]))


def test_freshness_context_is_not_an_opposing_measurement():
    quote = "Index only | Staleness = 0 ms"
    reading = dict(ref(), option="Index only", quote=quote)
    context = dict(evidence_id="a", line=2, quote=quote, snapshot="1", option="Index only")
    row = dict(kind="requirement", label="Staleness <= 0 ms", hard=True,
               citations=[reading], context=[context])
    line, = evidence_summary(dict(checks=[row]))
    assert line.count(quote) == 1 and "(meets)" in line and "misses" not in line
    row["citations"] = []
    assert evidence_summary(dict(checks=[row])) == []


def test_observation_roles_survive_grouping():
    a = ref()
    b = deepcopy(a)
    b["meets"] = False
    line, = summary(a, b)
    assert line.count("proof.txt line 2") == 1 and "80 RPS" in line
    assert "Claim p95 latency < 150 ms (meets)" in line and "Hard requirement p95 latency < 100 ms (misses)" in line


@pytest.mark.parametrize("key", ["revision", "source_id", "snapshot", "evidence_id", "option", "quote",
                                 "workload", "quote_line", "path"])
def test_distinct_observations(key):
    a = ref()
    b = deepcopy(a)
    (b if key in b else b["location"])[key] = "different"
    assert len(summary(a, b)) == 2
