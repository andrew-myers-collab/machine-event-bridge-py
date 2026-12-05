"""Command line tests: exit codes and output."""
import io
import json
import os
import subprocess
import sys
import unittest

from machine_event_bridge import cli, post

from .helpers import ROOT, SAMPLES, Base


class CliTests(Base):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(list(args), out, err)
        return code, out.getvalue(), err.getvalue()

    def write_config(self, addr="127.0.0.1:1", url="http://127.0.0.1:1/events", dead=None, point=None):
        c = {"intake_url": url, "dead_letter_file": dead or os.path.join(self.tmp, "dead.jsonl"),
             "request_timeout": "1s", "devices": [{"name": "DEMO-PRESS-01", "address": addr, "unit_id": 1,
             "timeout": "500ms", "points": [point or {"name": "count", "table": "holding", "address": 3,
                                                       "type": "uint16", "scale": 0.5}]}]}
        path = os.path.join(self.tmp, "cfg.json")
        with open(path, "w") as f:
            json.dump(c, f)
        return path

    def test_no_arguments_and_unknown_command_give_2(self):
        for args in ([], ["bogus"]):
            code, _, err = self.run_cli(*args)
            self.assertEqual(code, 2)
            self.assertIn("usage:", err)

    def test_missing_config_option_gives_2(self):
        code, _, err = self.run_cli("check")
        self.assertEqual(code, 2)
        self.assertIn("-config FILE is required", err)

    def test_missing_file_gives_2(self):
        self.assertEqual(self.run_cli("check", "-config", os.path.join(self.tmp, "no.json"))[0], 2)

    def test_empty_file_gives_2(self):
        path = os.path.join(self.tmp, "empty.json")
        open(path, "w").close()
        code, _, err = self.run_cli("check", "-config", path)
        self.assertEqual((code, err.strip()), (2, "config: EOF"))

    def test_bad_value_in_config_gives_2(self):
        path = os.path.join(self.tmp, "bad.json")
        with open(path, "w") as f:
            f.write('{"intake_url": "nope"}')
        self.assertEqual(self.run_cli("check", "-config", path)[0], 2)

    def test_wrong_option_gives_2(self):
        code, _, err = self.run_cli("check", "-bogus", "x")
        self.assertEqual(code, 2)
        self.assertIn("flag provided but not defined: -bogus", err)
        self.assertEqual(self.run_cli("check", "-config")[0], 2)

    def test_check_ok_and_option_styles(self):
        demo_cfg = str(SAMPLES / "demo_config.json")
        for args in (["-config", demo_cfg], ["--config", demo_cfg], ["-config=" + demo_cfg]):
            code, out, _ = self.run_cli("check", *args)
            self.assertEqual((code, out.strip()), (0, "config OK"))

    def test_probe_reads_one_point(self):
        d = self.start_sim()
        d.set_holding(3, 221)
        path = self.write_config(addr=d.addr)
        code, out, _ = self.run_cli("probe", "-config", path, "-device", "DEMO-PRESS-01", "-point", "count")
        self.assertEqual((code, out.strip()), (0, "count raw=[221] value=110.5"))

    def test_probe_unknown_device_or_point_gives_2(self):
        path = self.write_config()
        code, _, err = self.run_cli("probe", "-config", path, "-device", "X", "-point", "count")
        self.assertEqual((code, err.strip()), (2, 'config: no device "X"'))
        code, _, err = self.run_cli("probe", "-config", path, "-device", "DEMO-PRESS-01", "-point", "nope")
        self.assertEqual((code, err.strip()), (2, 'config: device "DEMO-PRESS-01" has no point "nope"'))

    def test_probe_modbus_error_gives_1(self):
        d = self.start_sim()
        # The simulated device has 1000 entries, so address 5000 gives an exception response.
        path = self.write_config(addr=d.addr, point={"name": "far", "table": "holding", "address": 5000,
                                                     "type": "uint16"})
        code, _, err = self.run_cli("probe", "-config", path, "-device", "DEMO-PRESS-01", "-point", "far")
        self.assertEqual(code, 1)
        self.assertIn("MB002", err)

    def test_probe_connect_error_gives_1(self):
        path = self.write_config(addr="127.0.0.1:1")
        code, _, err = self.run_cli("probe", "-config", path, "-device", "DEMO-PRESS-01", "-point", "count")
        self.assertEqual(code, 1)
        self.assertIn("MB001", err)

    def test_replay_exit_codes(self):
        intake = self.start_intake()
        dead = os.path.join(self.tmp, "dead.jsonl")
        path = self.write_config(url=intake.url, dead=dead)
        self.assertEqual(self.run_cli("replay", "-config", path)[1].strip(), "replayed 0, still dead 0")
        dl = post.DeadLetter(dead)
        for i in ("1", "2"):
            dl.write('{"event_id":"E%s","event_type":"t"}' % i, 1, "HTTP 503", "max_attempts")
        code, out, _ = self.run_cli("replay", "-config", path)
        self.assertEqual((code, out.strip()), (0, "replayed 2, still dead 0"))
        dl.write('{"event_id":"E3","event_type":"t"}', 1, "HTTP 503", "max_attempts")
        intake.set_script(422)
        code, out, _ = self.run_cli("replay", "-config", path)
        self.assertEqual((code, out.strip()), (1, "replayed 0, still dead 1"))

    def test_demo_exits_0_with_summary(self):
        r = subprocess.run([sys.executable, "-m", "machine_event_bridge", "demo"], cwd=str(ROOT),
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertTrue(lines[-3].startswith("== replay: replayed 1, still dead 0"))
        self.assertIn("events 19, delivered 19, retries 7, dead letters 1", lines[-2])
        self.assertEqual(lines[-1], "== write requests seen by device: 0")


if __name__ == "__main__":
    unittest.main()
