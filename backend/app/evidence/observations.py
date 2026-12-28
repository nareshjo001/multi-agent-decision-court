"""Local candidate extraction. A suggestion cannot by itself satisfy a check."""
from datetime import date
from hashlib import sha256
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.decision_graph.checks import (
    DURATIONS, LIMIT, WARNING, WEEKLY, dated_observation, normalize_limit, observation,
    quantity, scoped_metric, structure_only, valid_source,
    TIME_METRICS, FEE_FACT, COST_UPDATE, explicit_line, mixed_freshness, measurement_mismatch,
)
from app.decision_graph.workload import RATE_RE, INLINE, same_rate, option_bindings
from app.evidence.doc_ingestion import Rejected, check_text


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_max_length=500)
    key: str
    option: str


class Judgment(Selection):
    criterion: str
    stance: Literal["supports", "opposes", "disputed"]
    reason: str = Field(min_length=8)


class Interpretation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    readings: list[Selection] = Field(default_factory=list, max_length=150)
    definitions: dict[str, str] = Field(default_factory=dict, max_length=32)
    judgments: list[Judgment] = Field(default_factory=list, max_length=64)


# Only explicit quantities. Keep the original character boundaries for every match.
TOKEN = re.compile(
    r"(?<![\w.+$/-])(?:\$\d+(?:\.\d+)?(?!\d|[.,]\d)|"
    r"(\d+(?:\.\d+)?)\s*(?:ms|milliseconds?|s|sec|seconds?|min|minutes?|h|hours?|rps|"
    r"(?:manual )?(?:operational )?steps?|duplicate charges?|deployments?(?: per |/)week)\b)", re.I)
UNSAFE = re.compile(
    r"\b(?:no|not|never|didn.t|wasn.t|would|could|should|if|expect\w*|predict\w*|projected|"
    r"target\w*|goal|aim\w*|planned|forecast\w*|budget|limit|maximum|minimum|up to|at least|"
    r"hypothesis|assum\w*|config\w*|benchmark only|desired|intended|promised|scheduled|tolerance|"
    r"less than|more than|improve\w* by|saved|below|above|under|over|about|approx\w*|"
    r"negated|withdraw\w*|void|desired|mock|configuration|timeout|default)\b|[<>≤≥~]|"
    r"\d\s*(?:to|[-–])\s*\d", re.I)


def token_id(*fields):
    return sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


def owner(text, draft):
    names = {**{name: [name] for name in draft.alternatives},
             "Current": ["current", draft.current_system], "Proposal": ["proposal", draft.proposed_decision]}
    # Allow the distinctive final noun of a longer proposed change.
    proposal = (draft.proposed_decision or "").split()
    if proposal and proposal[-1].lower() not in ("service", "build", "system", "monolith", "database"):
        names["Proposal"].append(proposal[-1])
    hits = [name for name, aliases in names.items() if any(
        alias and re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", text, re.I) for alias in aliases)]
    return hits[0] if len(hits) == 1 else ""


def freshness(token, sentence):
    """Only a direct observation. A percentile or a duration nearby is not freshness proof."""
    if re.search(r"\b(?:p\d+|percentile|mean|average|median|timeout|replica lag|latency|"
                 r"estimate\w*|might|may|simulat\w*|potential|possible|unlikely|without)\b", sentence, re.I):
        return
    value = re.escape(token)
    verb = r"\b(?:recorded|showed|observed|measured|reported|logged)\s+"
    if re.search(verb + rf"(?:{value}\s+of staleness|staleness (?:of )?{value})\s*\.?$", sentence, re.I):
        return "staleness", re.sub(r"\bseconds?$", "s", re.sub(r"milliseconds?$", "ms", token, flags=re.I), flags=re.I)


def interpret(token, line, metrics):
    text = token.lower()
    if text.startswith("$"):
        if not re.search(r"\b(monthly|bills?|invoices?)\b", line, re.I):
            return
        return "monthly cost", text
    _, number, units = re.split(r"^(\d+(?:\.\d+)?)\s*", text)
    if "step" in units:
        return "operational steps", number
    if "duplicate charge" in units:
        return "duplicate charges", number
    if "deployment" in units:
        return WEEKLY, number
    if units == "rps":
        if re.search(r"\b(?:throughput|processed|handled|managed|measured|sustained)\b", line, re.I):
            return "throughput", number + " rps"
        return
    if units.startswith("millisecond"):
        units = "ms"
    if units in ("ms", "s") and re.search(r"\b(?:staleness|replica lag|timeout)\b", line, re.I):
        return
    if re.search(r"\b(?:mean recovery|mttr|average recovery)\b", line, re.I):
        metric = "mean recovery time"
    elif re.search(r"\b(?:rollback|roll back|failed release|restore|recover\w*)\b", line, re.I):
        metric = "rollback time" if re.search(r"\b(?:rollback|roll back|failed release)\b", line, re.I) else "recovery time"
    elif units in ("ms", "s"):
        percentiles = set(re.findall(r"\bp\d{2,3}\b", line.lower()))
        if not percentiles and not re.search(r"\b(?:observed|measured|latency|response time|recorded|clocked)\b", line, re.I):
            return
        choices = [m for m in metrics if "latency" in m and (
            not percentiles or m.split()[0] in percentiles)]
        if len(choices) != 1 or len(percentiles) > 1 or re.search(r"\b(mean|average|median)\b", line, re.I):
            return
        metric = choices[0]
    else:
        return
    return metric, number + " " + units


def exposure(item, metric, quote, unit, draft):
    meta = item.metadata
    if meta.get("valid_until") and str(meta["valid_until"]) < date.today().isoformat():
        return "Observation expired."
    if "latency" in metric or metric == "throughput" or metric in TIME_METRICS:
        if (meta.get("origin") != "measurement" or not dated_observation(meta.get("observed_at"))
                or not all(meta.get(k) for k in ("environment", "time_window", "methodology"))):
            return "Needs a dated measurement and test conditions."
        return measurement_mismatch(item, metric, quote, draft.workload, unit)
    return ""


def preview_rows(draft, evidence, preview):
    """Describe explicit input separately. Only assess() decides whether it proves a target."""
    owners = {name.casefold(): name for name in preview["options"]}
    metrics = set()
    for label in preview["checks"]:
        match = LIMIT.fullmatch(normalize_limit(label))
        spec = quantity(match) if match else None
        if spec:
            metrics.add(spec[0])
    bindings = {}
    for metric in metrics:
        bindings.update(option_bindings(owners, evidence, metric))
    explicit, seen = [], {}
    by_id = {e.evidence_id: e for e in evidence}
    for item in evidence:
        meta = item.metadata
        if structure_only(meta) or meta.get("incomplete_scope"):
            preview["skipped"].append(f"{meta.get('path')} · context only · incomplete or structural source")
            continue
        for n, quote in enumerate(item.content.splitlines(), meta.get("line_start") or 1):
            binding = bindings.get((item.evidence_id, n))
            option, raw = explicit_line(quote, owners, binding)
            price = raw[7:] if raw.lower().startswith("quoted ") else raw
            fee = FEE_FACT.fullmatch(price)
            fact = observation(fee[1] if fee else price)
            value = quantity(fact) if fact else None
            if not value and COST_UPDATE.fullmatch(price):
                metric = "monthly cost" if "monthly" in price.lower() else "cost"
                fact = observation(metric + " = " + COST_UPDATE.fullmatch(price)[1])
                value = quantity(fact) if fact else None
            if not value or value[0] not in metrics or not valid_source(item, n):
                continue
            metric, unit, number = value
            issue = exposure(item, metric, quote, fact["unit"], draft)
            if not option:
                issue = "Unknown option prefix."
            if binding and binding.conflict(meta.get("workload"), draft.workload):
                issue = "Workload heading or inline load conflicts with this test."
            explicit.append(dict(source=source_name(meta), line=n, quote=quote, evidence_id=item.evidence_id,
                                 option=option or "", metric=metric, normalized=f"{number:f} {unit}".strip(),
                                 issue=issue, key=token_id(item.evidence_id, n)))
    for row in [*preview["readings"], *explicit]:
        item = by_id[row["evidence_id"]]
        meta = item.metadata
        if "issue" not in row:
            fact = observation(row["metric"] + " = " + row["amount"])
            row["issue"] = exposure(item, row["metric"], row["quote"], fact["unit"], draft)
        if mixed_freshness(item, row["metric"], row["quote"]):
            row["scope"] = "Percentile applies to latency only. Check plain staleness separately."
        if not row["option"] or row["issue"]:
            continue
        identity = (row["option"], row["metric"], row["normalized"],
                    *(meta.get(k) for k in ("workload", "environment", "methodology", "time_window", "observed_at")))
        if identity in seen:
            row["repeat"] = seen[identity]["repeat"] = True
        seen[identity] = row
    return dict(**preview, explicit=explicit)


def source_name(meta):
    return f"{meta.get('path')} · {meta.get('revision') or ''} {str(meta.get('source_id'))[-8:]}"


def candidates(draft, evidence, version):
    """Recomputed from owner-visible selected snapshots on preview AND confirmation."""
    options = ["Current", "Proposal", *draft.alternatives]
    checks, metrics, manual = {}, set(), []
    for label in draft.hard_requirements + draft.constraints + draft.claims + draft.requirements:
        match = LIMIT.fullmatch(normalize_limit(label))
        spec = quantity(match) if match else None
        if spec:
            metrics.add(spec[0])
            checks[label] = "Confirm matching scope" if scoped_metric(spec[0]) else "Supported measurement"
        elif re.search(r"[0-9<>≤≥=]", label):
            checks[label] = "Clarify the metric, comparator and unit"
        else:
            checks[label] = "Needs reviewer judgment"
            if label not in draft.claims:
                manual.append(label)
    readings, lines, skipped, unresolved = [], [], [], []
    for item in evidence:
        meta = item.metadata
        if structure_only(meta) or meta.get("incomplete_scope"):
            continue
        source = source_name(meta)
        base = token_id(version, item.evidence_id, meta.get("snapshot"), item.content, draft.problem,
                        draft.hard_requirements, draft.constraints, draft.claims, draft.requirements,
                        draft.current_system, draft.proposed_decision, draft.alternatives, draft.workload)
        # Workload headings must not be lost when a sentence is selected in isolation.
        mismatched_load = any(not same_rate(r[0], meta.get("workload")) for r in RATE_RE.finditer(item.content))
        for line, quote in enumerate(item.content.splitlines(), meta.get("line_start") or 1):
            if not quote.strip() or not valid_source(item, line) or len(quote) > 2000:
                continue
            key = token_id(base, line)
            common = dict(evidence_id=item.evidence_id, line=line, quote=quote, source=source)
            if manual and len(lines) < 300:
                lines.append(dict(key=key, **common))
            inline = INLINE.fullmatch(quote.strip())
            if ("|" in quote or observation(quote.strip()) or (inline and observation(inline[1]))
                    or not re.search(r"\d", quote)):
                continue
            if WARNING.search(quote) or UNSAFE.search(quote):
                # A qualified measurement can contradict another line even if its range has no single token.
                if ("staleness" in metrics and re.search(r"\bstaleness\b", quote, re.I)
                        and re.search(r"\b(?:recorded|showed|observed|measured|reported|logged)\b", quote, re.I)):
                    skipped.append(f"{source} · line {line} · clarify the qualified staleness reading")
                    unresolved.append(dict(**common, metric="staleness", option=owner(quote, draft)))
                elif TOKEN.search(quote):
                    skipped.append(f"{source} · line {line} · qualified or unverified wording")
                continue
            tokens = list(TOKEN.finditer(quote))
            for metric in metrics:
                if metric.endswith(" per release"):
                    tokens.extend(re.finditer(r"(?<![\w.-])\d+\s+" + re.escape(metric) + r"\b", quote, re.I))
            for token in sorted(tokens, key=lambda t: t.start()):
                raw = token[0]
                custom = next((m for m in metrics if m.endswith(" per release") and raw.lower().endswith(m)), None)
                sentence = re.split(r"(?<!\d)\.\s+|(?<=\D)[;]\s+", quote[:token.start()])[-1] + re.split(
                    r"(?<!\d)\.\s+|(?<=\D)[;]\s+", quote[token.start():])[0]
                context = quote if re.search(r"\b(?:steps?|deployments?|bills?|throughput|p\d{2,3})\b", quote, re.I) else sentence
                result = (custom, raw.split()[0]) if custom else interpret(raw, context, metrics)
                if ("staleness" in metrics and re.search(r"\bstaleness\b", sentence, re.I)
                        and re.fullmatch(r"\d+(?:\.\d+)?\s*(?:ms|milliseconds?|s|seconds?)", raw, re.I)):
                    result = freshness(raw, sentence)
                    if not result or mismatched_load:
                        skipped.append(f"{source} · line {line} · clarify staleness, unit and workload")
                        unresolved.append(dict(**common, metric="staleness", option=owner(sentence, draft)))
                        continue
                # Unlabelled drill results can be linked manually only to a single compatible
                # event type, never to an average or to the replay's observation window.
                manual_span = False
                drills = metrics & {"rollback time", "recovery time"}
                if (not result and len(drills) == 1 and
                        re.search(r"\b(drill|reverted|restoration|resumed)\b", sentence, re.I) and
                        not re.search(r"\b(mean|average|mttr|window|per build|warm-up)\b", sentence, re.I)
                        and re.fullmatch(r"\d+(?:\.\d+)?\s*(?:minutes?|min|s|seconds?|h|hours?)", raw, re.I)):
                    result = next(iter(drills)), raw
                    manual_span = True
                if not result or result[0] not in metrics:
                    continue
                metric, amount = result
                fact = observation(metric + " = " + amount)
                value = quantity(fact) if fact else None
                if not value or value[0] != metric:
                    continue
                if "latency" in metric and mismatched_load:
                    skipped.append(f"{source} · line {line} · check the test load")
                    continue
                start, end = token.span()
                before, after = quote[:start], quote[end:]
                # Split only at sentence or list boundaries. A step count and duration can share a subject.
                left = re.split(r"(?<!\d)\.\s+|[,;]|\band\s+", before)[-1]
                right = re.split(r"[.;,]|\band\b", after)[0]
                name = owner(left + " " + right, draft)
                if not name and metric in DURATIONS and re.search(r"steps? and\s*$", before, re.I):
                    name = owner(re.split(r"[.;,]", before)[-1], draft)
                if manual_span:
                    name = ""
                normalized = f"{value[2]:f} {value[1]}".strip()
                readings.append(dict(**common, key=token_id(key, start, end, metric), start=start, end=end,
                                     raw=raw, normalized=normalized, option=name, metric=metric, amount=amount))
                if len(readings) > 150:
                    raise Rejected("Choose fewer excerpts to review up to 150 readings at once.")
    return dict(unresolved=unresolved, options=options, checks=checks, manual=list(dict.fromkeys(manual)), lines=lines,
                definitions=sorted(m for m in metrics if scoped_metric(m)), readings=readings,
                skipped=list(dict.fromkeys(skipped))[:20])


def record(case, draft, edits, reviewer):
    selected = {e.evidence_id: e for e in case.evidence if e.evidence_id in case.included_evidence_ids}
    for e in case.evidence:
        for field in ("definitions", "observations", "judgments", "pending_readings"):
            e.metadata.pop(field, None)
    if not any(item.metadata.get("origin") == "measurement" for item in selected.values()) and not (
            edits.definitions or edits.readings or edits.judgments):
        return
    preview = candidates(draft, selected.values(), case.version)
    if (edits.readings or edits.judgments) and len(set(n.casefold() for n in preview["options"])) != len(preview["options"]):
        raise Rejected("Use distinct option names. Current and Proposal are reserved.")
    for metric, scope in edits.definitions.items():
        check_text(scope)
        if metric not in preview["definitions"] or not 8 <= len(scope.strip()) <= 240:
            raise Rejected("Define the shared event, sample or service window before confirming.")
        for item in selected.values():
            item.metadata.setdefault("definitions", {})[metric] = scope.strip()
    available = {r["key"]: r for r in preview["readings"]}
    for edit in edits.readings:
        reading = available.pop(edit.key, None)
        if not reading or edit.option not in preview["options"]:
            raise Rejected("Reading changed or was excluded. Review the selected lines again.")
        if reading["option"] and reading["option"] != edit.option:
            raise Rejected("A named observation cannot be assigned to a different option.")
        meta = selected[reading["evidence_id"]].metadata
        if (meta.get("origin") != "measurement" or not dated_observation(meta.get("observed_at"))
                or not all(meta.get(k) for k in ("environment", "methodology", "time_window"))):
            raise Rejected("Use a dated measurement with test environment, method and time window.")
        if scoped_metric(reading["metric"]) and reading["metric"] not in edits.definitions:
            raise Rejected("Confirm scope for " + reading["metric"] + " first.")
        meta.setdefault("observations", []).append(dict(
            reading, option=edit.option, reviewer=reviewer, version=case.version + 1))
    for reading in [*available.values(), *preview["unresolved"]]:
        meta = selected[reading["evidence_id"]].metadata
        if meta.get("origin") == "measurement":
            meta.setdefault("pending_readings", []).append(reading)
    by_id = {line["key"]: line for line in preview["lines"]}
    seen = set()
    for judgment in edits.judgments:
        check_text(judgment.reason)
        row = by_id.get(judgment.key)
        pair = judgment.option, judgment.criterion
        if (not row or judgment.criterion not in preview["manual"] or pair in seen
                or judgment.option not in preview["options"]):
            raise Rejected("Review the option, qualitative condition and selected source line again.")
        seen.add(pair)
        item = selected[row["evidence_id"]]
        if WARNING.search(row["quote"]) or (item.metadata.get("valid_until") and
                                           str(item.metadata["valid_until"]) < date.today().isoformat()):
            raise Rejected("Use an applicable, unqualified source for this judgment.")
        item.metadata.setdefault("judgments", []).append(dict(
            **row, **judgment.model_dump(exclude={"key"}), reviewer=reviewer, version=case.version + 1))
