"""Locked synthetic cases. Source keys identify one exact line each.

Each target lists expected status, passing and failing sources, and useful
but inadmissible evidence. A source belongs to Proposal unless prefixed.
No labels or expected actions are included in a review input.
"""
from copy import deepcopy

GAP = "INSUFFICIENT_EVIDENCE"
NO = "NOT_JUSTIFIED"
YES = "JUSTIFIED"
SIMPLE = "SIMPLER_ALTERNATIVE"


def check(status, passed="", failed="", excluded=""):
    return dict(status=status, passed=passed.split(), failed=failed.split(), excluded=excluded.split())


def fixture(problem, proposal, outcome, claim, hard, lines, *, alternative=None, gap=None):
    return dict(problem=problem, proposal=proposal, outcome=outcome, claim=claim,
                hard=hard, lines=lines, alternative=alternative, gap=gap)


LIMIT = "p95 latency < 200 ms"
FRESH = "Staleness <= 0 ms"
STEPS = "Operational steps <= 6"
COST = "Cost <= 10"
SURVIVE = "Restart survival >= 100%"
REDIS = fixture(
    "Search must return immediately current results on catalog V1 at 500 RPS.",
    "Add Redis caching", GAP,
    {LIMIT: check("UNKNOWN", failed="current", excluded="cache")},
    {LIMIT: check("UNKNOWN", failed="current", excluded="cache"),
     FRESH: check("UNKNOWN"), STEPS: check("SATISFIED", "ops")},
    {"current": "Current | p95 latency = 340 ms", "cache": "p95 latency = 90 ms",
     "ops": "Operational steps = 5", "indexOps": "Index only | Operational steps = 2"},
    alternative="Index only", gap="workload")
INDEX = deepcopy(REDIS)
INDEX["lines"].update(index="Index only | p95 latency = 160 ms", fresh="Index only | Staleness = 0 ms")
INDEX["outcome"] = SIMPLE
for group in ("claim", "hard"):
    INDEX[group][LIMIT]["passed"] = ["index"]
INDEX["hard"][FRESH]["passed"] = ["fresh"]
STRICT = deepcopy(INDEX)
STRICT["outcome"] = GAP
STRICT["hard"] = {"p95 latency < 100 ms": check("UNKNOWN", failed="current index", excluded="cache"),
                  FRESH: INDEX["hard"][FRESH], STEPS: INDEX["hard"][STEPS]}

WORKER = fixture(
    "Lost jobs during restart", "Persist tasks in a durable worker", YES,
    {SURVIVE: check("SUPPORTED", "durable", "lost retry")},
    {SURVIVE: check("SATISFIED", "durable", "lost retry"),
     STEPS: check("SATISFIED", "ops retryOps"), COST: check("SATISFIED", "cost retryCost")},
    {"durable": "Restart survival = 100%", "lost": "Current | Restart survival = 0%",
     "retry": "Local retry | Restart survival = 0%", "ops": "Operational steps = 5",
     "retryOps": "Local retry | Operational steps = 2", "cost": "Cost = 8",
     "retryCost": "Local retry | Cost = 3"}, alternative="Local retry")
REMOVED = deepcopy(WORKER)
del REMOVED["lines"]["durable"]
REMOVED.update(outcome=GAP, gap="Measure proposal")
REMOVED["claim"][SURVIVE] = REMOVED["hard"][SURVIVE] = check("UNKNOWN", failed="lost retry")

CASES = {
    "redis": REDIS, "index": INDEX, "strict": STRICT,
    "microservices": fixture(
        "Slow releases", "Split into microservices", GAP,
        {"Throughput scales linearly because services are independent": check("UNKNOWN")},
        {"Throughput >= 600 RPS": check("UNKNOWN")}, {"note": "Throughput not measured"},
        gap="No directly checkable limit"),
    "infrastructure": fixture(
        "Fixed monthly spend", "Add a cluster", NO,
        {"Throughput >= 500 RPS": check("SUPPORTED", "capacity")},
        {"Budget <= $100": check("UNSATISFIED", failed="bill")},
        {"bill": "Spend = $140", "capacity": "Throughput = 700 RPS"}),
    "worker": WORKER, "removed": REMOVED,
    "upgrade": fixture(
        "Slow dependency", "Upgrade dependency", GAP,
        {LIMIT: check("SUPPORTED", "new", "current")}, {COST: check("SATISFIED", "cost")},
        {"current": "Current | p95 latency = 340 ms", "new": "p95 latency = 120 ms", "cost": "Cost = 8"},
        gap="simpler option"),
    "architecture": fixture(
        "Capacity planning", "Partition storage", GAP,
        {"Throughput >= 500 RPS": check("CONTRADICTED", failed="low")},
        {COST: check("SATISFIED", "cost")}, {"low": "Throughput = 250 RPS", "cost": "Cost = 5"}),
    "conflict": fixture(
        "Reconcile invoices", "Switch plan", NO,
        {COST: check("UNKNOWN", "good", "bad")}, {COST: check("UNSATISFIED", "good", "bad")},
        {"good": "Cost = 8", "bad": "Spend = 15", "noise": "Cost review deferred"},
        gap="Conflicting readings"),
    "noise": fixture(
        "Repeated unrelated logs", "Tune runtime", NO,
        {COST: check("CONTRADICTED", failed="bill")}, {COST: check("UNSATISFIED", failed="bill")},
        {**{f"log{i}": f"Cost forecast unavailable {i} " + "x" * 3600 for i in range(20)},
         "bill": "Spend = 25"}),
}
# Both operating procedures are known from the first review.
for spec in (REDIS, INDEX, STRICT):
    spec["hard"][STEPS] = check("SATISFIED", "ops indexOps")
CHANGES = [("redis", "index"), ("index", "strict"), ("worker", "removed")]


def conditions(key, line):
    meta = dict(origin="measurement", observed_at="2026-12-01", environment="lab",
                time_window="30 minutes", workload="50 RPS" if key == "cache" else "500 RPS",
                revision="v1", methodology="Catalog V1 replay, same requests and sample window")
    if "latency" in line:
        meta.update(units="ms", percentile="p95")
    elif "Staleness" in line:
        meta.update(units="ms")
    elif "survival" in line:
        meta.update(units="%")
    elif "Throughput" in line:
        meta.update(units="RPS")
    return meta
