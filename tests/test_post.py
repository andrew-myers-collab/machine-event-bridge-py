"""Sender, retry, dead letter and replay tests."""
import json
import os
import unittest

from machine_event_bridge import post

from .helpers import Base, SenderHarness, event


class SenderTests(Base):
    def test_delivered_202(self):
        h = SenderHarness(self, 3, 10, True, [202])
        h.s.enqueue(event("1"))
        h.wait()
        o = h.got()
        self.assertEqual((len(o), o[0].delivered, o[0].status), (1, True, 202))
        acc = h.in_.accepted()
        self.assertEqual([a["event_id"] for a in acc], ["DEMO-PRESS-01/count/1"])

    def test_duplicate_200_is_delivered(self):
        h = SenderHarness(self, 3, 10, True, [])
        h.s.enqueue(event("1"))
        h.s.enqueue(event("1"))
        h.wait()
        o = h.got()
        self.assertEqual([x.status for x in o], [202, 200])
        self.assertTrue(o[1].delivered)
        st = h.s.stats()
        self.assertEqual((st.delivered, st.dead, len(h.in_.accepted())), (2, 0, 1))

    def test_retry_503_then_202(self):
        h = SenderHarness(self, 3, 10, True, [503, 202])
        h.s.enqueue(event("1"))
        h.wait()
        o = h.got()
        self.assertEqual(len(o), 2)
        self.assertEqual((o[0].status, o[0].retry_in), (503, 7500 * 1000))
        self.assertTrue(o[1].delivered)
        self.assertEqual(str(o[0]), "retry DEMO-PRESS-01/count/1 attempt 1 failed (HTTP 503), retry in 7.5ms")
        st = h.s.stats()
        self.assertEqual((st.retries, st.delivered), (1, 1))

    def test_not_retryable_422_is_dead_at_once(self):
        h = SenderHarness(self, 5, 10, True, [422])
        h.s.enqueue(event("1"))
        h.wait()
        lines = h.dead_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0]["reason"], lines[0]["attempts"], lines[0]["last_error"]),
                         (post.REASON_NOT_RETRYABLE, 1, "HTTP 422"))
        self.assertEqual(h.in_.requests(), 1)

    def test_408_and_429_retry(self):
        self.assertEqual(post.classify(408, None), post.RETRY)
        self.assertEqual(post.classify(429, None), post.RETRY)
        self.assertEqual(post.classify(500, None), post.RETRY)
        self.assertEqual(post.classify(404, None), post.PERMANENT)
        self.assertEqual(post.classify(0, OSError("x")), post.RETRY)
        self.assertEqual(post.classify(202, None), post.DELIVERED)

    def test_max_attempts_is_dead(self):
        h = SenderHarness(self, 3, 10, True, [503, 503, 503, 202])
        h.s.enqueue(event("1"))
        h.wait()
        lines = h.dead_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0]["reason"], lines[0]["attempts"], lines[0]["last_error"]),
                         (post.REASON_MAX_ATTEMPTS, 3, "HTTP 503"))
        self.assertEqual(lines[0]["event"]["event_id"], "DEMO-PRESS-01/count/1")

    def test_queue_full_goes_to_dead_letter(self):
        h = SenderHarness(self, 3, 1, False, [])
        h.s.enqueue(event("1"))
        h.s.enqueue(event("2"))
        lines = h.dead_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["reason"], post.REASON_QUEUE_FULL)
        self.assertIn("count/2", json.dumps(lines[0]["event"]))
        self.assertEqual(h.s.pending(), 1)

    def test_shutdown_writes_queued_events(self):
        h = SenderHarness(self, 3, 10, False, [])
        h.s.enqueue(event("1"))
        h.s.enqueue(event("2"))
        h.s.stop()
        h.s.run()  # already stopped: the queue goes to the dead-letter file
        lines = h.dead_lines()
        self.assertEqual([x["reason"] for x in lines], [post.REASON_SHUTDOWN] * 2)
        self.assertEqual(h.in_.requests(), 0)

    def test_dead_letter_line_has_the_documented_keys(self):
        h = SenderHarness(self, 3, 10, True, [422])
        h.s.enqueue(event("1"))
        h.wait()
        with open(h.dead, encoding="utf-8") as f:
            line = json.loads(f.readline())
        self.assertEqual(list(line), ["event", "attempts", "last_error", "reason", "dead_at"])
        self.assertRegex(line["dead_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_replay_removes_delivered_lines_only(self):
        h = SenderHarness(self, 3, 10, False, [])
        dl = post.DeadLetter(h.dead)
        for i in ("1", "2", "3"):
            dl.write(event(i).to_json(), 1, "HTTP 503", post.REASON_MAX_ATTEMPTS)
        h.in_.set_rule(lambda ev, n: 422 if ev["event_id"] == "DEMO-PRESS-01/count/2" else 0)
        n, m, err = post.replay(h.dead, h.in_.url, 5)
        self.assertEqual((n, m, err), (2, 1, None))
        lines = h.dead_lines()
        self.assertEqual(len(lines), 1)
        self.assertIn("count/2", json.dumps(lines[0]["event"]))

    def test_replay_keeps_bad_lines_and_missing_file_is_ok(self):
        path = os.path.join(self.tmp, "dead.jsonl")
        self.assertEqual(post.replay(path, "http://127.0.0.1:1/events", 1), (0, 0, None))
        with open(path, "w") as f:
            f.write("not json\n\n")
        n, m, err = post.replay(path, "http://127.0.0.1:1/events", 1)
        self.assertEqual((n, m, err), (0, 1, None))
        with open(path) as f:
            self.assertEqual(f.read(), "not json\n")

    def test_event_json_leaves_out_empty_fields(self):
        ev = post.Event(event_id="D/device/1", event_type="machine.device.offline", device="D",
                        ts="2026-11-30T08:00:00.000Z", seq=3)
        self.assertEqual(ev.to_json(), '{"event_id":"D/device/1","event_type":"machine.device.offline",'
                                       '"device":"D","ts":"2026-11-30T08:00:00.000Z","seq":3}')
        zero = post.Event(event_id="a", event_type="t", device="D", point="p", old=0.0, new=0.0, raw=[0],
                          ts="x", seq=1)
        self.assertIn('"old":0,"new":0,"raw":[0]', zero.to_json())

    def test_network_error_retries_then_dead(self):
        h = SenderHarness(self, 2, 10, True, [])
        h.in_.close()
        h.s.enqueue(event("1"))
        h.wait()
        lines = h.dead_lines()
        self.assertEqual((len(lines), lines[0]["reason"], lines[0]["attempts"]), (1, "max_attempts", 2))


if __name__ == "__main__":
    unittest.main()
