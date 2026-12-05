"""Golden tests: the port gives the values of the original."""
import io
import json
import re
import unittest
from unittest import mock

from machine_event_bridge import cli, config, demo, post
from machine_event_bridge.points import changed, decode, plan

from .helpers import GOLDEN, SAMPLES, golden, pt


class GoldenTests(unittest.TestCase):
    def test_golden_decode_vectors(self):
        g = golden("decode.json")
        for c in g["decode"]:
            with self.subTest(c):
                p = pt(c["type"], word_order=c["word_order"], scale=float(c["scale"]))
                self.assertEqual(decode(p, c["raw"]), c["want"])

    def test_golden_deadband_slow_drift(self):
        g = golden("decode.json")["deadband_slow_drift"]
        p = pt("float32", deadband=g["deadband"])
        last, fired = g["start"], 0
        for v in g["values"]:
            if changed(p, last, v):
                fired += 1
                last = v
        self.assertEqual((fired, last), (g["fired"], g["last"]))

    def test_golden_plan(self):
        for c in golden("plan.json")["cases"]:
            with self.subTest(c["name"]):
                pts = [pt(q["type"], name=q["name"], table=q["table"], address=q["address"]) for q in c["points"]]
                got = [{"table": r.table, "start": r.start, "qty": r.qty, "points": [p.name for p in r.points]}
                       for r in plan(pts)]
                self.assertEqual(got, c["want"])

    def test_golden_backoff(self):
        g = golden("backoff.json")
        for c in g["cases"]:
            with self.subTest(c):
                self.assertEqual(post.backoff(c["attempt"], g["base_ns"], g["limit_ns"], c["r"]), c["want_ns"])

    def test_golden_event_body(self):
        g = golden("event_body.json")
        e = g["event"]
        ev = post.Event(event_id=e["event_id"], event_type=e["event_type"], device=e["device"], point=e["point"],
                        old=e["old"], new=e["new"], raw=e["raw"], ts=e["ts"], seq=e["seq"])
        self.assertEqual(ev.to_json(), g["compact"])

    def test_golden_config(self):
        g = golden("config.json")
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(["check", "-config", str(SAMPLES / "demo_config.json")], out, err)
        self.assertEqual((code, out.getvalue().strip()), (0, g["demo_check_output"]))
        for c in g["cases"]:
            with self.subTest(c):
                text = g["template"].replace("%TABLE%", c["table"]).replace("%EXTRA%", c["extra"])
                if c["error"] is None:
                    config.parse(text)
                else:
                    with self.assertRaises(config.ConfigError) as cm:
                        config.parse(text)
                    self.assertIn(c["error"], str(cm.exception))

    def test_golden_demo_output(self):
        out = io.StringIO()
        code = demo.run(out)
        self.assertEqual(code, 0)
        got = re.sub(r"127\.0\.0\.1:\d+", "127.0.0.1:<port>", out.getvalue())
        got = re.sub(r"retry in \S+", "retry in <delay>", got)
        want = (GOLDEN / "demo_output.txt").read_text(encoding="utf-8")
        self.assertEqual(got.splitlines(), want.splitlines())


if __name__ == "__main__":
    unittest.main()
