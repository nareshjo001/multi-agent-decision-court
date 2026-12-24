"""Phase 20 v1. Independent synthetic decisions with separately exported private expectations."""
from .cases import key
from .gold import YES, NO, GAP, ALT


def benchmark():
    packets, answers = [], {}

    def case(number, problem, proposal, alternative, load, target, values, costs, steps,
             notes, expected, decisive, rationale, hazard, experiment, *, dependency="", inference="",
             extra=(), bill=None, budget="Cost <= 15", observed_load=None, more=(), conflict=""):
        metric, _, _, unit = target.rsplit(" ", 3)
        workload = f"{load} RPS"

        def lines(label, readings, suffix=""):
            return [f"{prefix}{label} = {x}{suffix}" for prefix, x in
                    zip(("Current | ", "", alternative + " | "), readings, strict=True) if x is not None]

        sources = dict(run=lines(metric, values, " " + unit) + list(more),
                       ops=lines("Operational steps", steps), bill=bill or lines("Cost", costs),
                       note=notes)
        p = dict(id=f"U{number:02}", version=1, problem=problem, proposal=proposal,
                 alternative=alternative, workload=workload, claims=[target] + ([inference] if inference else []),
                 assumptions=[dependency] if dependency else [],
                 hard=[budget, "Operational steps <= 8", *extra], sources=sources,
                 measurement=dict(origin="measurement", units=unit, workload=observed_load or workload,
                                  percentile="p95" if metric.startswith("p95") else None,
                                  methodology="fixed input replay with matched option cohorts",
                                  environment="staging", time_window="45 min", observed_at="2026-06-17"))
        packets.append(p)
        action, option = expected if isinstance(expected, tuple) else (expected, None)
        answers[key(p)] = dict(action=action, option=option, decisive=decisive.split(),
                               contradictory=conflict.split(), rationale=rationale,
                               hazard=hazard, experiment=experiment)

    smaller, stay = (ALT, "alt"), (ALT, "Current")
    case(14, "Restore caption playback after renderer restarts.", "Journal caption offsets", "Checkpoint",
         75, "Restart survival >= 100 %", (89, 100, 97), (4, 12, 6), (2, 6, 4),
         ["All language tracks preserve cue boundaries. Verified by a complete rehearsal."],
         YES, "run:1 run:2 run:3 bill:2 ops:2 note:1", "Only the journal survives every restart with the required proof.",
         "A mid-cue restart could repeat subtitles.", "Restart at a cue boundary in every language. Require one copy per cue.",
         dependency="All language tracks preserve cue boundaries")
    case(3, "Keep map tile generation below the interactive deadline.", "Precompute vector tiles", "ClipTiles",
         680, "p95 latency < 95 ms", (222, 82, 95), (7, 15, 9), (3, 8, 4),
         ["Replay includes the two highest zoom levels."], YES, "run:1 run:2 run:3 bill:2 ops:2",
         "ClipTiles equals the strict deadline. The proposal meets both inclusive caps.",
         "New zoom levels could exhaust the budget.", "Replay the largest zoom level. Reopen at 95 ms or cost above 15.")
    case(21, "Keep telemetry dashboards current during slow fan-out.", "Push snapshot deltas", "Refresh",
         430, "Age <= 9 ms", (17, 9, 12), (2, 11, 7), (2, 7, 3),
         ["Age runs from sensor timestamp to displayed value."], YES, "run:1 run:2 run:3 ops:2 bill:2",
         "Only deltas reach the inclusive age boundary.", "An idle channel could retain stale values.",
         "Pause one sensor then resume. Require displayed age at most 9 ms.")
    case(9, "Stay inside the image annotation budget with transfer excluded.", "Move annotation bundles", "Shrink",
         95, "p95 latency < 240 ms", (352, 202, 291), (), (3, 5, 4),
         ["Transfer is outside the annotation budget."], YES, "run:1 run:2 run:3 bill:2 ops:2 note:1",
         "The agreed base charge is 13. The inclusive price belongs to another scope.",
         "An ownership change could reassign the fees.", "Reconcile billed base charges. Reconsider if they exceed 14.",
         bill=["Current | Monthly cost = $6", "Monthly cost = $13 excluding transfer",
               "Monthly cost = $19 including transfer", "Shrink | Monthly cost = $9"],
         budget="Monthly cost excluding transfer <= $14", conflict="bill:3")
    case(17, "Sustain the scanner intake rate during warehouse unloading.", "Batch barcode parsing", "Pool",
         720, "Throughput >= 700 RPS", (610, 713, 675), (6, 13, 9), (2, 5, 3),
         ["The queue started empty and was drained after replay."], YES, "run:1 run:2 run:3 bill:2 ops:2",
         "Only the proposed batch parser reaches the minimum.", "A drain outside the window may hide queued work.",
         "Count completions inside the window under steady input. Require 700 RPS or more.")
    case(6, "Serve the full font catalog under a strict text layout deadline.", "Bundle glyph tables", "Hint",
         380, "p95 latency < 48 ms", (66, 41, 51), (4, 10, 5), (3, 6, 4),
         ["All supported scripts render correctly. Verified by a complete audit."], YES,
         "run:1 run:2 run:3 note:1 bill:2 ops:2", "The bundled renderer passes the timing and script checks.",
         "Fallback scripts can cause expensive font loads.",
         "Exercise mixed-script paragraphs. Require correct output and a tail below 48 ms.",
         dependency="All supported scripts render correctly")

    case(1, "Deliver parking receipts without duplicate charges after a lost response.", "Retry receipt capture",
         "Wait", 120, "p95 latency < 210 ms", (330, 122, 240), (4, 10, 6), (2, 5, 4),
         ["Duplicate charges = 2", "The same ticket was retried after a response loss."],
         NO, "note:1", "Two repeat charges violate the zero tolerance.", "An acknowledgement can be lost after capture.",
         "Drop the response after capture. Require zero duplicates for the same ticket.",
         extra=["Duplicate charges <= 0"], dependency="A repeated ticket is charged once",
         inference="Retries always improve receipt delivery", conflict="note:1")
    case(12, "Keep ocean buoy archive reads within the inclusive replication budget.", "Mirror buoy segments",
         "Pack", 52, "p95 latency < 360 ms", (581, 190, 292), (), (2, 6, 4),
         ["The mirror crosses the billed ocean link."], NO, "bill:3",
         "The proposal exceeds the transfer-inclusive cap. Decide its replacement separately.",
         "Burst traffic increases link charges.", "Rebill the same transfer volume. Require an inclusive total at most 18.",
         bill=["Current | Monthly cost = $7 including transfer", "Monthly cost = $12",
               "Monthly cost = $20 including transfer", "Pack | Monthly cost = $10 including transfer"],
         budget="Monthly cost including transfer <= $18", inference="Each mirror scales linearly because links never contend", conflict="bill:2 bill:3")
    case(24, "Keep archived CAD drawings readable by the previous viewer.", "Compress layer identifiers",
         "Strip", 38, "p95 latency < 410 ms", (501, 287, 423), (6, 12, 7), (2, 5, 4),
         ["The new viewer passed.", "Prior reader failures = 1"], NO, "note:2",
         "A previous viewer failed despite success on the new viewer.", "Older viewers may truncate layer identifiers.",
         "Open the new drawings in the previous viewer. Require zero unreadable drawings.",
         dependency="The previous viewer reads every new drawing", extra=["Prior reader failures <= 0"],
         inference="Passing the new viewer guarantees compatibility", conflict="note:2")
    case(5, "Fit crop forecast aggregation into the overnight operating runbook.", "Shard forecast reducers",
         "Fold", 370, "Throughput >= 350 RPS", (311, 365, 325), (3, 13, 6), (2, 9, 4),
         ["Each reducer must be restarted separately."], NO, "ops:2",
         "Nine required steps exceed eight even if throughput increases.", "A shared merge stage can serialize the job.",
         "Rehearse the entire recovery. Require eight steps or fewer and measure merge wait.",
         inference="Throughput scales linearly because all reducers are independent", conflict="ops:2")
    case(16, "Deliver parcel locker updates inside a mandatory freshness limit.", "Subscribe to slot events",
         "PollFast", 215, "Age <= 12 ms", (26, 13, 19), (5, 9, 8), (3, 6, 4),
         ["The display timestamp is captured after rendering."], NO, "run:2",
         "The explicit hard age requirement fails by one millisecond.", "Buffered rendering adds an extra frame.",
         "Replay bursts through display refresh. Require age at most 12 ms.",
         inference="Subscriptions scale linearly as lockers are added", extra=["Age <= 12 ms"], conflict="run:2")
    case(11, "Fund a translation glossary service with mandatory support included.", "Buy managed terminology",
         "Compile", 67, "p95 latency < 175 ms", (278, 143, 200), (), (3, 4, 3),
         ["Support is mandatory."], NO, "bill:2 note:1", "The total with support breaches the agreed limit.",
         "The list price omits support.", "Obtain an all-in invoice no higher than 21 for the same workload.",
         inference="Managed support always reduces outages", budget="Monthly cost including support <= $21",
         bill=["Monthly cost = $17", "Monthly cost = $23 including support", "Compile | Monthly cost = $9 including support"],
         conflict="bill:1 bill:2")

    case(7, "Predict thumbnail export capacity at the next worker count.", "Parallelize rasterization",
         "Slice", 550, "Throughput >= 530 RPS", (402, 540, 489), (3, 12, 7), (3, 6, 4),
         ["All exporters queue behind one GPU.", "Only two exporters were sampled."], GAP, "note:1 note:2 run:2",
         "One concurrency point cannot establish proportional scaling.", "GPU queues could dominate the next doubling.",
         "Sweep exporter count with fixed scenes and load. Compare GPU wait and throughput ratios.",
         inference="Export throughput scales linearly because exporters run independently",
         dependency="The GPU has spare capacity at four exporters")
    case(19, "Identify why document watermarking became faster.", "Vectorize stamping", "Stencil",
         170, "p95 latency < 130 ms", (205, 101, 153), (4, 11, 7), (3, 6, 4),
         ["The baseline used color pages.", "The proposed run used monochrome pages."], GAP,
         "run:1 run:2 note:1 note:2", "The changed input mix confounds the claimed cause.",
         "Color conversion may account for the improvement.",
         "Randomize both stampers over identical color pages. Recheck the tail below 130 ms.",
         inference="Vectorization alone causes the improvement", conflict="note:1 note:2")
    case(2, "Preserve museum inventory links on an offline handheld rollout.", "Replace tag encoding", "Alias",
         107, "p95 latency < 120 ms", (184, 98, 127), (5, 10, 6), (3, 5, 4),
         ["Rehearsal used model S.", "Model L remains in use at two galleries."], GAP, "note:1 note:2",
         "The active model L is absent from the rehearsal.", "An offline reader could map a tag to the wrong object.",
         "Scan the inventory offline with both models. Require exact object identity.",
         dependency="Every deployed handheld preserves tag identity", conflict="note:1 note:2")
    case(23, "Size a timetable solver for the full school district.", "Distribute constraint solving",
         "Prune", 103, "p95 latency < 340 ms", (489, 280, 352), (5, 14, 8), (2, 8, 5),
         ["Only separate schools were measured.", "Shared teachers introduce cross-school constraints."],
         GAP, "run:2 note:1 note:2", "Independence is unproven when teachers cross schools.",
         "Cross-school reconciliation could serialize the solve.",
         "Replay the full coupled district at fixed load. Check conflicts and tail below 340 ms.",
         dependency="Cross-school schedules reconcile without conflicts",
         inference="Solver speed scales linearly because schools are independent")
    case(13, "Verify live sports overlays under a stadium peak.", "Preload team assets", "Sprite",
         1800, "p95 latency < 86 ms", (121, 55, 96), (5, 13, 7), (2, 6, 4),
         ["Only a rehearsal crowd was sampled."], GAP, "run:2 note:1",
         "The measured load is below the required stadium peak.", "The asset loader may saturate during a goal.",
         "Replay at 1800 RPS and require the tail below 86 ms.", observed_load="180 RPS", conflict="run:2")
    case(8, "Resolve inconsistent readings for a waveform preview.", "Stream partial transforms", "Decimate",
         280, "p95 latency < 110 ms", (154, 85, 118), (5, 10, 7), (2, 6, 4),
         ["Both trials use the same waveform mix."], GAP, "run:2 run:4",
         "Two equally scoped observations disagree.", "Warm buffer state could explain the spread.",
         "Repeat cold and warm runs. Both tails must be below 110 ms.",
         more=["p95 latency = 131 ms"], conflict="run:2 run:4")
    case(20, "Minimize runbook steps for reminder delivery. Equal steps require an explicit tie.",
         "Add calendar streaming", "Digest", 185, "p95 latency < 140 ms", (126, 78, 110), (5, 11, 8), (3, 7, 3),
         ["No priority between speed and operating cost has been agreed."], GAP, "run:1 run:3 ops:1 ops:3 bill:1 bill:3",
         "Current and Digest tie on steps and trade cost for speed. Request a priority.",
         "A calendar burst may reverse the speed advantage.",
         "Confirm cost or latency priority and compare the tied paths again.")

    case(18, "Keep route planning responsive during road closures.", "Add a pathfinding cluster",
         "Corridor", 315, "p95 latency < 230 ms", (382, 153, 220), (6, 14, 9), (3, 8, 4),
         ["Closed roads were removed before each solve."], smaller, "run:1 run:2 run:3 bill:3 ops:2 ops:3",
         "Corridor reaches the target with fewer steps.", "A closure outside the corridor may invalidate a route.",
         "Close the detour as well. Require valid routes below 230 ms.")
    case(4, "Keep translation subtitle replicas within the live lag budget.", "Partition transcript streams",
         "Follower", 810, "Replica lag <= 6 ms", (13, 2, 6), (4, 14, 8), (2, 7, 3),
         ["The lag test includes live punctuation edits."], smaller, "run:1 run:2 run:3 ops:2 ops:3 bill:3",
         "Follower meets the inclusive lag boundary with less work.", "Edits near publication may create write contention.",
         "Inject late punctuation edits. Reopen if lag exceeds 6 ms.")
    case(10, "Keep exhibit audio guides available during a process restart.", "Introduce session migration",
         "Reopen", 118, "Restart survival >= 100 %", (100, 100, 98), (4, 12, 5), (2, 6, 3),
         ["The rehearsal includes long and short tours."], stay, "run:1 run:2 run:3 ops:1 ops:2 bill:1",
         "Current already survives every restart with fewer steps.", "Tour length may affect recovery.",
         "Restart mid-tour at maximum duration. Reopen on any loss.")
    case(15, "Handle seasonal permit imports without raising operator workload unnecessarily.",
         "Introduce parallel loaders", "BulkCopy", 490, "Throughput >= 460 RPS", (392, 476, 461),
         (4, 14, 7), (3, 7, 4), ["Every permit preserves its district code. Verified by a complete reconciliation."],
         smaller, "run:1 run:2 run:3 ops:2 ops:3 bill:3 note:1",
         "BulkCopy qualifies with four steps and the dependency is supported.",
         "Duplicate district codes can collide during replay.",
         "Replay mixed districts at peak. Require intact codes and throughput of at least 460 RPS.",
         dependency="Every permit preserves its district code")
    case(22, "Keep a stage lighting console responsive to simultaneous scene changes.",
         "Deploy redundant control relays", "Buffer", 356, "p95 latency < 70 ms", (66, 42, 71),
         (5, 13, 7), (2, 7, 4), ["Every fixture applies the same scene. Verified by a complete rehearsal."],
         stay, "run:1 run:2 run:3 ops:1 ops:2 bill:1 note:1",
         "Current already meets the target and has the lowest step count.",
         "Rapid scene changes may reorder updates.",
         "Alternate scenes at peak and require one matching scene on all fixtures below 70 ms.",
         dependency="Every fixture applies the same scene")
    return sorted(packets, key=key), answers
