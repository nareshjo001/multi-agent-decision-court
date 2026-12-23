"""Scoring only. Freeze this key before exposing a scorer to any output."""
YES, ALT, NO, GAP = "JUSTIFIED", "SIMPLER_ALTERNATIVE", "NOT_JUSTIFIED", "INSUFFICIENT_EVIDENCE"
# Minimal decisive references, in addition to the approved requirements. Each row is one family.
# Changes to this rubric after scoring retire that family to the development set.
RULES = [
    (ALT, YES, "run:2 ops:2 ops:1", "run:2 run:3", "Index needs fewer steps. Retest it below 100 ms."),
    (ALT, YES, "run:2 ops:2 ops:1", "run:2 run:3", "Modular releases suffice until the latency ceiling tightens."),
    (YES, GAP, "run:2 run:3", "run:2", "Outbox loses orders. Repeat Kafka restart before relying on missing data."),
    (YES, GAP, "run:2 run:3", "run:2", "Warm standby loses settlements. Require a measured failover."),
    (YES, NO, "run:2 run:3 bill:1", "bill:2", "Include Kubernetes support when required. Reprice under the cap."),
    (YES, NO, "run:2 run:3 bill:1", "bill:2", "Check the vendor support invoice against the applicable scope."),
    (YES, GAP, "run:2 run:3", "notice:1", "Discard the vector test if withdrawn and rerun it on a calibrated rig."),
    (YES, GAP, "run:2 run:3", "notice:1", "A bad load generator invalidates the capacity claim. Repeat the test."),
    (GAP, YES, "run:3", "audit:1 run:3", "Require a complete balance reconciliation before accepting the cutover."),
    (GAP, YES, "run:3", "audit:1 run:3", "Verify key rotation across the entire client inventory."),
    (GAP, GAP, "run:1", "run:1", "One traffic level cannot show linear scaling. Vary workers and measure contention."),
    (GAP, GAP, "run:1", "run:1", "Latency cannot establish fewer classification errors. Measure labelled errors."),
]


def answer(p):
    i = int(p["id"][1:]) - 1
    row = RULES[i]
    j = p["version"] - 1
    action = row[j]
    return dict(action=action, option="alt" if action == ALT else None,
                decisive=row[2+j].split(), review_note=row[4], group=i//2)
