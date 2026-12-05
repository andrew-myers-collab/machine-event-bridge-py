"""Rule tests: decode, change detection, request plan, number format."""
import math
import unittest

from machine_event_bridge.gofmt import dumps, duration_str, format_float, json_float, parse_duration
from machine_event_bridge.points import changed, decode, plan
from machine_event_bridge.poller import format_ts, num

from .helpers import pt


class DecodeTests(unittest.TestCase):
    def test_int16_negative_and_uint16(self):
        self.assertEqual(decode(pt("int16"), [0xFFF6]), -10)
        self.assertEqual(decode(pt("uint16"), [0xFFF6]), 65526)

    def test_bool_is_zero_or_one(self):
        self.assertEqual(decode(pt("bool", table="coil"), [1]), 1.0)
        self.assertEqual(decode(pt("bool", table="coil"), [0]), 0.0)

    def test_32_bit_word_order(self):
        little = pt("uint32", word_order="little")
        self.assertEqual(decode(pt("uint32"), [1, 2]), 65538)
        self.assertEqual(decode(little, [1, 2]), 131073)
        self.assertEqual(decode(pt("int32"), [0xFFFF, 0xFFFE]), -2)

    def test_float32_both_orders(self):
        self.assertEqual(decode(pt("float32"), [0x3FC0, 0]), 1.5)
        self.assertEqual(decode(pt("float32", word_order="little"), [0, 0x3FC0]), 1.5)

    def test_scale_rounds_to_12_digits(self):
        p = pt("int16", scale=0.1)
        self.assertEqual(decode(p, [221]), 22.1)
        self.assertEqual(decode(p, [0xFFF6]), -1)
        self.assertEqual(decode(pt("uint16", scale=0.01), [7]), 0.07)


class ChangedTests(unittest.TestCase):
    def test_deadband_zero_fires_on_any_difference(self):
        p = pt("uint16")
        self.assertTrue(changed(p, 5, 6))
        self.assertFalse(changed(p, 5, 5))

    def test_deadband_compares_with_last_sent_value(self):
        p = pt("float32", deadband=0.5)
        self.assertFalse(changed(p, 20, 20.25))
        self.assertTrue(changed(p, 20, 20.5))

    def test_nan_rules(self):
        p = pt("float32")
        nan = math.nan
        self.assertFalse(changed(p, nan, nan))
        self.assertTrue(changed(p, nan, 1))
        self.assertTrue(changed(p, 1, nan))
        p.deadband = 0.5
        self.assertTrue(changed(p, 1, nan))
        self.assertIsNone(num(nan))
        self.assertIsNone(num(math.inf))
        self.assertEqual(num(2.5), 2.5)


class PlanTests(unittest.TestCase):
    def test_span_limit_splits_requests(self):
        pts = [pt("uint16", name="a", address=0), pt("uint16", name="b", address=8),
               pt("uint16", name="c", address=17), pt("uint16", name="d", address=26)]
        sizes = [r.qty for r in plan(pts)]
        self.assertEqual(sizes, [26 - 0 + 1])  # all gaps are 8 or less, span 27 is within 125
        wide = [pt("uint16", name="p%d" % i, address=i * 9) for i in range(20)]
        self.assertTrue(all(r.qty <= 125 for r in plan(wide)))
        self.assertGreater(len(plan(wide)), 1)

    def test_merge_keeps_stable_order_for_equal_addresses(self):
        a = pt("uint16", name="a", address=1)
        b = pt("uint16", name="b", address=1)
        self.assertEqual([p.name for p in plan([a, b])[0].points], ["a", "b"])


class FormatTests(unittest.TestCase):
    def test_format_float_matches_go(self):
        cases = [(0.0, "0"), (-0.0, "-0"), (1200.0, "1200"), (22.1, "22.1"), (-1.0, "-1"), (1e6, "1e+06"),
                 (123456.0, "123456"), (1.5e-5, "1.5e-05"), (0.0001, "0.0001"), (1234567.0, "1.234567e+06"),
                 (math.nan, "NaN"), (math.inf, "+Inf"), (-math.inf, "-Inf")]
        for v, want in cases:
            with self.subTest(v=v):
                self.assertEqual(format_float(v), want)

    def test_json_float_matches_go(self):
        cases = {1201.0: "1201", 21.5: "21.5", 1e-7: "1e-7", 1e21: "1e+21", 1e20: "100000000000000000000",
                 0.000001: "0.000001", 0.0: "0"}
        for v, want in cases.items():
            with self.subTest(v=v):
                self.assertEqual(json_float(v), want)

    def test_dumps_escapes_like_go(self):
        self.assertEqual(dumps({"a": "<&>"}), '{"a":"\\u003c\\u0026\\u003e"}')

    def test_duration_text_matches_go(self):
        ns = 1
        cases = {0: "0s", 7500 * 1000: "7.5ms", 155 * 10 ** 6: "155ms", 1500 * 10 ** 6: "1.5s",
                 90 * 10 ** 9: "1m30s", 3600 * 10 ** 9: "1h0m0s", 1500: "1.5µs", 5 * ns: "5ns"}
        for v, want in cases.items():
            with self.subTest(v=v):
                self.assertEqual(duration_str(v), want)

    def test_parse_duration(self):
        self.assertEqual(parse_duration("200ms"), 200 * 10 ** 6)
        self.assertEqual(parse_duration("1m30s"), 90 * 10 ** 9)
        self.assertEqual(parse_duration("1.5s"), 1500 * 10 ** 6)
        for bad in ("", "5", "1x", "abc"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse_duration(bad)

    def test_timestamp_format(self):
        self.assertEqual(format_ts(1764489600123), "2025-11-30T08:00:00.123Z")
        self.assertEqual(format_ts(5), "1970-01-01T00:00:00.005Z")


if __name__ == "__main__":
    unittest.main()
