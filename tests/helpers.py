"""Shared helpers for the tests."""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from machine_event_bridge import post
from machine_event_bridge.config import Device, Point
from machine_event_bridge.fakeintake import Intake
from machine_event_bridge.sim import Device as SimDevice

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "golden"
SAMPLES = ROOT / "samples"


def golden(name):
    with open(GOLDEN / name, encoding="utf-8") as f:
        return json.load(f)


def pt(typ, **kw):
    kw.setdefault("name", "p")
    kw.setdefault("table", "holding")
    kw.setdefault("word_order", "big")
    kw.setdefault("scale", 1.0)
    return Point(type=typ, **kw)


def event(eid):
    return post.Event(event_id="DEMO-PRESS-01/count/" + eid, event_type="machine.point.changed",
                      device="DEMO-PRESS-01", point="count", old=1.0, new=2.0, raw=[2],
                      ts="2026-11-30T08:00:00.000Z", seq=1)


def device(addr, *pts):
    return Device(name="DEMO-PRESS-01", address=addr, unit_id=1, timeout=10 ** 9, points=list(pts))


def count_point():
    return Point(name="count", table="holding", address=3, type="uint16", word_order="big", scale=1.0)


class Base(unittest.TestCase):
    """A test case with a temp dir and cleanup helpers."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def start_sim(self, check_writes=True):
        d = SimDevice()
        self.addCleanup(d.close)
        if check_writes:
            self.addCleanup(lambda: self.assertEqual(d.write_attempts(), 0))
        return d

    def start_intake(self, *script):
        i = Intake(*script)
        self.addCleanup(i.close)
        return i


class SenderHarness:
    def __init__(self, case, max_attempts, max_queue, run, script):
        self.in_ = case.start_intake(*script)
        self.dead = os.path.join(case.tmp, "dead.jsonl")
        self.outcomes = []
        self.lock = threading.Lock()
        self.s = post.Sender(self.in_.url, max_attempts, 10 * 10 ** 6, 10 ** 9, max_queue,
                             post.DeadLetter(self.dead), rand=lambda: 0.5, on_outcome=self._on)
        if run:
            self.s.start()
            case.addCleanup(self.s.stop)

    def _on(self, o):
        with self.lock:
            self.outcomes.append(o)

    def got(self):
        with self.lock:
            return list(self.outcomes)

    def wait(self):
        end = time.monotonic() + 5
        while self.s.pending() > 0:
            if time.monotonic() > end:
                raise AssertionError("sender did not finish")
            time.sleep(0.002)
        # The outcome is reported after the sender clears busy; give it a moment.
        time.sleep(0.02)

    def dead_lines(self):
        if not os.path.exists(self.dead):
            return []
        with open(self.dead, encoding="utf-8") as f:
            return [json.loads(x) for x in f.read().strip().split("\n")]
