"""Frozen synthetic inputs. No answer labels or application records go into the packet."""
import hashlib
import json

# Index, service, proposed change, smaller option, workload, current/proposal/alternative
# measurements, cost and operator steps. Costs are comparable monthly units.
CASES = [
    ("Search API", "Add Redis", "Index", 800, (420, 85, 125), (9, 3), (6, 2)),
    ("Checkout releases", "Split into microservices", "Modular monolith", 130, (280, 94, 118), (11, 6), (7, 3)),
    ("Order replay", "Deploy Kafka", "Outbox", 600, (10, 100, 98), (10, 4), (6, 2)),
    ("Settlement failover", "Add a second region", "Warm standby", 90, (70, 100, 95), (12, 8), (7, 5)),
    ("Image workers", "Migrate to Kubernetes", "Managed containers", 340, (390, 98, 180), (10, 5), (7, 3)),
    ("Address validation", "Adopt vendor API", "Batch lookups", 205, (298, 109, 165), (8, 3), (4, 2)),
    ("Similarity search", "Deploy vector database", "Postgres index", 75, (830, 112, 230), (10, 6), (6, 3)),
    ("Product page", "Upgrade instance size", "Connection pool", 720, (295, 84, 178), (11, 2), (4, 2)),
    ("Ledger migration", "Migrate the ledger", "Partition", 260, (605, 124, 164), (8, 5), (5, 2)),
    ("Login", "Replace authentication service", "Token cache", 480, (420, 77, 196), (9, 4), (6, 3)),
    ("Order notifications", "Move to event delivery", "Polling", 150, (132, 68, 207), (10, 3), (5, 2)),
    ("Support triage", "Add an AI classifier", "Rules", 45, (130, 116, 184), (12, 2), (7, 2)),
]


def packet(i, revised=False, noise=0):
    name, proposal, alt, rate, (base, new, other), costs, steps = CASES[i]
    survival = i in (2, 3)
    metric, units = ("Restart survival", "%") if survival else ("p95 latency", "ms")
    limit = 100 if revised and i < 2 else 150
    target = "Restart survival >= 100%" if survival else f"p95 latency < {limit} ms"
    workload = f"{rate} RPS"
    if revised and i >= 10:
        base = (230, 310)[i - 10]
    lines = [f"Current | {metric} = {base} {units}", f"{alt} | {metric} = {other} {units}"]
    if not (survival and revised):
        lines.append(f"{metric} = {new} {units}")
    budget = "Cost <= 12"
    invoice = [f"Cost = {costs[0]}", f"{alt} | Cost = {costs[1]}"]
    if i in (4, 5):
        fee = "support"
        budget = f"Monthly cost {'including' if revised else 'excluding'} {fee} <= $12"
        invoice = [f"Monthly cost = ${costs[0]}", f"Monthly cost = ${costs[0]+6} including {fee}",
                   f"{alt} | Monthly cost = ${costs[1]}"]
    sources = {
        "run": lines,
        "bill": invoice,
        "ops": [f"Operational steps = {steps[0]}", f"{alt} | Operational steps = {steps[1]}"],
    }
    if revised and i in (6, 7):
        sources["notice"] = ["Discard these results. The test rig was misconfigured."]
    assumptions = []
    if i in (8, 9):
        dependency = ("All ledger balances survive cutover", "Every client supports key rotation")[i-8]
        if revised:
            sources["audit"] = [dependency + ". Verified by a complete inventory and rehearsal."]
        else:
            assumptions.append(dependency)
    claims = [target]
    if i == 10:
        claims.append("Event delivery scales linearly because every worker is independent")
    if i == 11:
        claims.append("The classifier always reduces handling errors")
    for n in range(noise):
        sources[f"notes{n}"] = [f"Team {n} revised the onboarding handbook. " * 4]
    return dict(id=f"S{i+1:02}", version=1+int(revised), problem=name, proposal=proposal,
                alternative=alt, workload=workload, claims=claims, assumptions=assumptions,
                hard=[budget, "Operational steps <= 7"], sources=sources,
                measurement=dict(origin="measurement", units=units, workload=workload,
                                 percentile=None if survival else "p95", methodology="transaction replay",
                                 observed_at="2026-02-03", environment="staging", time_window="30 min"))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def suite():
    return [packet(i, rev) for i in range(len(CASES)) for rev in (False, True)]


def key(p):
    return f"{p['id']}.{p['version']}"


def as_case(p):
    from app.evidence.doc_ingestion import DocumentParser
    from app.schemas.entities import Alternative, Assumption, Claim, DecisionCase, Requirement
    evidence = []
    for name, lines in p["sources"].items():
        item = DocumentParser.parse_file("\n".join(lines).encode(), name + ".txt")[0].to_evidence()
        item.evidence_id = name
        item.metadata.update(source_id="source-" + name)
        if name == "run":
            item.metadata.update(p["measurement"])
        evidence.append(item)
    return DecisionCase(
        case_id=p["id"], version=p["version"], intake_version=2, confirmed=True,
        problem=p["problem"], proposed_decision=p["proposal"], workload=p["workload"],
        current_system="Current", alternatives=[Alternative(alt_id="alt", title=p["alternative"],
                                                           description="Smaller change")],
        assumptions=[Assumption(assumption_id="dep", statement=s, criticality=1) for s in p["assumptions"]],
        claims=[Claim(claim_id=f"C{j}", statement=s, source_evidence_ids=["run"] if not j else [])
                for j, s in enumerate(p["claims"])],
        requirements=[Requirement(req_id=f"R{j}", description=s, is_critical=True)
                      for j, s in enumerate(p["hard"])],
        evidence=evidence, included_evidence_ids=list(p["sources"]))
