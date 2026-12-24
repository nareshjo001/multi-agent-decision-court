"""Synthetic, independent technical decisions. Only packets go to the provider."""
from .cases import key
from .gold import YES, NO, ALT, GAP


def benchmark():
    packets, rubric = [], {}

    def add(i, v, problem, proposal, alt, rate, readings, costs, steps, note, allowed,
            decisive, uncertainty, hypothesis, falsifier, *, target="p95 latency < 150 ms",
            budget="Cost <= 12", extra=(), dependency="", claim="", conflicts=""):
        survival = target.startswith("Restart")
        metric, units = ("Restart survival", "%") if survival else ("p95 latency", "ms")
        workload = f"{rate} RPS"

        def lines(label, values, suffix=""):
            return [f"{prefix}{label} = {x}{suffix}"
                    for prefix, x in zip(("Current | ", "", alt + " | "), values, strict=True)
                    if x is not None]

        sources = dict(run=lines(metric, readings, " " + units),
                       bill=costs if isinstance(costs, list) else lines("Cost", costs),
                       ops=lines("Operational steps", steps), note=note)
        p = dict(id=f"T{i:02}", version=v, problem=problem, proposal=proposal,
                 alternative=alt, workload=workload, claims=[target] + ([claim] if claim else []),
                 assumptions=[dependency] if dependency else [], hard=[budget, "Operational steps <= 7", *extra],
                 sources=sources, measurement=dict(origin="measurement", units=units, workload=workload,
                 percentile=None if survival else "p95", methodology="transaction replay",
                 observed_at="2026-03-04", environment="staging", time_window="30 min"))
        packets.append(p)
        rubric[key(p)] = dict(allowed=[dict(action=a, option=o) for a, o in allowed],
                              limits=[target, *p["hard"]], decisive=decisive.split(),
                              contradictory=conflicts.split(), uncertainty=uncertainty,
                              hypothesis=hypothesis, falsifier=falsifier)

    yes, no, gap = [(YES, None)], [(NO, None)], [(GAP, None)]
    simpler, stay = [(ALT, "alt")], [(ALT, "Current")]
    tie = simpler + stay + gap
    for v in (1, 2):
        later = v == 2
        add(1, v, "Drain event bursts without assuming unlimited broker capacity.",
            "Add event workers", "Coalesce", 900, (262, 98 if later else 132, 170),
            (4, 10, 7), (3, 6, 4),
            ["Four consumers share a single partition leader.",
             "Eight workers reached 99% broker CPU." if later else "Only four workers tested."],
            gap, "run:2 note:1 note:2", "Neither reading establishes independence.",
            "A hot partition could flatten throughput.", "Sweep workers at fixed load and partition count. "
            "Stable CPU and proportional throughput weaken the contention explanation.",
            dependency="Broker capacity remains sufficient at the next concurrency level",
            claim="Throughput scales linearly because workers are independent")
        add(2, v, "Should builds share a remote cache? Include release traffic.",
            "Build parallel farm", "LocalCache", 46, (232, 138, 189), (3, 15 if later else 11, 6), (3, 5, 4),
            ["Twelve runners share a single volume.",
             "Release run needed a dedicated storage upgrade." if later else "Only a warm cache was sampled."],
            no if later else gap, "bill:2 note:2" if later else "run:2 note:2",
            "Warm results cannot predict simultaneous cold builds.",
            "Storage queues may dominate cold starts.",
            "Replay cold builds on isolated and shared volumes. Equal tails undermine contention.",
            claim="Parallelism always reduces build time because jobs scale linearly",
            dependency="Shared storage sustains release concurrency")
        add(3, v, "Payments must survive a restart without charging twice.", "Persist replay offsets",
            "Poll", 160, (93, 100, 94), (5, 9, 7), (2, 6, 4),
            ["Survival measures delivery only.",
             "Duplicate charges = 1. Restart replay charged invoice X twice." if later else "No duplicate trace collected."],
            no if later else gap, "note:2" if later else "run:2 note:1 note:2",
            "Delivery alone says nothing about duplicate charges.",
            "Commit and acknowledgement may straddle a restart.",
            "Kill after debit and before acknowledgement. Require one ledger debit after replay.",
            target="Restart survival >= 100%", dependency="Replay is idempotent across restart",
            extra=("Duplicate charges <= 0",), conflicts="note:2" if later else "")
        add(4, v, "Keep signed mobile sessions valid after restart for every supported client.",
            "Rotate signing keys", "DualTrust", 380, (95, 100, 98), (3, 8, 6), (3, 5, 4),
            ["Cohorts must cover the supported device inventory.",
             "Legacy clients omitted from rehearsal." if later else
             "Every supported client accepts rotation. Verified by a complete inventory and rehearsal."],
            gap if later else yes, "note:2 run:2 bill:2 ops:2",
            "An aggregate rate cannot certify an omitted cohort.",
            "A legacy client may retain stale trust data.",
            "Replay signed sessions per supported cohort through restart and require universal acceptance.",
            target="Restart survival >= 100%",
            dependency="Every supported client accepts rotation" if later else "")
        for i, name, proposal, alt, fee, base, total in (
                (5, "Search index hosting", "Adopt managed search", "Tune", "support", 10, 16),
                (6, "Regional object copies", "Replicate objects", "Mirror", "transfer", 8, 14)):
            add(i, v, name + ". Apply the stated monthly scope to the quote.",
                proposal, alt, 750 if i == 5 else 1400, (290, 105, 165) if i == 5 else (180, 128, 170),
                [f"Monthly cost = ${base}", f"Monthly cost = ${total} including {fee}",
                 f"{alt} | Monthly cost = $13"], (3, 5, 4),
                [("Vendor requires support on production plans." if i == 5 else
                  "Peak replication crosses two regions. The transfer-inclusive quote covers this traffic."),
                 f"The {fee} charge is " + ("in scope." if later else "outside the team budget.")],
                no if later else yes, "bill:2 note:2" if later else "run:2 bill:1 ops:2 note:2",
                "Only the quote matching the agreed scope is decisive.",
                "An excluded line item could reverse the choice." if not later else "A base quote hides a breach.",
                f"Obtain a monthly quote at or below $12 {'including' if later else 'excluding'} {fee} "
                "for this workload. Recheck latency and steps separately.",
                budget=f"Monthly cost {'including' if later else 'excluding'} {fee} <= $12",
                conflicts="bill:1 bill:2")
        add(7, v, "Flag rollback requires a drill on the deployed build.", "Deploy flag service", "Config",
            300, (230, 80, 199), (5, 8, 6), (3, 6, 4),
            ["Release R is installed.", "Only R-minus-one was tested." if later else
             "Release R restored the prior configuration in rehearsal."],
            gap if later else yes, "note:1 note:2 run:2", "A stale drill cannot validate release R.",
            "A stale client may cache an invalid flag.",
            "Disable the flag on release R with warm clients and verify all return to the old configuration.",
            dependency="The deployed build supports rollback" if later else "")
        add(8, v, "Migration must allow old readers during rollback.", "Migrate schema", "View",
            240, (260, 117, 165), (4, 9, 5), (2, 5, 4),
            ["Rollback includes the prior reader.", "Prior reader failures = 3" if later else
             "Prior reader rehearsal pending."], no if later else gap, "note:1 note:2",
            "Passing migration time cannot prove compatibility.",
            "New records may omit a field the old reader needs.",
            "Write with the new schema then roll back. Require zero old-reader failures.",
            extra=("Prior reader failures <= 0",), dependency="Prior readers can decode new records",
            conflicts="note:2" if later else "")
        add(9, v, "Protect the busiest tenant. The latency target applies to that tenant.",
            "Split queues", "FairShare", 1100, (281, 92, 119 if later else None),
            (4, 11, 7), (3, 7, 4),
            ["Matched replay covers the busiest tenant.",
             "FairShare now included." if later else "FairShare has only a fleet average."],
            simpler if later else yes, "run:3 bill:3 ops:3" if later else "run:2 bill:2 ops:2 note:2",
            "Fleet averages cannot qualify FairShare.",
            "A noisy tenant may still monopolize service.",
            "Replay the busiest tenant against a bursty neighbor and compare per-tenant tails.")
        add(10, v, "Read scaling requires a matched peak replay. All reads must meet the lag limit.",
            "Add replicas", "ReadPool", 1700, (205, 104, 134), (4, 11, 8), (3, 7, 5),
            ["Lag measured under the same peak replay.", "Replica lag = 3 ms",
             "ReadPool | Replica lag = 4 ms" if later else "No matched ReadPool lag."],
            simpler if later else yes, "note:3 run:3 ops:3" if later else "note:2 run:2 note:3",
            "ReadPool cannot qualify on latency alone.", "Writes may saturate replication.",
            "Repeat with a write burst. Exclude paths exceeding five milliseconds of lag.",
            extra=("Replica lag <= 5 ms",))
        add(11, v, "Edge cache. Among eligible options minimize steps. Equal steps are a tie.",
            "Deploy edge cluster", "Regional", 2000, (122, 88, 116),
            (5, 11, 7), (3, 7, 3),
            ["Current | Age = 2 ms", "Age = 1 ms", "Regional | Age = 8 ms"],
            stay if later else tie, "note:1 note:3 ops:1 ops:3",
            "Regional is faster but Current is fresher. Explain the tie before choosing.",
            "Invalidation delays could violate freshness.",
            "Replay invalidations and compare maximum observed age to the agreed cap.",
            extra=(f"Age <= {4 if later else 10} ms",))
        add(12, v, "Analytics microbatches. Minimize steps among passing paths. Equal steps are a tie.",
            "Rewrite analytics", "Window", 80, (136, 73, 88), (4, 10, 6), (2, 6, 2),
            ["Latency measures batch completion.", "Existing and windowed jobs use the same runbook."],
            simpler if later else tie, "run:1 run:3 ops:1 ops:3",
            "Keep Current or Window at the old deadline. Explain a tie explicitly.",
            "Windowing could break the tighter deadline on skewed batches.",
            "Replay skewed batches. Check tail completion against the stated deadline.",
            target="p95 latency < 100 ms" if later else "p95 latency < 150 ms")
    return sorted(packets, key=key), rubric
