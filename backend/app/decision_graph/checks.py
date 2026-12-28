"""Small, reproducible checks for explicit measurements in the local demonstration."""
from datetime import date, datetime, timezone
from decimal import Decimal
import operator
import re
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.entities import DecisionCase, Evidence
from app.decision_graph.workload import GOAL, bindings, same_rate


class Citation(BaseModel):
    evidence_id: str
    source_id: str
    snapshot: str
    revision: str | None
    location: dict
    quote: str
    relation: Literal["SUPPORTS", "CONTRADICTS", "SATISFIES", "VIOLATES", "COMPARISON"]
    reason: str = Field(min_length=1)
    option: str
    metric: str
    value: str
    meets: bool


class Check(BaseModel):
    case_id: str
    version: int
    run_id: str
    target_id: str
    citations: list[Citation] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    context: list[dict] = Field(default_factory=list)
    rejected_options: list[str] = Field(default_factory=list)


# Only complete, unit-compatible statements can establish a numeric result.
# Other text remains visible as a gap, never accepted by keyword overlap.
COUNT_METRICS = {"duplicate charges", "prior reader failures"}
TIME_METRICS = {"staleness", "replica lag", "age"}
DURATIONS = {"rollback time", "recovery time", "mean recovery time"}
SECONDS = {"s": 1, "sec": 1, "second": 1, "seconds": 1, "min": 60, "minute": 60,
           "minutes": 60, "h": 3600, "hour": 3600, "hours": 3600}
WEEKLY = "deployments per week"


def scoped_metric(metric):
    return metric in DURATIONS or metric == WEEKLY or metric.endswith(" per release")


METRIC = (r"(?P<metric>(?:monthly )?(?:cost|budget|spend)|(?:p\d{2,3} )?latency|staleness|throughput|operational steps|restart survival|"
          r"duplicate charges|prior reader failures|replica lag|age|rollback (?:duration|time)|(?:mean )?(?:service )?recovery (?:time|duration)|"
          r"deployment frequency|deployments per week|[a-z][a-z -]{1,48} per release)")
NUMBER = r"(?P<currency>\$?)\s*(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>ms|s|usd|rps|requests/sec|steps|%|sec|seconds?|min|minutes?|h|hours?|deployments/week|deployments per week)?"
LIMIT = re.compile(
    r"(?:the )?" + METRIC + r"\s*(?:must be |must stay |is )?"
    r"(?P<op><=|>=|<|>|≤|≥|at most|at least|under|below|above|no more than|cap(?: of)?|limit(?: of)?|maximum)"
    r"\s*[:=]?\s*" + NUMBER + r"\.?", re.I)
FACT = re.compile(r"(?:(?:measured|verified) )?" + METRIC + r"\s*(?:=|:|is |of )\s*" + NUMBER + r"\.?", re.I)
OPS = {"<": operator.lt, ">": operator.gt, "<=": operator.le, ">=": operator.ge}
ALIASES = {"under": "<", "below": "<", "above": ">", "at least": ">=", "≥": ">="}


def quantity(match):
    key = match["metric"].lower().replace("budget", "cost").replace("spend", "cost")
    unit = (match["unit"] or "").lower().replace("requests/sec", "rps")
    if not key.endswith(" per release"):
        key = key.replace("service recovery", "recovery").replace("duration", "time")
    if key in DURATIONS:
        if match["currency"] or unit not in SECONDS:
            return None
        return key, "s", Decimal(match["number"]) * SECONDS[unit]
    if key in (WEEKLY, "deployment frequency") or key.endswith(" per release"):
        if match["currency"] or not match["number"].isdigit():
            return None
        if key == "deployment frequency":
            return (WEEKLY, "deployments/week", Decimal(match["number"])) if unit in (
                "deployments/week", WEEKLY) else None
        if unit or re.search(r"\b(latency|staleness|cost|steps|throughput|age|lag|survival|"
                             r"rollback|recovery|deployments?|charges|failures)\b", key.removesuffix(" per release")) and key != WEEKLY:
            return None
        return key, "deployments/week" if key == WEEKLY else "count/release", Decimal(match["number"])
    if match["currency"]:
        if unit not in ("", "usd"):
            return None
        unit = "usd"
    if ("latency" in key or key in TIME_METRICS) and unit not in ("ms", "s"):
        return None
    if key == "throughput" and unit != "rps":
        return None
    if "cost" in key and unit not in ("", "usd"):
        return None
    if key == "operational steps" and (unit not in ("", "steps") or not match["number"].isdigit()):
        return None
    if key in COUNT_METRICS and (unit or not match["number"].isdigit()):
        return None
    amount = Decimal(match["number"])
    if key == "restart survival" and (unit != "%" or amount > 100):
        return None
    if unit == "s":
        amount *= 1000
        unit = "ms"
    return key, unit, amount


FEE = re.compile(r"\b(including|excluding) (support|transfer(?: fees?)?)\b", re.I)
FEE_FACT = re.compile(r"((?:monthly )?(?:cost|budget|spend)\s*(?:=|:|is |of )\s*"
                      r"\$?\d+(?:\.\d+)?(?:\s+USD)?) (including|excluding) (support|transfer(?: fees?)?)\.?", re.I)


def support_scope(text):
    """Preserve the charge identity in comparisons and What-If target matching."""
    match = re.search(r"\bcost (including|excluding) (support|transfer(?: fees?)?)\b", text, re.I)
    if match:
        return match[2].lower().split()[0], match[1].lower() == "including"


def observation(text):
    # Permit an incident count followed by a factual description, never strip arbitrary qualifiers.
    incident = re.fullmatch(
        r"(Duplicate charges\s*[:=]\s*[1-9]\d*)\.\s+"
        r"(?:(?:restart|retry|payment) )?replay charged (?:invoice|order|transaction) [\w-]+ twice\.?",
        text, re.I)
    return FACT.fullmatch(incident[1] if incident else text)


def normalize_limit(text):
    value = re.sub(r"^quoted (?=(?:monthly )?cost\b)", "", text.strip(), flags=re.I)
    value = re.sub(r"\bcost (including|excluding) (?:support|transfer(?: fees?)?)\b", "cost", value, flags=re.I)
    value = re.sub(r"^(?:keep (?:the )?)?(\d{2})th percentile (?:response time|latency)\b",
                   r"p\1 latency", value, flags=re.I)
    return re.sub(r"\bmilliseconds?\b", "ms", value, flags=re.I)


def dated_observation(value):
    try:
        observed = datetime.fromisoformat(str(value))
        now = datetime.now(observed.tzinfo or timezone.utc)
        return observed.replace(tzinfo=observed.tzinfo or timezone.utc) <= now
    except ValueError:
        return False


def structure_only(meta):
    return (meta.get("path") or "").lower().endswith((
            ".ts", ".tsx", ".js", ".jsx", ".py", ".go", ".java", ".sql", ".yaml", ".yml",
            ".properties", ".toml", ".cs", ".rs", ".php", ".rb", ".json", ".tf", ".xml"))


def location(item: Evidence):
    return {key: item.metadata.get(key) for key in
            ("path", "line_start", "line_end", "page", "section", "workload", "environment",
             "time_window", "percentile", "units", "observed_at", "origin", "methodology", "valid_until")}


class ScopeLine(BaseModel):
    target_id: str
    evidence_id: str
    source_id: str
    snapshot: str
    revision: str | None
    line: int
    quote: str
    option: str | None = None
    assumption_id: str | None = None
    purpose: Literal["cohort", "shared", "input mix", "sample", "excluded", "workload"]
    reason: str
    location: dict


def scope_reference(item, line, quote, target, purpose, reason, **extra):
    meta = item.metadata
    return ScopeLine(target_id=target, evidence_id=item.evidence_id, source_id=meta["source_id"],
                     snapshot=meta["snapshot"], revision=meta.get("revision"), line=line,
                     quote=quote, purpose=purpose, reason=reason, location=location(item),
                     **extra).model_dump(mode="json")


# Qualifiers must survive selection even when they contain no searchable number.
WARNING = re.compile(
    r"\b(illustrative|hypothetical|example|sample only|estimate[ds]?|targets?(?: only)?|forecast|"
    r"no tests? (?:were |was )?run|not (?:measured|tested)|discard|withdraw(?:n)?|retract\w*|"
    r"invalid(?:ated)?|misconfigured|supersed\w*|correction|corrected|ignore (?:the )?(?:old|previous)|"
    r"(?:including|excluding) (?:support|transfer)|(?:support|transfer(?: fees?)?) (?:is |are )?(?:required|mandatory|optional)|"
    r"all[- ]in|quoted?|price quote|annual(?:ly)?|per year)\b|^\s*~~~|^\s*\x60{3}", re.I)
COST_UPDATE = re.compile(
    r"(?:correction\b.*?\b(?:actual |corrected )?(?:monthly )?cost (?:was |is |[=:]\s*)|"
    r"(?:monthly )?cost\s*[=:]\s*)(\$?\d+(?:\.\d+)?)(?:\s+including support| and exceeded the cap)?\.?", re.I)


def contextual(line, metric):
    if not metric:
        return False
    if GOAL.fullmatch(line.strip()):
        return False
    if WARNING.search(line):
        if metric in COUNT_METRICS and metric in line.casefold():
            return True
        if re.search(r"\b(?:estimate|forecast) unavailable\b", line, re.I) and "=" not in line:
            return False
        if re.search(r"\b(cost|budget|invoice|support|transfer|price)\b", line, re.I):
            return "cost" in metric
        if re.search(r"\b(latency|p95|rig|throughput)\b", line, re.I):
            return "cost" not in metric
        return True
    if "cost" in metric and re.search(
            r"\b(?:support|transfer)(?: fees?)? (?:charge )?is (?:in scope|outside .+ budget)\b", line, re.I):
        return True
    if metric in TIME_METRICS and re.search(r"\b" + metric.split()[-1] + r"\b", line, re.I):
        return True
    # A qualified number is never interchangeable with a bare fact.
    value = line.partition("|")[2] if "|" in line else line
    return bool(re.search(r"\b" + re.escape(metric) + r"\s*[:=]\s*\$?\d", value, re.I)
                and not observation(value.strip()))


def valid_source(item, line):
    meta = item.metadata
    return (meta.get("source_id") and meta.get("snapshot") and meta.get("path")
            and meta.get("line_start") and meta["line_start"] <= line <= (meta.get("line_end") or 0))


def scope_notes(evidence, metric, options, check, scoped):
    notes = []
    for item in evidence:
        for i, raw in enumerate(item.content.splitlines()):
            name, sep, value = raw.partition("|")
            option = options.get(name.strip().casefold()) if sep else None
            if sep and not option:
                continue
            text = (value if sep else name).strip()
            if (item.evidence_id, (item.metadata.get("line_start") or 1) + i) in scoped:
                continue
            if contextual(text, metric):
                line = (item.metadata.get("line_start") or 1) + i
                check.context.append(dict(evidence_id=item.evidence_id, line=line, quote=raw,
                                          snapshot=item.metadata.get("snapshot"), option=option))
                notes.append((item.metadata.get("source_id"), option, text))
    return notes


def latency_percentile_source(item):
    """Resolve a mixed report's percentile before retrieval narrows it to one line."""
    p = (item.metadata.get("percentile") or "").lower()
    lines = item.content.splitlines()
    return bool(re.fullmatch(r"p\d{2,3}", p)
                and any(re.search(rf"\b{p}\s+latency\b.*\d+\s*(?:ms|s)\b", line, re.I)
                        and not WARNING.search(line) and "staleness" not in line.lower() for line in lines)
                and not any(re.search(r"\bstaleness\b", line, re.I)
                            and re.search(r"\bp\d+|percentile|average|mean|median", line, re.I)
                            for line in lines))


def mixed_freshness(item, metric, quote):
    return (metric == "staleness" and not re.search(r"\bp\d+|percentile|average|mean|median", quote, re.I)
            and (item.metadata["latency_percentile_only"] if "latency_percentile_only" in item.metadata
                 else latency_percentile_source(item)))


def explicit_line(quote, options, binding):
    if binding:
        return binding.option, binding.reading
    name, separator, value = quote.partition("|")
    if separator:
        return options.get(name.strip().casefold()), value.strip()
    return "Proposal", name.strip()


def measurement_mismatch(item, metric, quote, workload, unit):
    meta = item.metadata
    percentile = metric.split()[0] if metric.startswith("p") else ""
    if not same_rate(meta.get("workload"), workload):
        return f"Measured at {meta.get('workload') or 'unknown load'}, required {workload or 'unknown load'}."
    if ((meta.get("percentile") or "").lower() != percentile and not mixed_freshness(item, metric, quote)):
        return "Percentile does not match the required test."
    if (meta.get("units") or "").lower().replace("requests/sec", "rps") != unit.lower().replace("requests/sec", "rps"):
        return "Units do not match the required test."
    return ""


def reviewed_lines(item, metric):
    meta = item.metadata
    for offset, quote in enumerate(item.content.splitlines()):
        yield offset, quote, None
        for r in meta.get("observations", []):
            if (r["metric"] == metric and r["line"] == meta["line_start"] + offset
                    and r["quote"] == quote and quote[r["start"]:r["end"]] == r["raw"]):
                yield offset, quote, r


def assess(case: DecisionCase, run_id: str, target, evidence: list[Evidence]) -> Check:
    claim = hasattr(target, "claim_id")
    text = target.statement if claim else target.description
    check = Check(case_id=case.case_id, version=case.version, run_id=run_id,
                  target_id=target.claim_id if claim else target.req_id)
    scope = support_scope(text)
    wants_quote = text.strip().lower().startswith("quoted ")
    match = LIMIT.fullmatch(normalize_limit(text))
    limit = quantity(match) if match else None
    if not evidence:
        check.gaps.append("No linked source. Select an excerpt for this check.")
    if not limit:
        if not claim:
            for item in evidence:
                meta = item.metadata
                for note in meta.get("judgments", []):
                    offset = note["line"] - meta["line_start"]
                    lines = item.content.splitlines()
                    if (meta.get("incomplete_scope") or structure_only(meta) or text != note["criterion"] or not 0 <= offset < len(lines)
                            or lines[offset] != note["quote"] or not valid_source(item, note["line"])
                            or (meta.get("valid_until") and str(meta["valid_until"]) < date.today().isoformat())):
                        continue
                    reason = (f"Reviewer {note['reviewer']} · v{note['version']} · {note['option']} "
                              f"{note['stance']} — {note['reason']}")
                    check.context.append(dict(note, reason=reason, purpose="judgment", location=location(item),
                                              snapshot=meta["snapshot"], source_id=meta["source_id"]))
            if any(n["option"] == "Proposal" for n in check.context):
                return check
        check.gaps.append("No directly checkable limit. Specify the metric, comparator and units."
                          if re.search(r"[0-9<>≤≥]", text) else
                          "No directly checkable limit. Needs human judgment. Cite a selected line and explain the effect on each option.")
        return check
    metric, unit, threshold = limit
    op = match["op"].lower()
    op = op if op in OPS else ALIASES.get(op, "<=")
    options = {a.title.casefold(): a.title for a in case.alternatives}
    options.update({"current": "Current", "proposal": "Proposal"})
    scoped = bindings(case, evidence, metric)
    notes = scope_notes(evidence, metric, options, check, scoped)
    for item in evidence:
        meta = item.metadata
        for pending in meta.get("pending_readings", []):
            if pending["metric"] == metric and meta["line_start"] <= pending["line"] <= meta["line_end"]:
                check.rejected_options.extend([pending["option"]] if pending["option"] else options.values())
                check.gaps.append(f"Unconfirmed {metric} on {meta['path']} line {pending['line']}. Review it first.")
        for offset, quote, reading in reviewed_lines(item, metric):
            line = (meta.get("line_start") or 1) + offset
            binding = None if reading else scoped.get((item.evidence_id, line))
            if reading:
                option = reading["option"]
                raw = metric + " = " + reading["amount"]
            else:
                option, raw = explicit_line(quote, options, binding)
            if binding:
                form = meta.get("workload")
                mismatch = binding.conflict(form, case.workload)
                explanation = (f"{option} workload on source line "
                               f"{', '.join(str(h.number) for h in binding.headers) or line} "
                               f"is {' / '.join(binding.rates)}. Form metadata: {form or 'missing'}. "
                               f"Required: {case.workload or 'unknown'}.")
                if mismatch:
                    explanation += f" Exclude line {line} until the workload is resolved."
                    check.gaps.append(explanation)
                    check.rejected_options.append(option)
                for header in binding.headers:
                    if not valid_source(header.item, header.number):
                        check.gaps.append("Workload heading lacks a reviewed source snapshot.")
                        check.rejected_options.append(option)
                        mismatch = True
                        break
                    check.context.append(scope_reference(
                        header.item, header.number, header.text, check.target_id,
                        "excluded" if mismatch else "workload", explanation, option=option))
                if mismatch:
                    if valid_source(item, line):
                        check.context.append(scope_reference(
                            item, line, quote, check.target_id, "excluded", explanation, option=option))
                    continue
            fact = observation(raw)
            related = [note for source, owner, note in notes if owner in (None, option) and
                       (source == meta.get("source_id") or re.search(
                           r"correct|withdraw|supersed|retract|discard|invalidat|misconfigured|"
                           r"(?:including|excluding) (?:support|transfer)|"
                           r"(?:support|transfer)(?: fees?)? (?:is |are )?(?:mandatory|required)", note, re.I))]
            fee_fact = None
            if "cost" in metric:
                quoted = raw.lower().startswith("quoted ")
                price = raw[7:] if quoted else raw
                fee_fact = FEE_FACT.fullmatch(price)
                correction = COST_UPDATE.fullmatch(price)
                if quoted != wants_quote:
                    if quoted and not wants_quote:
                        check.gaps.append("A quoted price does not establish actual spending.")
                    continue
                if fee_fact:
                    fact = FACT.fullmatch(fee_fact[1])
                elif quoted:
                    fact = FACT.fullmatch(price)
                elif correction and raw.lower().startswith("correction") and (
                        ("monthly" in raw.lower()) == ("monthly" in metric)):
                    fact = FACT.fullmatch(metric + " = " + correction[1])
            if (not fact and contextual(raw, metric) and re.search(r"\d", raw)
                    and re.search(r"\b" + re.escape(metric) + r"\s*[:=]", raw, re.I) and not WARNING.search(raw)):
                check.gaps.append(f"{item.evidence_id} has a qualified {metric} reading. Clarify its scope.")
            measure = quantity(fact) if fact else None
            if not option or not measure or measure[:2] != (metric, unit):
                continue
            # Keep the original price or withdrawn result visible alongside its qualifier.
            if related or meta.get("incomplete_scope"):
                line = (meta.get("line_start") or 1) + offset
                if not any(n["evidence_id"] == item.evidence_id and n["line"] == line for n in check.context):
                    check.context.append(dict(evidence_id=item.evidence_id, line=line, quote=quote,
                                              snapshot=meta.get("snapshot"), option=option))
            if meta.get("incomplete_scope"):
                check.rejected_options.append(option)
                check.gaps.append("Part of the selected source could not be reviewed. Supply a complete observation.")
                continue
            # Track rejected measurements separately from gaps in the proposal.
            if structure_only(meta):
                check.rejected_options.append(option)
                check.gaps.append(f"{item.evidence_id} shows structure only. Supply a measured {metric} result.")
                continue
            combined = " ".join(related)
            if "cost" in metric:
                charge = scope[0] if scope else None
                qualifiers = {m[2].lower().split()[0] for m in FEE.finditer(combined)}
                required = {m[1].lower() for m in re.finditer(
                    r"\b(support|transfer)(?: fees?)? (?:is |are )?(?:mandatory|required)\b", combined, re.I)}
                if len(required) > 1 or (scope and required - {charge}):
                    check.rejected_options.append(option)
                    check.gaps.append("Resolve the mandatory fees against the confirmed budget scope.")
                    continue
                if not scope and qualifiers - required:
                    fee = sorted(qualifiers - required)[0]
                    check.gaps.append(f"Is {fee} mandatory? Confirm whether the cap includes {fee}.")
                    check.rejected_options.append(option)
                    continue
                if scope and not scope[1] and charge in required:
                    check.gaps.append(f"The source requires {charge}. Resolve the conflicting budget scope.")
                    check.rejected_options.append(option)
                    continue
                if fee_fact:
                    fee = fee_fact[3].lower().split()[0]
                    if (fee, fee_fact[2].lower() == "including") != (scope or (fee, fee in required)):
                        continue
                elif (scope and scope[1]) or required:
                    continue
            # A separate numeric goal is neither an observation nor a withdrawal of the measured result.
            invalid = [n for n in related if WARNING.search(n) and not (
                (reading and re.fullmatch(r"(?:the )?target(?: for [\w -]{1,80})? (?:was|is) "
                                          r"\d+(?:\.\d+)? (?:duplicate charges?|rps|ms)\.?", n, re.I)) or
                (wants_quote and n.lower().startswith("quoted ") and
                 (FACT.fullmatch(n[7:]) or FEE_FACT.fullmatch(n[7:]))) or
                COST_UPDATE.fullmatch(n) or FEE_FACT.fullmatch(n) or re.fullmatch(
                    r"(?:support|transfer)(?: fees?)? (?:is |are )?(?:mandatory|required|optional)\.?", n, re.I))]
            if invalid:
                check.rejected_options.append(option)
                check.gaps.append(f"{item.evidence_id} cannot establish an observation. Check scope, correction or withdrawal: {invalid[0]}")
                continue
            workload = meta.get("workload")
            until = meta.get("valid_until")
            if until:
                try:
                    if date.fromisoformat(until) < date.today():
                        raise ValueError()
                except ValueError:
                    check.rejected_options.append(option)
                    check.gaps.append(f"{item.evidence_id} needs an unexpired observation.")
                    continue
            if scoped_metric(metric):
                definition = meta.get("definitions", {}).get(metric)
                window = str(meta.get("time_window") or "")
                weekly = metric != WEEKLY or re.fullmatch(
                    r"(?:one |1 |a )?week(?: ending .+)?|(?:7|seven) days|weekly", window, re.I)
                sample_conflict = (metric in DURATIONS and metric != "mean recovery time"
                                   and re.search(r"\b(mean|average|mttr)\b", definition or "", re.I))
                if (sample_conflict or not weekly or not definition or meta.get("origin") != "measurement"
                        or not dated_observation(meta.get("observed_at")) or not meta.get("time_window")
                        or not meta.get("environment") or not meta.get("methodology")
                        or (workload and (not case.workload or not same_rate(workload, case.workload)))):
                    check.rejected_options.append(option)
                    check.gaps.append(f"{option} · {meta.get('path')} line {line} · Confirm matching event, "
                                      "sample or service window and dated test conditions for " + metric + ".")
                    continue
            if metric in COUNT_METRICS and (
                    (workload and (not case.workload or not same_rate(workload, case.workload)))
                    or (not reading and (meta.get("units") or "").lower() not in ("", "count", metric))
                    or (meta.get("observed_at") and not dated_observation(meta["observed_at"]))):
                check.rejected_options.append(option)
                check.gaps.append(f"{item.evidence_id} needs a matching workload and valid event count.")
                continue
            if metric == "restart survival":
                if (meta.get("origin") != "measurement" or meta.get("units") != "%"
                        or not case.workload or not workload or not same_rate(workload, case.workload)
                        or not dated_observation(meta.get("observed_at"))
                        or not all(str(meta.get(k) or "").strip() for k in ("environment", "time_window", "methodology"))):
                    check.rejected_options.append(option)
                    check.gaps.append(f"{item.evidence_id} needs a dated restart test, matching workload, "
                                      "environment, method, observation window and % units.")
                    continue
            if metric == "staleness" and (
                    meta.get("origin") != "measurement" or not dated_observation(meta.get("observed_at"))
                    or not all(str(meta.get(k) or "").strip() for k in ("environment", "time_window", "methodology"))):
                check.rejected_options.append(option)
                check.gaps.append(f"{item.evidence_id} needs a dated freshness measurement with environment, "
                                  "test method and observation window.")
                continue
            if "latency" in metric or metric == "throughput" or metric in TIME_METRICS:
                required = ("environment", "time_window", "methodology", "observed_at")
                missing = [k for k in required if not str(meta.get(k) or "").strip()]
                if meta.get("origin") != "measurement":
                    missing.append("measurement origin")
                if not dated_observation(meta.get("observed_at")):
                    missing.append("valid observation date")
                if missing:
                    check.rejected_options.append(option)
                    check.gaps.append(f"{item.evidence_id} needs " + ", ".join(missing) + ".")
                    continue
                reason = measurement_mismatch(item, metric, quote, case.workload, fact["unit"])
                if reason:
                    if valid_source(item, line):
                        check.context = [n for n in check.context
                                         if (n["evidence_id"], n["line"]) != (item.evidence_id, line)]
                        check.context.append(scope_reference(
                            item, line, quote, check.target_id, "excluded", reason, option=option))
                    prefix = "" if option == "Proposal" else option + " — "
                    check.rejected_options.append(option)
                    check.gaps.append(
                        f"{prefix}{item.evidence_id} lacks a matching workload, units or percentile. "
                        f"Excluded {metric} reading of {fact['number']} {fact['unit']} at {workload or 'unknown load'}.")
                    continue
            if not valid_source(item, line):
                check.rejected_options.append(option)
                check.gaps.append(f"{item.evidence_id} needs a reviewed source snapshot.")
                continue
            measured = measure[2]
            meets = OPS[op](measured, threshold)
            relation = ("SUPPORTS" if meets else "CONTRADICTS") if claim else (
                "SATISFIES" if meets else "VIOLATES")
            display = metric + ((" including " if scope[1] else " excluding ") + scope[0] if scope else "")
            suffix = " " + unit if unit else ""
            if scoped_metric(metric):
                display += " (" + meta["definitions"][metric] + ")"
            reason = (f"{option} {display} {measured}{suffix} "
                      f"{'meets' if meets else 'fails'} {op} {threshold}{suffix}.")
            check.citations.append(Citation(
                evidence_id=item.evidence_id, source_id=meta["source_id"], snapshot=meta["snapshot"],
                revision=meta.get("revision"),
                location={**location(item), "quote_line": meta["line_start"] + offset,
                          **({k: reading[k] for k in ("start", "end", "raw", "reviewer", "version")} if reading else {}),
                          **({"definition": meta["definitions"][metric]} if scoped_metric(metric) else {})}, quote=quote,
                relation=relation if option == "Proposal" else "COMPARISON",
                reason=reason, option=option, metric=metric, value=str(measured), meets=meets,
            ))
    if scoped_metric(metric) and len({c.location.get("definition") for c in check.citations}) > 1:
        check.gaps.append("Incompatible definitions. Confirm the same service, event and sample.")
        check.rejected_options.extend(c.option for c in check.citations)
        check.citations.clear()
    if any("Unconfirmed " in gap for gap in check.gaps):
        check.citations = [c for c in check.citations if c.option not in check.rejected_options or not c.meets]
    if not any(c.option == "Proposal" for c in check.citations):
        check.gaps.append(f"Measure proposal {metric} in {unit or 'the stated units'} against {op} {threshold}.")
    return check
