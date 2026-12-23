"""Small, reproducible checks for explicit measurements in the local demonstration."""
from datetime import date, datetime, timezone
from decimal import Decimal
import operator
import re
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.entities import DecisionCase, Evidence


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
METRIC = r"(?P<metric>(?:monthly )?(?:cost|budget|spend)|(?:p\d{2,3} )?latency|staleness|throughput|operational steps|restart survival)"
NUMBER = r"(?P<currency>\$?)\s*(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>ms|s|usd|rps|requests/sec|steps|%)?"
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
    if match["currency"]:
        if unit not in ("", "usd"):
            return None
        unit = "usd"
    if ("latency" in key or key == "staleness") and unit not in ("ms", "s"):
        return None
    if key == "throughput" and unit != "rps":
        return None
    if "cost" in key and unit not in ("", "usd"):
        return None
    if key == "operational steps" and unit not in ("", "steps"):
        return None
    amount = Decimal(match["number"])
    if key == "restart survival" and (unit != "%" or amount > 100):
        return None
    if unit == "s":
        amount *= 1000
        unit = "ms"
    return key, unit, amount


def support_scope(text):
    if re.search(r"\bcost including support\b", text, re.I):
        return "included"
    if re.search(r"\bcost excluding support\b", text, re.I):
        return "excluded"


def normalize_limit(text):
    value = re.sub(r"^quoted (?=(?:monthly )?cost\b)", "", text.strip(), flags=re.I)
    value = re.sub(r"\bcost (including|excluding) support\b", "cost", value, flags=re.I)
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


# Qualifiers must survive selection even when they contain no searchable number.
WARNING = re.compile(
    r"\b(illustrative|hypothetical|example|sample only|estimate[ds]?|targets?(?: only)?|forecast|"
    r"no tests? (?:were |was )?run|not (?:measured|tested)|discard|withdraw(?:n)?|retract\w*|"
    r"invalid(?:ated)?|misconfigured|supersed\w*|correction|corrected|ignore (?:the )?(?:old|previous)|"
    r"including support|excluding support|support (?:is )?(?:required|mandatory|optional)|"
    r"all[- ]in|quoted?|price quote|annual(?:ly)?|per year)\b|^\s*~~~|^\s*\x60{3}", re.I)
COST_UPDATE = re.compile(
    r"(?:correction\b.*?\b(?:actual |corrected )?(?:monthly )?cost (?:was |is |[=:]\s*)|"
    r"(?:monthly )?cost\s*[=:]\s*)(\$?\d+(?:\.\d+)?)(?:\s+including support| and exceeded the cap)?\.?", re.I)


def contextual(line, metric):
    if not metric:
        return False
    if WARNING.search(line):
        if re.search(r"\b(?:estimate|forecast) unavailable\b", line, re.I) and "=" not in line:
            return False
        if re.search(r"\b(cost|budget|invoice|support|price)\b", line, re.I):
            return "cost" in metric
        if re.search(r"\b(latency|p95|rig|throughput)\b", line, re.I):
            return "cost" not in metric
        return True
    # A qualified number is never interchangeable with a bare fact.
    value = line.partition("|")[2] if "|" in line else line
    return bool(re.search(r"\b" + re.escape(metric) + r"\s*[:=]\s*\$?\d", value, re.I)
                and not FACT.fullmatch(value.strip()))


def scope_notes(evidence, metric, options, check):
    notes = []
    for item in evidence:
        for i, raw in enumerate(item.content.splitlines()):
            name, sep, value = raw.partition("|")
            option = options.get(name.strip().casefold()) if sep else None
            if sep and not option:
                continue
            text = (value if sep else name).strip()
            if contextual(text, metric):
                line = (item.metadata.get("line_start") or 1) + i
                check.context.append(dict(evidence_id=item.evidence_id, line=line, quote=raw,
                                          snapshot=item.metadata.get("snapshot"), option=option))
                notes.append((item.metadata.get("source_id"), option, text))
    return notes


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
        check.gaps.append("No directly checkable limit. Specify the metric, comparator and units.")
        return check
    metric, unit, threshold = limit
    op = match["op"].lower()
    op = op if op in OPS else ALIASES.get(op, "<=")
    options = {a.title.casefold(): a.title for a in case.alternatives}
    options.update({"current": "Current", "proposal": "Proposal"})
    notes = scope_notes(evidence, metric, options, check)
    for item in evidence:
        meta = item.metadata
        for offset, quote in enumerate(item.content.splitlines()):
            name, separator, value = quote.partition("|")
            option = options.get(name.strip().casefold()) if separator else "Proposal"
            raw = (value if separator else name).strip()
            fact = FACT.fullmatch(raw)
            related = [note for source, owner, note in notes if owner in (None, option) and
                       (source == meta.get("source_id") or re.search(
                           r"correct|withdraw|supersed|retract|discard|invalidat|support|misconfigured", note, re.I))]
            if "cost" in metric:
                quoted = raw.lower().startswith("quoted ")
                if quoted != wants_quote and (quoted or fact):
                    if quoted and not wants_quote:
                        check.gaps.append("A quoted price does not establish actual spending.")
                    continue
                if quoted:
                    fact = FACT.fullmatch(raw[7:])
                correction = COST_UPDATE.fullmatch(raw)
                if correction and not fact and ("including support" in raw.lower() or
                        raw.lower().startswith("correction") and ("monthly" in raw.lower()) == ("monthly" in metric)):
                    if ("monthly" in raw.lower()) == ("monthly" in metric):
                        fact = FACT.fullmatch(metric + " = " + correction[1])
            if not fact and contextual(raw, metric) and re.search(r"\d", raw) and not (
                    "including support" in raw.lower() or WARNING.search(raw)):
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
            if "cost" in metric and (scope == "included" or re.search(
                    r"including support|support (?:is )?(?:mandatory|required)", combined, re.I)):
                required = scope == "included" or re.search(r"support (?:is )?(?:mandatory|required)", combined, re.I)
                if not required and scope != "excluded":
                    check.gaps.append("Is support mandatory? Confirm whether the cap includes support.")
                    check.rejected_options.append(option)
                    continue
                if scope == "excluded" and required:
                    check.gaps.append("The source requires support. Resolve the conflicting budget scope.")
                    check.rejected_options.append(option)
                    continue
                if bool(required) != ("including support" in raw.lower()):
                    continue
            invalid = [n for n in related if WARNING.search(n) and not (
                (wants_quote and n.lower().startswith("quoted ") and FACT.fullmatch(n[7:])) or
                COST_UPDATE.fullmatch(n) or re.search(r"support (?:is )?(?:mandatory|required|optional)", n, re.I))]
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
            if metric == "restart survival":
                if (meta.get("origin") != "measurement" or meta.get("units") != "%"
                        or not case.workload or not workload or workload.casefold() != case.workload.casefold()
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
            if "latency" in metric or metric in {"throughput", "staleness"}:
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
                percentile = metric.split()[0] if metric.startswith("p") else None
                if (not case.workload or not workload or workload.casefold() != case.workload.casefold()
                        or (meta.get("percentile") or "").lower() != (percentile or "")
                        or (meta.get("units") or "").lower().replace("requests/sec", "rps") != fact["unit"].lower().replace("requests/sec", "rps")):
                    prefix = "" if option == "Proposal" else option + " — "
                    check.rejected_options.append(option)
                    check.gaps.append(
                        f"{prefix}{item.evidence_id} lacks a matching workload, units or percentile. "
                        f"Excluded {metric} reading of {fact['number']} {fact['unit']} at {workload or 'unknown load'}.")
                    continue
            if (not meta.get("source_id") or not meta.get("snapshot") or not meta.get("path")
                    or not meta.get("line_start") or not meta.get("line_end")
                    or meta["line_start"] + offset > meta["line_end"]):
                check.rejected_options.append(option)
                check.gaps.append(f"{item.evidence_id} needs a reviewed source snapshot.")
                continue
            measured = measure[2]
            meets = OPS[op](measured, threshold)
            relation = ("SUPPORTS" if meets else "CONTRADICTS") if claim else (
                "SATISFIES" if meets else "VIOLATES")
            reason = (f"{option} {metric} {measured} {unit} "
                      f"{'meets' if meets else 'fails'} {op} {threshold} {unit}.")
            check.citations.append(Citation(
                evidence_id=item.evidence_id, source_id=meta["source_id"], snapshot=meta["snapshot"],
                revision=meta.get("revision"),
                location={**location(item), "quote_line": meta["line_start"] + offset}, quote=quote,
                relation=relation if option == "Proposal" else "COMPARISON",
                reason=reason, option=option, metric=metric, value=str(measured), meets=meets,
            ))
    if not any(c.option == "Proposal" for c in check.citations):
        check.gaps.append(f"Measure proposal {metric} in {unit or 'the stated units'} against {op} {threshold}.")
    return check
