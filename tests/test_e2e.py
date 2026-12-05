"""End-to-end tests: simulated device, poller, sender, fake intake."""
import json
import os
import socket
import struct
import threading
import time
import unittest

from machine_event_bridge import poller, post
from machine_event_bridge.bridge import run_bridge
from machine_event_bridge.config import Config, Point

from .helpers import Base, count_point, device


class E2ETests(Base):
    def make_sender(self, intake, run=True, max_attempts=3):
        s = post.Sender(intake.url, max_attempts, 10 ** 6, 10 ** 7, 100,
                        post.DeadLetter(os.path.join(self.tmp, "dead.jsonl")))
        if run:
            s.start()
            self.addCleanup(s.stop)
        return s

    def wait_idle(self, s):
        end = time.monotonic() + 5
        while s.pending() > 0:
            self.assertLess(time.monotonic(), end, "sender did not finish")
            time.sleep(0.002)

    def test_change_produces_one_event(self):
        d = self.start_sim()
        intake = self.start_intake()
        s = self.make_sender(intake)
        p = poller.Poller(device(d.addr, count_point()), 3, False, poller.Counter(), s.enqueue)
        self.addCleanup(p.close)
        self.assertIsNone(p.poll())
        d.set_holding(3, 7)
        self.assertIsNone(p.poll())
        self.assertIsNone(p.poll())
        self.wait_idle(s)
        time.sleep(0.05)
        got = intake.accepted()
        self.assertEqual(len(got), 1)
        ev = got[0]
        self.assertEqual((ev["event_type"], ev["old"], ev["new"], ev["point"], ev["raw"]),
                         (poller.TYPE_CHANGED, 0, 7, "count", [7]))

    def test_offline_after_three_drops_then_online(self):
        d = self.start_sim()
        intake = self.start_intake()
        s = self.make_sender(intake)
        p = poller.Poller(device(d.addr, count_point()), 3, False, poller.Counter(), s.enqueue)
        self.addCleanup(p.close)
        self.assertIsNone(p.poll())
        d.drop_next(3)
        for i in range(3):
            self.assertIsNotNone(p.poll(), "poll %d should fail" % (i + 1))
        d.set_holding(3, 9)
        self.assertIsNone(p.poll())
        self.wait_idle(s)
        time.sleep(0.05)
        self.assertEqual([e["event_type"] for e in intake.accepted()],
                         [poller.TYPE_OFFLINE, poller.TYPE_ONLINE, poller.TYPE_CHANGED])

    def test_initial_events_and_seq_and_event_id(self):
        d = self.start_sim()
        events = []
        running = Point(name="running", table="coil", address=0, type="bool", word_order="big", scale=1.0)
        clock = iter([1764489600123, 1764489600123])
        p = poller.Poller(device(d.addr, count_point(), running), 3, True, poller.Counter(), events.append,
                          now_ms=lambda: next(clock))
        self.addCleanup(p.close)
        p.poll()
        self.assertEqual([e.event_type for e in events], [poller.TYPE_INITIAL] * 2)
        self.assertEqual([e.seq for e in events], [1, 2])
        self.assertEqual(events[0].event_id, "DEMO-PRESS-01/count/1764489600123")
        self.assertEqual(events[0].ts, "2025-11-30T08:00:00.123Z")
        self.assertIsNone(events[0].old)
        # A second poll in the same millisecond gets a later time, so event IDs stay unique.
        d.set_holding(3, 1)
        p.poll()
        self.assertEqual(events[-1].event_id, "DEMO-PRESS-01/count/1764489600124")

    def test_no_initial_event_when_emit_initial_is_false(self):
        d = self.start_sim()
        events = []
        p = poller.Poller(device(d.addr, count_point()), 3, False, poller.Counter(), events.append)
        self.addCleanup(p.close)
        p.poll()
        self.assertEqual(events, [])

    def test_nan_value_is_sent_as_absent(self):
        d = self.start_sim()
        events = []
        f = Point(name="f", table="input", address=0, type="float32", word_order="big", scale=1.0)
        p = poller.Poller(device(d.addr, f), 3, False, poller.Counter(), events.append)
        self.addCleanup(p.close)
        p.poll()
        d.set_input(0, 0x7FC0)  # float32 NaN
        p.poll()
        self.assertEqual(len(events), 1)
        self.assertIsNone(events[0].new)
        self.assertNotIn('"new"', events[0].to_json())

    def test_shutdown_writes_queued_events_to_dead_letter(self):
        d = self.start_sim()
        intake = self.start_intake()
        s = self.make_sender(intake, run=False)
        running = Point(name="running", table="coil", address=0, type="bool", word_order="big", scale=1.0)
        p = poller.Poller(device(d.addr, count_point(), running), 3, True, poller.Counter(), s.enqueue)
        self.addCleanup(p.close)
        p.poll()
        self.assertEqual(s.pending(), 2)
        s.stop()
        s.run()
        with open(os.path.join(self.tmp, "dead.jsonl"), encoding="utf-8") as f:
            lines = [json.loads(x) for x in f]
        self.assertEqual([x["reason"] for x in lines], ["shutdown", "shutdown"])
        self.assertEqual(intake.requests(), 0)

    def test_negative_control_raw_fc06_is_counted(self):
        d = self.start_sim(check_writes=False)
        with socket.create_connection(("127.0.0.1", int(d.addr.split(":")[1])), timeout=2) as c:
            c.sendall(bytes([0, 1, 0, 0, 0, 6, 1, 6, 0, 0, 0, 1]))
            resp = b""
            while len(resp) < 9:
                resp += c.recv(9 - len(resp))
        self.assertEqual((resp[7], resp[8]), (0x86, 0x01))
        self.assertEqual(d.write_attempts(), 1)

    def test_run_bridge_polls_and_stops_cleanly(self):
        d = self.start_sim()
        intake = self.start_intake()
        cfg = Config(intake_url=intake.url, poll_interval=20 * 10 ** 6, request_timeout=2 * 10 ** 9,
                     max_attempts=3, retry_base=10 ** 6, retry_max=10 ** 7, max_queue=100,
                     dead_letter_file=os.path.join(self.tmp, "dead.jsonl"), offline_after=3,
                     emit_initial=True, devices=[device(d.addr, count_point())])
        logs = []
        stop = threading.Event()
        t = threading.Thread(target=run_bridge, args=(cfg, stop, logs.append))
        t.start()
        end = time.monotonic() + 5
        while not intake.accepted() and time.monotonic() < end:
            time.sleep(0.01)
        stop.set()
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertTrue(intake.accepted())
        # A poller thread can log an event before the start line.
        self.assertTrue(any(x.startswith("bridge started: 1 devices") for x in logs))
        self.assertTrue(logs[-1].startswith("bridge stopped: events "))


if __name__ == "__main__":
    unittest.main()
