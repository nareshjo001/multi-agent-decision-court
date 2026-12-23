"""One serial Gemini dispatcher per benchmark. Persist quota and completed synthetic answers."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import os
import random
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.services.llm_provider import LLMResponse
from .cases import digest
from .gemini import Retry


class Paused(Exception):
    pass


@contextmanager
def exclusive(path):
    """OS releases this advisory lock on crash as well as normal exit."""
    with path.open("a+b") as f:
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("Another benchmark owns this directory") from None
        yield


def save(path, data):
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf8") as f:
        json.dump(data, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    temp.replace(path)


def next_day(now):
    # Free-tier daily resets at Pacific midnight. Some Windows installations lack tzdata.
    try:
        zone = ZoneInfo("America/Los_Angeles")
    except ZoneInfoNotFoundError:
        # Wait through both possible midnight offsets, even during the DST transition.
        return ((now - 7*3600)//86400 + 1)*86400 + 8*3600
    today = datetime.fromtimestamp(now, zone).date()
    return datetime.fromordinal(today.toordinal()+1).replace(tzinfo=zone).timestamp()


def settings(options):
    values = dict(rpm=options.rpm, tpm=options.tpm, rpd=options.rpd, retries=options.retries,
                  max_wait=options.max_wait)
    for name, maximum in dict(rpm=1000, tpm=10000000, rpd=100000, retries=5, max_wait=3600).items():
        low = 0 if name in ("retries", "max_wait") else 1
        if type(values[name]) is not int or not low <= values[name] <= maximum:
            raise ValueError(f"Check Gemini {name} ({low} to {maximum})")
    return values


class Quota:
    total = 0
    halted = False

    def __init__(self, folder, plan, live, resume=False):
        self.path = folder / "progress.json"
        self.limits = plan["quota"]
        self.live = live
        self.lock = asyncio.Lock()
        self.job = None
        self.wait = None
        self.simulated = 8 * 3600.0
        identity = digest([plan, live])
        if resume:
            self.state = json.loads(self.path.read_text(encoding="utf8"))
            if self.state["identity"] != identity:
                raise ValueError("Resume requires the original mode, plan and code")
            if self.state["inflight"]:
                raise ValueError("Unconfirmed request. Review provider usage before restarting")
            if self.state["fatal"]:
                raise ValueError("Prior fatal provider failure. Inspect progress before restarting")
            # Explicit resume starts a fresh bounded retry cycle. The provider deadline,
            # attempt history and daily reservations survive the restart.
            self.state["failures"] = 0
            self.simulated = self.state["clock"]
        else:
            self.state = dict(identity=identity, attempts=[], results={}, jobs={}, inflight=False,
                              fatal=None, retry_at=0, failures=0, waits=0, waited=0, clock=0, version=None)
            self.persist()

    def now(self):
        return time.time() if self.live else self.simulated

    def persist(self):
        self.state["clock"] = self.simulated
        save(self.path, self.state)

    def reserve(self, amount):
        if self.halted or amount != 0:
            raise ValueError("Only zero-cost requests are allowed")

    def admission(self, size):
        if size > self.limits["tpm"]:
            raise ValueError("Input exceeds configured per-minute quota")
        now = self.now()
        attempts = self.state["attempts"]
        minute = [a for a in attempts if a["time"] + 60.01 > now]
        daily = [a for a in attempts if a["reset"] > now]
        if len(daily) >= self.limits["rpd"]:
            return max(a["reset"] for a in daily)
        if len(minute) >= self.limits["rpm"] or sum(a["size"] for a in minute)+size > self.limits["tpm"]:
            return minute[0]["time"] + 60.01
        return 0

    async def request(self, row, send):
        # Optional roles may arrive concurrently. Recheck after acquiring the shared lock.
        async with self.lock:
            if self.halted or self.wait is not None:
                raise Paused()
            state = self.state
            label = self.job + "/" + row["role"]
            prior = state["results"].get(label)
            if prior:
                if prior["prompt"] != row["prompt_hash"]:
                    self.stop("Prompt changed during replay")
                row["network_ms"] = prior["ms"]
                return LLMResponse.model_validate(prior["reply"])
            try:
                after = max(state["retry_at"], self.admission(row["input_bytes_bound"]))
                now = self.now()
                if after > now:
                    self.wait = after
                    raise Paused()
                attempt = dict(job=label, size=row["input_bytes_bound"], time=now, reset=next_day(now))
                state["attempts"].append(attempt)
                state["inflight"] = True
                self.persist()
                start = time.perf_counter()
                reply = await asyncio.wait_for(send(), 50)
                version = reply.usage.get("version", "fixture")
                if state["version"] not in (None, version):
                    raise ValueError("Gemini model revision changed")
                state["version"] = version
                if self.live and (reply.provider != "gemini" or reply.usage["prompt_tokens"] > attempt["size"]):
                    raise ValueError("Gemini usage exceeded reservation")
                if not self.live and reply.provider != "fixture":
                    raise ValueError("Offline fixture required")
                row["network_ms"] = round((time.perf_counter()-start)*1000, 3)
                state["results"][label] = dict(prompt=row["prompt_hash"], reply=reply.model_dump(),
                                               ms=row["network_ms"])
                attempt["status"] = "ok"
                state.update(inflight=False, failures=0, retry_at=0)
                self.persist()
                return reply
            except Retry as exc:
                attempt["status"] = exc.status
                state["inflight"] = False
                state["failures"] += 1
                delay = max(exc.delay, 2**min(state["failures"], 6) + random.random())
                if exc.daily:
                    delay = max(delay, next_day(self.now()) - self.now())
                state["retry_at"] = self.now() + delay
                self.wait = state["retry_at"]
                self.persist()
                raise Paused() from None
            except Paused:
                raise
            except (Exception, asyncio.CancelledError) as exc:
                reason = str(exc) if type(exc) is ValueError and str(exc).startswith("Gemini HTTP ") else type(exc).__name__
                self.stop(reason)

    def stop(self, reason):
        self.halted = True
        self.state["fatal"] = reason
        self.persist()
        raise Paused(reason)

    async def proceed(self):
        if self.halted:
            raise Paused("Stopped safely. Check progress.json for the failure type.")
        if self.wait is None:
            return False
        delay = max(0, self.wait - self.now())
        exhausted = self.state["failures"] > self.limits["retries"]
        if self.live and (delay > self.limits["max_wait"] or exhausted):
            stamp = datetime.fromtimestamp(self.wait, timezone.utc).isoformat()
            raise Paused(f"Quota pause. Resume no earlier than {stamp} using --resume and the same plan.")
        if exhausted:
            raise Paused("Retry limit reached")
        if self.live:
            print(f"Quota wait {math.ceil(delay)} seconds", flush=True)
            await asyncio.sleep(delay)
        else:
            self.simulated += delay
        self.state["waited"] += delay
        self.state["waits"] += 1
        self.wait = None
        self.persist()
        return True

    def stats(self):
        attempts = self.state["attempts"]
        return dict(attempts=len(attempts), retries=sum(a.get("status") != "ok" for a in attempts),
                    waits=self.state["waits"], wait_seconds=round(self.state["waited"], 2),
                    simulated=not self.live, model_version=self.state["version"])
