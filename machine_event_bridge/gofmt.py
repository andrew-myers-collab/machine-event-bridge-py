"""Print numbers, durations and JSON the same way as the Go original.

Durations are integer nanoseconds, like Go time.Duration.
"""
import json
import math
import re
from decimal import Decimal
from fractions import Fraction

NS = {"ns": 1, "us": 1000, "\u00b5s": 1000, "\u03bcs": 1000,
      "ms": 10 ** 6, "s": 10 ** 9, "m": 60 * 10 ** 9, "h": 3600 * 10 ** 9}


def _digits(v):
    """Shortest round-trip digits of a finite v > 0: (digit string, decimal point position)."""
    _, digs, exp = Decimal(repr(v)).as_tuple()
    dp = len(digs) + exp
    return ("".join(map(str, digs)).rstrip("0") or "0"), dp


def _exp_form(sign, s, dp):
    e = dp - 1
    mant = s[0] + ("." + s[1:] if len(s) > 1 else "")
    return "%s%se%s%02d" % (sign, mant, "-" if e < 0 else "+", abs(e))


def _fixed_form(sign, s, dp):
    if dp <= 0:
        return sign + "0." + "0" * (-dp) + s
    if dp >= len(s):
        return sign + s + "0" * (dp - len(s))
    return sign + s[:dp] + "." + s[dp:]


def format_float(v):
    """Go strconv.FormatFloat(v, 'g', -1, 64)."""
    if v != v:
        return "NaN"
    if math.isinf(v):
        return "+Inf" if v > 0 else "-Inf"
    sign = "-" if math.copysign(1, v) < 0 else ""
    if v == 0:
        return sign + "0"
    s, dp = _digits(abs(v))
    if dp - 1 < -4 or dp - 1 >= 6:
        return _exp_form(sign, s, dp)
    return _fixed_form(sign, s, dp)


def json_float(v):
    """Go encoding/json float64 output. NaN and Inf are not allowed."""
    if v != v or math.isinf(v):
        raise ValueError("NaN and Inf have no JSON form")
    sign = "-" if math.copysign(1, v) < 0 else ""
    if v == 0:
        return sign + "0"
    s, dp = _digits(abs(v))
    a = abs(v)
    if a < 1e-6 or a >= 1e21:
        out = _exp_form(sign, s, dp)
        return re.sub(r"e-0(\d)$", r"e-\1", out)
    return _fixed_form(sign, s, dp)


def json_str(s):
    """Go encoding/json string output (escapes <, >, & and the line separators)."""
    out = json.dumps(s, ensure_ascii=False)
    for code in (0x3c, 0x3e, 0x26, 0x2028, 0x2029):
        out = out.replace(chr(code), chr(92) + "u%04x" % code)
    return out


def dumps(obj):
    """Compact JSON like Go json.Marshal. Dict order is kept."""
    if obj is None:
        return "null"
    if obj is True:
        return "true"
    if obj is False:
        return "false"
    if isinstance(obj, int):
        return str(obj)
    if isinstance(obj, float):
        return json_float(obj)
    if isinstance(obj, str):
        return json_str(obj)
    if isinstance(obj, (list, tuple)):
        return "[" + ",".join(dumps(x) for x in obj) + "]"
    if isinstance(obj, dict):
        return "{" + ",".join(json_str(k) + ":" + dumps(v) for k, v in obj.items()) + "}"
    raise TypeError("cannot encode %r" % (obj,))


def duration_str(d):
    """Go Duration.String()."""
    if d == 0:
        return "0s"
    sign = "-" if d < 0 else ""
    u = abs(d)
    if u < 10 ** 9:
        unit, prec = ("ns", 0) if u < 1000 else (("\u00b5s", 3) if u < 10 ** 6 else ("ms", 6))
        ip, frac = divmod(u, 10 ** prec)
        text = str(ip)
        f = ("%0*d" % (prec, frac)).rstrip("0") if prec else ""
        return sign + text + ("." + f if f else "") + unit
    secs, frac = divmod(u, 10 ** 9)
    f = ("%09d" % frac).rstrip("0")
    text = str(secs % 60) + ("." + f if f else "") + "s"
    mins = secs // 60
    if mins:
        text = "%dm" % (mins % 60) + text
        hours = mins // 60
        if hours:
            text = "%dh" % hours + text
    return sign + text


def round_duration(d, m):
    """Go Duration.Round for d >= 0."""
    r = d % m
    return d - r if r + r < m else d + m - r


_PART = re.compile(r"([0-9]*(?:\.[0-9]*)?)([^0-9.]*)")


def parse_duration(s):
    """Go time.ParseDuration. Raises ValueError with the Go message."""
    orig = s
    if s == "":
        raise ValueError('time: invalid duration ""')
    neg = False
    if s[0] in "+-":
        neg = s[0] == "-"
        s = s[1:]
    if s == "0":
        return 0
    if s == "":
        raise ValueError('time: invalid duration "%s"' % orig)
    total = Fraction(0)
    while s:
        m = _PART.match(s)
        num, unit = m.group(1), m.group(2)
        if num in ("", "."):
            raise ValueError('time: invalid duration "%s"' % orig)
        if unit == "":
            raise ValueError('time: missing unit in duration "%s"' % orig)
        if unit not in NS:
            raise ValueError('time: unknown unit "%s" in duration "%s"' % (unit, orig))
        total += Fraction(Decimal(num)) * NS[unit]
        s = s[m.end():]
    n = int(total)
    return -n if neg else n
