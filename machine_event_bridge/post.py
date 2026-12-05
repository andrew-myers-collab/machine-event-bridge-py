"""Send events to the HTTP intake with retry and a dead-letter file."""
import http.client
import json
import os
import random
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .gofmt import dumps, duration_str, json_str

REASON_NOT_RETRYABLE = "not_retryable"
REASON_MAX_ATTEMPTS = "max_attempts"
REASON_QUEUE_FULL = "queue_full"
REASON_SHUTDOWN = "shutdown"

DELIVERED, RETRY, PERMANENT = 0, 1, 2


@dataclass
class Event:
    """The JSON body sent to the intake."""
    event_id: str
    event_type: str
    device: str
    ts: str
    seq: int
    point: str = ""
    old: object = None  # float, or None for none, NaN or Inf
    new: object = None
    raw: list = None

    def to_json(self):
        """Compact JSON. point, old, new and raw are left out when empty."""
        d = {"event_id": self.event_id, "event_type": self.event_type, "device": self.device}
        if self.point:
            d["point"] = self.point
        if self.old is not None:
            d["old"] = self.old
        if self.new is not None:
            d["new"] = self.new
        if self.raw:
            d["raw"] = list(self.raw)
        d["ts"] = self.ts
        d["seq"] = self.seq
        return dumps(d)


@dataclass
class Outcome:
    """One delivery attempt, or the end of an event."""
    event: Event
    attempt: int = 0
    status: int = 0  # HTTP status, 0 if no answer
    err: object = None  # network error, or dead-letter write error
    retry_in: int = 0  # ns
    delivered: bool = False
    dead: str = ""  # dead-letter reason, "" if not dead
    last_error: str = ""

    def __str__(self):
        eid = self.event.event_id
        if self.delivered:
            return "delivered %s HTTP %d attempt %d" % (eid, self.status, self.attempt)
        if self.dead:
            s = "DEAD %s reason %s attempts %d last_error %s" % (eid, self.dead, self.attempt,
                                                                json_str(self.last_error))
            if self.err is not None:
                s += " DEAD-LETTER WRITE FAILED: %s" % self.err
            return s
        return "retry %s attempt %d failed (%s), retry in %s" % (
            eid, self.attempt, describe(self.status, self.err), duration_str(self.retry_in))


@dataclass
class Stats:
    events: int = 0
    delivered: int = 0
    retries: int = 0
    dead: int = 0


def classify(status, err):
    """RFC 9110 status classes: 2xx delivered; 408, 429, 5xx and network errors retry."""
    if err is not None:
        return RETRY
    if 200 <= status < 300:
        return DELIVERED
    if status in (408, 429) or status >= 500:
        return RETRY
    return PERMANENT


def describe(status, err):
    return str(err) if err is not None else "HTTP %d" % status


def backoff(attempt, base, limit, r):
    """min(limit, base x 2^(attempt-1)) in ns, with equal jitter:
    half is fixed and half is r x (the other half), r in [0,1)."""
    d = base
    i = 1
    while i < attempt and d < limit:
        d *= 2
        i += 1
    d = min(d, limit)
    half = d // 2
    return half + int(r * float(d - half))


def post(url, key, body, timeout_s):
    """Send one event body with the Idempotency-Key header. Returns (status, error)."""
    try:
        u = urlsplit(url)
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        conn = cls(u.hostname, u.port, timeout=timeout_s or None)
        try:
            path = (u.path or "/") + ("?" + u.query if u.query else "")
            conn.request("POST", path, body=body,
                         headers={"Content-Type": "application/json", "Idempotency-Key": key})
            resp = conn.getresponse()
            resp.read(1 << 16)
            return resp.status, None
        finally:
            conn.close()
    except (OSError, http.client.HTTPException, ValueError) as e:
        return 0, e


class DeadLetter:
    """Append lines to a JSONL file."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def write(self, event_json, attempts, last_err, reason):
        """Append one line and sync the file."""
        dead_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        line = '{"event":%s,"attempts":%d,"last_error":%s,"reason":%s,"dead_at":%s}\n' % (
            event_json, attempts, json_str(last_err), json_str(reason), json_str(dead_at))
        with self._lock:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "ab") as f:
                f.write(line.encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())


def replay(path, url, timeout_s):
    """Post each dead-letter line once more. Delivered lines are removed; the rest stay unchanged.
    The file is rewritten with a temp file, sync and rename.
    Returns (replayed, still_dead, error or None)."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        return 0, 0, None
    except OSError as e:
        return 0, 0, e
    replayed = still = 0
    keep = []
    for line in data.split(b"\n"):
        line = line.strip()
        if not line:
            continue
        eid = _event_id(line)
        if eid:
            body = dumps(json.loads(line)["event"]).encode("utf-8")
            status, err = post(url, eid, body, timeout_s)
            if classify(status, err) == DELIVERED:
                replayed += 1
                continue
        still += 1
        keep.append(line + b"\n")
    try:
        _rewrite(path, b"".join(keep))
    except OSError as e:
        return replayed, still, e
    return replayed, still, None


def _event_id(line):
    """The event_id of a dead-letter line, or "" when the line is not valid."""
    try:
        obj = json.loads(line)
        eid = obj["event"]["event_id"]
    except (ValueError, KeyError, TypeError):
        return ""
    return eid if isinstance(eid, str) else ""


def _rewrite(path, data):
    fd, name = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".dead-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    except OSError:
        try:
            os.remove(name)
        except OSError:
            pass
        raise


class Sender:
    """One FIFO sender with a bounded in-memory queue. Call run() in one thread."""

    def __init__(self, url, max_attempts, retry_base, retry_max, max_queue, dead_letter,
                 timeout_s=5.0, rand=random.random, on_outcome=None):
        self.url = url
        self.max_attempts = max(1, max_attempts)
        self.retry_base = retry_base
        self.retry_max = retry_max
        self.max_queue = max(1, max_queue)
        self.dead_letter = dead_letter
        self.timeout_s = timeout_s
        self.rand = rand
        self.on_outcome = on_outcome
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._queue = deque()
        self._busy = False
        self._stats = Stats()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self.run, daemon=True)
        self._thread.start()

    def stop(self):
        """Stop the sender. Queued events go to the dead-letter file."""
        with self._cond:
            self._stop.set()
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join()

    def enqueue(self, ev):
        """Add an event. A full queue sends the event to the dead-letter file."""
        with self._cond:
            self._stats.events += 1
            if len(self._queue) >= self.max_queue:
                full = True
            else:
                full = False
                self._queue.append(ev)
                self._cond.notify_all()
        if full:
            self._dead(Outcome(event=ev), REASON_QUEUE_FULL, "queue full")

    def pending(self):
        """Queued events plus the one in delivery."""
        with self._cond:
            return len(self._queue) + (1 if self._busy else 0)

    def stats(self):
        with self._cond:
            return Stats(**vars(self._stats))

    def run(self):
        """Deliver events until stop(). Then write all queued events to the dead-letter file."""
        while True:
            with self._cond:
                while not self._queue and not self._stop.is_set():
                    self._cond.wait()
                if self._stop.is_set():
                    rest = list(self._queue)
                    self._queue.clear()
                    break
                ev = self._queue.popleft()
                self._busy = True
            self._deliver(ev)
            with self._cond:
                self._busy = False
        for ev in rest:
            self._dead(Outcome(event=ev), REASON_SHUTDOWN, "shutdown before delivery")

    def _deliver(self, ev):
        body = ev.to_json()
        attempt = 0
        while True:
            attempt += 1
            status, err = post(self.url, ev.event_id, body.encode("utf-8"), self.timeout_s)
            out = Outcome(event=ev, attempt=attempt, status=status, err=err)
            kind = classify(status, err)
            if kind == DELIVERED:
                out.delivered = True
                with self._cond:
                    self._stats.delivered += 1
                self._report(out)
                return
            if kind == PERMANENT:
                self._dead(out, REASON_NOT_RETRYABLE, describe(status, err))
                return
            last = describe(status, err)
            if self._stop.is_set():
                self._dead(out, REASON_SHUTDOWN, last)
                return
            if attempt >= self.max_attempts:
                self._dead(out, REASON_MAX_ATTEMPTS, last)
                return
            out.retry_in = backoff(attempt, self.retry_base, self.retry_max, self.rand())
            with self._cond:
                self._stats.retries += 1
            self._report(out)
            if self._stop.wait(out.retry_in / 1e9):
                self._dead(out, REASON_SHUTDOWN, last)
                return

    def _dead(self, out, reason, last_error):
        """Write the dead-letter line and report the outcome."""
        out.dead, out.last_error, out.retry_in = reason, last_error, 0
        if self.dead_letter is None:
            out.err = "no dead-letter file configured"
        else:
            try:
                self.dead_letter.write(out.event.to_json(), out.attempt, last_error, reason)
            except OSError as e:
                out.err = e
        with self._cond:
            self._stats.dead += 1
        self._report(out)

    def _report(self, out):
        if self.on_outcome is not None:
            self.on_outcome(out)
