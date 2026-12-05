"""Config and input tests."""
import json
import os
import unittest

from machine_event_bridge import config

from .helpers import SAMPLES, Base, golden


def cfg_text(**over):
    c = {"intake_url": "http://127.0.0.1:8080/events", "dead_letter_file": "dead.jsonl",
         "devices": [{"name": "DEMO-PRESS-01", "address": "127.0.0.1:5020", "unit_id": 1,
                      "points": [{"name": "p", "table": "holding", "address": 0, "type": "uint16"}]}]}
    c.update(over)
    return json.dumps(c)


class ConfigTests(Base):
    def fails(self, text, want):
        with self.assertRaises(config.ConfigError) as cm:
            config.parse(text)
        self.assertIn(want, str(cm.exception))
        self.assertTrue(str(cm.exception).startswith("config: "))

    def test_load_demo_config_and_defaults(self):
        c = config.load(str(SAMPLES / "demo_config.json"))
        self.assertEqual([d.name for d in c.devices], ["DEMO-PRESS-01", "DEMO-PRESS-02"])
        self.assertEqual((c.retry_base, c.offline_after, c.emit_initial), (200 * 10 ** 6, 3, True))
        p = c.devices[0].points[1]  # bad_point has no scale or word_order
        self.assertEqual((p.scale, p.word_order), (1.0, "big"))

    def test_default_values(self):
        c = config.parse(cfg_text())
        self.assertEqual((c.max_attempts, c.max_queue, c.poll_interval, c.request_timeout, c.retry_max),
                         (5, 10000, 10 ** 9, 5 * 10 ** 9, 10 * 10 ** 9))
        self.assertEqual(c.devices[0].timeout, 2 * 10 ** 9)

    def test_unknown_field_is_an_error(self):
        self.fails(cfg_text(poll_intervall="1s"), "poll_intervall")

    def test_unknown_point_field_is_an_error(self):
        c = json.loads(cfg_text())
        c["devices"][0]["points"][0]["colour"] = "red"
        self.fails(json.dumps(c), "colour")

    def test_bad_duration(self):
        self.fails(cfg_text(poll_interval="soon"), "invalid duration")
        self.fails(cfg_text(poll_interval=5), "duration must be a string")

    def test_wrong_type(self):
        self.fails(cfg_text(max_attempts="3"), "max_attempts")

    def test_intake_url_must_be_http(self):
        self.fails(cfg_text(intake_url="ftp://host/x"), "must be an http or https URL")

    def test_retry_max_below_base(self):
        self.fails(cfg_text(retry_base="2s", retry_max="1s"), "retry_max must be >= retry_base")

    def test_dead_letter_file_is_required(self):
        self.fails(cfg_text(dead_letter_file=""), "dead_letter_file is required")

    def test_point_rules(self):
        base = json.loads(cfg_text())

        def with_point(**kw):
            c = json.loads(json.dumps(base))
            c["devices"][0]["points"][0].update(kw)
            return json.dumps(c)
        self.fails(with_point(name="device"), "reserved for device events")
        self.fails(with_point(name="a b"), "must not contain")
        self.fails(with_point(type="float64"), "is not bool, uint16")
        self.fails(with_point(word_order="mid"), "is not big or little")
        self.fails(with_point(deadband=-1), "deadband must be >= 0")
        self.fails(with_point(address=65535, type="uint32"), "out of range 0..65535")

    def test_device_rules(self):
        c = json.loads(cfg_text())
        c["devices"][0]["unit_id"] = 256
        self.fails(json.dumps(c), "unit_id must be 0..255")
        c["devices"][0]["unit_id"] = 1
        c["devices"][0]["address"] = "no-port"
        self.fails(json.dumps(c), "missing port in address")
        c["devices"][0]["address"] = "127.0.0.1:1"
        c["devices"].append(dict(c["devices"][0]))
        self.fails(json.dumps(c), "is used twice")

    def test_missing_file_empty_file_and_extra_data(self):
        with self.assertRaises(config.ConfigError):
            config.load(os.path.join(self.tmp, "nope.json"))
        empty = os.path.join(self.tmp, "empty.json")
        open(empty, "w").close()
        with self.assertRaises(config.ConfigError) as cm:
            config.load(empty)
        self.assertEqual(str(cm.exception), "config: EOF")
        self.fails(cfg_text() + " {}", "extra data")
        self.fails("[1]", "cannot unmarshal")
        self.fails("{not json", "invalid JSON")

    def test_no_path(self):
        with self.assertRaises(config.ConfigError) as cm:
            config.load("")
        self.assertIn("-config FILE is required", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
