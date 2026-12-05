"""Read one device and turn value changes into events."""
import math
import threading
import time

from . import modbus
from .points import changed, decode, plan, read
from .post import Event

TYPE_INITIAL = "machine.point.initial"
TYPE_CHANGED = "machine.point.changed"
TYPE_OFFLINE = "machine.device.offline"
TYPE_ONLINE = "machine.device.online"


class Counter:
    """A thread-safe counter. All pollers of one bridge process share one."""

    def __init__(self):
        self._n = 0
        self._lock = threading.Lock()

    def next(self):
        with self._lock:
            self._n += 1
            return self._n


def num(v):
    """Map NaN and Inf to None, because JSON has no value for them."""
    return None if math.isnan(v) or math.isinf(v) else v


def format_ts(ms):
    """UTC time as "2006-01-02T15:04:05.000Z" from Unix milliseconds."""
    secs, milli = divmod(ms, 1000)
    t = time.gmtime(secs)
    return "%04d-%02d-%02dT%02d:%02d:%02d.%03dZ" % (t.tm_year, t.tm_mon, t.tm_mday,
                                                    t.tm_hour, t.tm_min, t.tm_sec, milli)


class Poller:
    """Poll one device. seq is shared by all pollers of one bridge process."""

    def __init__(self, dev, offline_after, emit_initial, seq, emit, now_ms=None):
        self.dev = dev
        self.reqs = plan(dev.points)
        self.offline_after = max(1, offline_after)
        self.emit_initial = emit_initial
        self.seq = seq
        self.emit = emit
        self.now_ms = now_ms or (lambda: time.time_ns() // 10 ** 6)
        self._lock = threading.Lock()
        self._client = None
        self._fails = 0
        self._offline = False
        self._last_ms = 0
        self._last = {}  # last value that produced an event, or the first read

    @property
    def name(self):
        return self.dev.name

    def poll(self):
        """Read the device once and emit events. Returns the read error, or None."""
        with self._lock:
            # The poll time in ms is part of event_id, so keep it strictly increasing per device.
            ms = self.now_ms()
            if ms <= self._last_ms:
                ms = self._last_ms + 1
            self._last_ms = ms
            try:
                raws = self._read()
            except modbus.ModbusError as e:
                self._fails += 1
                if self._fails >= self.offline_after and not self._offline:
                    self._offline = True
                    self._send(ms, TYPE_OFFLINE, "", None, None, None)
                return e
            self._fails = 0
            if self._offline:
                self._offline = False
                self._send(ms, TYPE_ONLINE, "", None, None, None)
            for pt in self.dev.points:
                raw = raws[pt.name]
                v = decode(pt, raw)
                if pt.name not in self._last:
                    self._last[pt.name] = v
                    if self.emit_initial:
                        self._send(ms, TYPE_INITIAL, pt.name, None, num(v), raw)
                elif changed(pt, self._last[pt.name], v):
                    last = self._last[pt.name]
                    self._last[pt.name] = v
                    self._send(ms, TYPE_CHANGED, pt.name, num(last), num(v), raw)
            return None

    def run(self, stop, every_s, logf=None):
        """Poll every interval until the stop event is set."""
        nxt = time.monotonic()
        while True:
            err = self.poll()
            if err is not None and logf is not None:
                logf("poll %s failed: %s" % (self.dev.name, err))
            nxt = max(nxt + every_s, time.monotonic())  # like a Go ticker, drop missed ticks
            if stop.wait(max(0.0, nxt - time.monotonic())):
                return

    def close(self):
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None

    def _read(self):
        """Dial when needed. Any error closes the connection; the next poll dials again."""
        if self._client is None:
            self._client = modbus.dial(self.dev.address, self.dev.unit_id, self.dev.timeout / 1e9)
        try:
            return read(self._client, self.reqs)
        except modbus.ModbusError:
            self._client.close()
            self._client = None
            raise

    def _send(self, ms, typ, point, old, new, raw):
        key = point or "device"
        self.emit(Event(event_id="%s/%s/%d" % (self.dev.name, key, ms), event_type=typ,
                        device=self.dev.name, point=point, old=old, new=new, raw=raw,
                        ts=format_ts(ms), seq=self.seq.next()))
