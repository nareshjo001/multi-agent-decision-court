"""Small, reproducible checks for explicit measurements in the local demonstration."""
from datetime import date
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


def dated_observation(value):
    try:
        date.fromisoformat(str(value).split("T", 1)[0])
        return True
    except ValueError:
        return False


def structure_only(meta):
    return (meta.get("path") or "").lower().endswith((
            ".ts", ".tsx", ".js", ".jsx", ".py", ".go", ".java", ".sql", ".yaml", ".yml",
            ".properties", ".toml", ".cs", ".rs", ".php", ".rb", ".json", ".tf", ".xml"))


def location(item: Evidence):
    return {key: item.metadata.get(key) for key in
            ("path", "line_start", "line_end", "page", "section", "workload", "environment",
             "time_window", "percentile", "units", "observed_at", "origin", "methodology")}


def assess(case: DecisionCase, run_id: str, target, evidence: list[Evidence]) -> Check:
    claim = hasattr(target, "claim_id")
    text = target.statement if claim else target.description
    check = Check(case_id=case.case_id, version=case.version, run_id=run_id,
                  target_id=target.claim_id if claim else target.req_id)
    match = LIMIT.fullmatch(text.strip())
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
    for item in evidence:
        meta = item.metadata
        for offset, quote in enumerate(item.content.splitlines()):
            name, separator, value = quote.partition("|")
            option = options.get(name.strip().casefold()) if separator else "Proposal"
            fact = FACT.fullmatch((value if separator else name).strip())
            measure = quantity(fact) if fact else None
            if not option or not measure or measure[:2] != (metric, unit):
                continue
            # Track rejected measurements separately from gaps in the proposal.
            if structure_only(meta):
                check.rejected_options.append(option)
                check.gaps.append(f"{item.evidence_id} shows structure only. Supply a measured {metric} result.")
                continue
            workload = meta.get("workload")
            if metric == "restart survival":
                if (meta.get("origin") != "measurement" or meta.get("units") != "%"
                        or not case.workload or not workload or workload.casefold() != case.workload.casefold()
                        or not dated_observation(meta.get("observed_at"))
                        or not all(str(meta.get(k) or "").strip() for k in ("environment", "time_window"))):
                    check.rejected_options.append(option)
                    check.gaps.append(f"{item.evidence_id} needs a dated restart test, matching workload, "
                                      "environment, observation window and % units.")
                    continue
            if metric == "staleness" and (
                    meta.get("origin") != "measurement" or not dated_observation(meta.get("observed_at"))
                    or not all(str(meta.get(k) or "").strip() for k in ("environment", "time_window", "methodology"))):
                check.rejected_options.append(option)
                check.gaps.append(f"{item.evidence_id} needs a dated freshness measurement with environment, "
                                  "test method and observation window.")
                continue
            if "latency" in metric or metric in {"throughput", "staleness"}:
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
