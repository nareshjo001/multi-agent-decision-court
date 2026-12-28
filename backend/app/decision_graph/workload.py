"""Bind explicit test loads to observations before line selection strips their headings."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
import re

from app.schemas.entities import Evidence


RATE = r"(?P<number>\d+(?:\.\d+)?)\s*(?:rps|requests?\s*(?:per\s+|/\s*)s(?:ec(?:ond)?s?)?)\b"
RATE_RE = re.compile(RATE, re.I)
LOAD = re.compile(r"^(?:measured |test |observed |actual )?(?:workload|load|traffic|request rate)\b"
                  r"\s*(?:[=:]|was\b|is\b|of\b|at\b)?\s*(.+)$", re.I)
GOAL = re.compile(r"(?:required|target|requested) (?:load|workload|traffic)\s*[:=]\s*" + RATE + r"\.?", re.I)
INLINE = re.compile(r"(.+?)\s+(?:at|@)\s+(" + RATE + r")\.?$", re.I)


def same_rate(a, b):
    """Only normalize entire numeric rates. Complex workload labels must still match."""
    left, right = (RATE_RE.fullmatch((value or "").strip()) for value in (a, b))
    if left and right:
        return Decimal(left["number"]) == Decimal(right["number"])
    return bool(a and b and a.strip().casefold() == b.strip().casefold())


@dataclass(frozen=True)
class Line:
    item: Evidence
    number: int
    text: str

    @property
    def key(self):
        return self.item.evidence_id, self.number


@dataclass(frozen=True)
class Binding:
    option: str
    headers: tuple[Line, ...]
    rates: tuple[str, ...]
    reading: str

    def conflict(self, form, target):
        return any(not same_rate(rate, form) or not same_rate(rate, target) for rate in self.rates)


def sections(items):
    """Reassemble only approved lines within a single source, snapshot, page and section."""
    groups = defaultdict(list)
    for item in items:
        meta = item.metadata
        group = (meta.get("source_id") or item.evidence_id, meta.get("snapshot"),
                 meta.get("revision"), meta.get("page"), meta.get("section"))
        start = meta.get("line_start") or 1
        for n, text in enumerate(item.content.splitlines(), start):
            groups[group].append(Line(item, n, text))
    for group in groups.values():
        yield sorted(group, key=lambda line: line.number)


def bindings(case, items, metric):
    """Map a measured line to its applicable load lines, never to a requested goal."""
    if not metric or metric in {"cost", "monthly cost", "operational steps"}:
        return {}
    owners = {a.title.casefold(): a.title for a in case.alternatives}
    owners.update(current="Current", proposal="Proposal")
    return option_bindings(owners, items, metric)


def option_bindings(owners, items, metric):
    if not metric or metric in {"cost", "monthly cost", "operational steps"}:
        return {}
    names = sorted(owners, key=len, reverse=True)
    reading = re.compile(r"^(?:(?:verified|measured) )?" + re.escape(metric) + r"\s*(?:[:=]|is |of )", re.I)
    result = {}
    for group in sections(items):
        owner, headers, rates = None, (), ()
        section = None
        previous_header = False
        for line in group:
            prefix, sep, tail = line.text.partition("|")
            explicit = owners.get(prefix.strip().casefold()) if sep else None
            value = (tail if sep else prefix).strip()
            if sep and not explicit:
                continue
            if reading.match(value):
                previous_header = False
                option = explicit or owner or "Proposal"
                applies = owner in (None, option)
                inline = INLINE.fullmatch(value)
                qualified = (inline[2],) if inline else ()
                if not inline and metric != "throughput" and RATE_RE.search(value):
                    # A non-canonical suffix (including ranges) cannot become a bare fact.
                    qualified = (value,)
                if (headers and applies) or qualified:
                    result[line.key] = Binding(option, headers if applies else (),
                                               (rates if applies else ()) + qualified,
                                               inline[1] if inline else value)
                continue

            # Explicit section names also delimit a prior load. An option prefix on
            # an individual reading does not transfer its workload to another option.
            heading = value.strip("#[]: ").casefold()
            if heading in owners:
                section = line
                owner, headers, rates = owners[heading], (), ()
                previous_header = False
                continue
            name = next((n for n in names if heading.startswith((n + " ", n + ":"))), None)
            body = value.strip("#[] ")
            if name:
                body = body[len(name):].lstrip(" :")
            match = LOAD.fullmatch(body)
            if match:
                rate = match[1].rstrip(". ")
            elif RATE_RE.fullmatch(body.rstrip(". :")):
                rate = body.rstrip(". :")
            else:
                continue
            if not re.search(r"\d", rate):
                continue
            named = explicit or owners.get(name)
            if named:
                section = None
            elif section:
                named = owner
            # A second rate before the same observation is ambiguous, never
            # resolved by simply picking the last (possibly favorable) heading.
            if previous_header and headers and (named == owner or not named or not owner):
                owner = named or owner
                headers, rates = headers + (line,), rates + (rate,)
            else:
                owner, headers, rates = named, ((section, line) if section else (line,)), (rate,)
            previous_header = True
    return result
