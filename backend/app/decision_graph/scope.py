"""Local explanations of sampling limits. These lines never satisfy an obligation or metric."""
import re

from app.decision_graph.checks import scope_reference
from app.decision_graph.obligations import eligible, WITHDRAWN


def pair(lines, left, right):
    """Only unambiguous pairs from a single approved excerpt, in either order."""
    def one(pattern):
        hits = [(i, m) for i, line in enumerate(lines) if (m := re.fullmatch(pattern, line.strip(), re.I))]
        return hits[0] if len(hits) == 1 else (None, None)

    i, a = one(left)
    j, b = one(right)
    if a and b and i != j:
        return (i, j), a, b


def sampling_context(case, target, item, metric):
    """Return zero-based offsets and the exact scope qualification for retrieval."""
    meta = item.metadata
    lines = item.content.splitlines()
    start = meta.get("line_start")
    if (not lines or not start or not meta.get("path")
            or not eligible(case, item, start + len(lines) - 1) or WITHDRAWN.search(item.content)):
        return {}
    text = target.statement.casefold()

    def note(offsets, purpose, reason, **extra):
        return {i: scope_reference(item, start + i, lines[i], target.claim_id, purpose, reason, **extra)
                for i in offsets}

    if metric:
        # Bind a coverage caveat only to a linked check or the sole decision claim.
        deps = [a for a in case.assumptions if a.criticality and
                (target.claim_id in a.dependent_claim_ids or
                 (not a.dependent_claim_ids and len(case.claims) == 1)) and
                re.search(r"\b(every|all|each)\b.*\b(deployed|supported|device|model|version)\b",
                          a.statement, re.I)]
        if len(deps) == 1:
            kind = r"((?:model|version|device|client|platform) [\w.-]+?)"
            matched = pair(lines, r"(?:the )?(?:test|rehearsal|trial|pilot) used " + kind + r"\.?",
                           kind + r" (?:remains|is still) (?:in use|deployed)(?: .+)?\.?")
            if matched:
                offsets, a, b = matched
                if a[1].casefold() != b[1].casefold() and a[1].split()[0].lower() == b[1].split()[0].lower():
                    return note(offsets, "cohort",
                                f"The test used {a[1]}. Check coverage of {b[1]} separately.",
                                assumption_id=deps[0].assumption_id)
        if metric.endswith("latency") or metric == "throughput":
            limited = [i for i, line in enumerate(lines) if re.fullmatch(
                r"Only (?:a |the )?(?:rehearsal|pilot|test|reduced) (?:crowd|load|traffic|workload) was sampled\.?",
                line.strip(), re.I)]
            if len(limited) == 1 and len(case.claims) == 1:
                return note(limited, "sample", "The sample covers a limited workload.")
        return {}

    if re.search(r"\b(scal\w*|linear\w*|independen\w*)\b", text):
        matched = pair(lines, r"(?:all )?(\w+) (?:queue behind|share|depend on) (.+?)\.?",
                       r"only (\w+) (\w+) were (?:sampled|tested|measured|benchmarked)\.?")
        if matched:
            offsets, a, b = matched
            group = a[1].casefold()
            if group == b[2].casefold() and group in re.findall(r"\w+", text):
                return note(offsets, "shared",
                            f"Only {b[1]} {group} were sampled. They share {a[2]}, so independence is unverified.")
        matched = pair(lines, r"Only (?:separate|isolated|individual) (\w+) were (?:measured|tested|sampled)\.?",
                       r"Shared (.+?) (?:introduce|create|impose) cross-(\w+) constraints\.?")
        if matched:
            offsets, a, b = matched
            group = a[1].casefold()
            if group in re.findall(r"\w+", text) and group.removesuffix("s") == b[2].casefold():
                return note(offsets, "shared",
                            f"Shared {b[1]} connect the {group}. Isolated results cannot verify independent scaling.")
    if re.search(r"\b(caus\w*|attribut\w*|solely|alone|because)\b", text) and re.search(
            r"\b(improve\w*|increase\w*|decrease\w*|performance|faster|speed\w*|latency|throughput|reduction)\b", text):
        matched = pair(lines, r"(?:the )?(?:baseline|current)(?: run)? used (.+?) (\w+)\.?",
                       r"(?:the )?(?:proposed run|proposal|new run) used (.+?) (\w+)\.?")
        if matched:
            offsets, a, b = matched
            if a[2].casefold() == b[2].casefold() and a[1].casefold() != b[1].casefold():
                return note(offsets, "input mix",
                            f"Inputs changed from {a[1]} to {b[1]} {a[2]}. The comparison cannot isolate the cause.")
    return {}
