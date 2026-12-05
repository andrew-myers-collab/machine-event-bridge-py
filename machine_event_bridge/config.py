"""Load and check the bridge JSON config. Durations are Go duration strings."""
import json
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .gofmt import parse_duration

SEC = 10 ** 9
MS = 10 ** 6
TABLES = ("coil", "discrete", "holding", "input")
TYPES = ("bool", "uint16", "int16", "uint32", "int32", "float32")


class ConfigError(Exception):
    """A config problem. The text starts with "config: "."""


@dataclass
class Point:
    name: str = ""
    table: str = ""
    address: int = 0
    type: str = ""
    word_order: str = ""
    scale: float = 0.0
    deadband: float = 0.0

    @property
    def width(self):
        """Registers (or bits) the point uses."""
        return 2 if self.type in ("uint32", "int32", "float32") else 1


@dataclass
class Device:
    name: str = ""
    address: str = ""
    unit_id: int = 0
    timeout: int = 0  # ns
    points: list = field(default_factory=list)


@dataclass
class Config:
    intake_url: str = ""
    poll_interval: int = 0  # ns
    request_timeout: int = 0
    max_attempts: int = 0
    retry_base: int = 0
    retry_max: int = 0
    max_queue: int = 0
    dead_letter_file: str = ""
    offline_after: int = 0
    emit_initial: bool = False
    devices: list = field(default_factory=list)


def quote(s):
    return json.dumps(s, ensure_ascii=False)


def _kind(v):
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    return {str: "string", list: "array", dict: "object"}.get(type(v), "value")


def _bad(path, v, want):
    return ConfigError("config: json: cannot unmarshal %s into field %s of type %s" % (_kind(v), path, want))


def _get(obj, key, path, want):
    """Read one field with a type check. A missing key or null gives the zero value."""
    v = obj.get(key)
    where = path + key
    if v is None:
        return {"string": "", "int": 0, "float": 0.0, "bool": False, "duration": 0}[want]
    if want == "string":
        if not isinstance(v, str):
            raise _bad(where, v, "string")
        return v
    if want == "int":
        if isinstance(v, bool) or not isinstance(v, int):
            raise _bad(where, v, "int")
        return v
    if want == "float":
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise _bad(where, v, "float64")
        return float(v)
    if want == "bool":
        if not isinstance(v, bool):
            raise _bad(where, v, "bool")
        return v
    if not isinstance(v, str):
        raise ConfigError('config: duration must be a string such as "1s"')
    try:
        return parse_duration(v)
    except ValueError as e:
        raise ConfigError("config: %s" % e)


def _fields(obj, known, path, what):
    if not isinstance(obj, dict):
        raise ConfigError("config: json: cannot unmarshal %s into %s" % (_kind(obj), what))
    for k in obj:
        if k not in known:
            raise ConfigError('config: json: unknown field %s' % quote(k))


def _list(obj, key, path):
    v = obj.get(key)
    if v is None:
        return []
    if not isinstance(v, list):
        raise _bad(path + key, v, "array")
    return v


def _decode(text):
    if text.strip() == "":
        raise ConfigError("config: EOF")

    def no_const(name):
        raise ValueError("invalid number %s" % name)

    dec = json.JSONDecoder(parse_constant=no_const)
    try:
        start = len(text) - len(text.lstrip())
        obj, end = dec.raw_decode(text, start)
    except ValueError as e:
        raise ConfigError("config: invalid JSON: %s" % e)
    if text[end:].strip():
        raise ConfigError("config: extra data after the JSON object")
    return obj


def parse(text):
    """Decode config JSON text, apply defaults, check it. Unknown fields are an error."""
    obj = _decode(text)
    _fields(obj, ("intake_url", "poll_interval", "request_timeout", "max_attempts", "retry_base",
                  "retry_max", "max_queue", "dead_letter_file", "offline_after", "emit_initial",
                  "devices"), "", "Go value of type config.Config")
    c = Config(
        intake_url=_get(obj, "intake_url", "", "string"),
        poll_interval=_get(obj, "poll_interval", "", "duration"),
        request_timeout=_get(obj, "request_timeout", "", "duration"),
        max_attempts=_get(obj, "max_attempts", "", "int"),
        retry_base=_get(obj, "retry_base", "", "duration"),
        retry_max=_get(obj, "retry_max", "", "duration"),
        max_queue=_get(obj, "max_queue", "", "int"),
        dead_letter_file=_get(obj, "dead_letter_file", "", "string"),
        offline_after=_get(obj, "offline_after", "", "int"),
        emit_initial=_get(obj, "emit_initial", "", "bool"))
    for i, d in enumerate(_list(obj, "devices", "")):
        p = "devices[%d]." % i
        _fields(d, ("name", "address", "unit_id", "timeout", "points"), p, "Go value of type config.Device")
        dev = Device(name=_get(d, "name", p, "string"), address=_get(d, "address", p, "string"),
                     unit_id=_get(d, "unit_id", p, "int"), timeout=_get(d, "timeout", p, "duration"))
        for j, q in enumerate(_list(d, "points", p)):
            pp = "%spoints[%d]." % (p, j)
            _fields(q, ("name", "table", "address", "type", "word_order", "scale", "deadband"), pp,
                    "Go value of type config.Point")
            dev.points.append(Point(
                name=_get(q, "name", pp, "string"), table=_get(q, "table", pp, "string"),
                address=_get(q, "address", pp, "int"), type=_get(q, "type", pp, "string"),
                word_order=_get(q, "word_order", pp, "string"), scale=_get(q, "scale", pp, "float"),
                deadband=_get(q, "deadband", pp, "float")))
        c.devices.append(dev)
    _defaults(c)
    _check(c)
    return c


def load(path):
    """Read and check a config file."""
    if not path:
        raise ConfigError("config: -config FILE is required")
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise ConfigError("config: open %s: %s" % (path, e.strerror or e))
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError("config: invalid JSON: file is not UTF-8")
    return parse(text)


def _defaults(c):
    c.poll_interval = c.poll_interval or SEC
    c.request_timeout = c.request_timeout or 5 * SEC
    c.retry_base = c.retry_base or 200 * MS
    c.retry_max = c.retry_max or 10 * SEC
    c.max_attempts = c.max_attempts or 5
    c.max_queue = c.max_queue or 10000
    c.offline_after = c.offline_after or 3
    for d in c.devices:
        d.timeout = d.timeout or 2 * SEC
        for p in d.points:
            p.scale = p.scale or 1.0
            p.word_order = p.word_order or "big"


def _split_host_port(addr):
    """Same checks as Go net.SplitHostPort. Returns None when valid, else the reason."""
    if addr.startswith("["):
        end = addr.find("]")
        if end < 0:
            return "missing ']' in address"
        if end + 1 == len(addr):
            return "missing port in address"
        if addr[end + 1] != ":":
            return "missing port in address"
        if ":" in addr[end + 2:]:
            return "too many colons in address"
        return None
    i = addr.rfind(":")
    if i < 0:
        return "missing port in address"
    if ":" in addr[:i]:
        return "too many colons in address"
    if "[" in addr or "]" in addr:
        return "unexpected '[' or ']' in address"
    return None


def _check_name(s):
    if s == "":
        raise ValueError("is required")
    if any(ch in s for ch in "/ \t\r\n"):
        raise ValueError('%s must not contain "/" or spaces' % quote(s))


def _check(c):
    try:
        _check_config(c)
    except ValueError as e:
        raise ConfigError("config: %s" % e)


def _check_config(c):
    try:
        u = urlsplit(c.intake_url)
        ok = u.scheme in ("http", "https") and u.netloc != ""
    except ValueError:
        ok = False
    if not ok:
        raise ValueError("intake_url %s must be an http or https URL" % quote(c.intake_url))
    for name in ("poll_interval", "request_timeout", "retry_base", "retry_max"):
        if getattr(c, name) < 0:
            raise ValueError("%s must be positive" % name)
    if c.retry_max < c.retry_base:
        raise ValueError("retry_max must be >= retry_base")
    if c.max_attempts < 1 or c.max_queue < 1 or c.offline_after < 1:
        raise ValueError("max_attempts, max_queue and offline_after must be >= 1")
    if c.dead_letter_file == "":
        raise ValueError("dead_letter_file is required")
    if not c.devices:
        raise ValueError("devices: at least one device is required")
    names = set()
    for i, d in enumerate(c.devices):
        at = "devices[%d]" % i
        try:
            _check_name(d.name)
        except ValueError as e:
            raise ValueError("%s.name: %s" % (at, e))
        if d.name in names:
            raise ValueError("%s.name: %s is used twice" % (at, quote(d.name)))
        names.add(d.name)
        why = _split_host_port(d.address)
        if why:
            raise ValueError("%s.address: address %s: %s" % (at, d.address, why))
        if d.unit_id < 0 or d.unit_id > 255:
            raise ValueError("%s.unit_id must be 0..255" % at)
        if d.timeout < 0:
            raise ValueError("%s.timeout must be positive" % at)
        _check_points(at, d.points)


def _check_points(at, pts):
    if not pts:
        raise ValueError("%s.points: at least one point is required" % at)
    names = set()
    for j, p in enumerate(pts):
        pat = "%s.points[%d]" % (at, j)
        try:
            _check_name(p.name)
        except ValueError as e:
            raise ValueError("%s.name: %s" % (pat, e))
        if p.name == "device":
            raise ValueError('%s.name: "device" is reserved for device events' % pat)
        if p.name in names:
            raise ValueError("%s.name: %s is used twice" % (pat, quote(p.name)))
        names.add(p.name)
        if p.table not in TABLES:
            raise ValueError("%s.table: %s is not coil, discrete, holding or input" % (pat, quote(p.table)))
        if p.type not in TYPES:
            raise ValueError("%s.type: %s is not bool, uint16, int16, uint32, int32 or float32"
                             % (pat, quote(p.type)))
        if p.table in ("coil", "discrete") and p.type != "bool":
            raise ValueError("%s.type: table %s needs type bool" % (pat, p.table))
        if p.address < 0 or p.address + p.width > 65536:
            raise ValueError("%s.address: %d is out of range 0..65535" % (pat, p.address))
        if p.word_order not in ("big", "little"):
            raise ValueError("%s.word_order: %s is not big or little" % (pat, quote(p.word_order)))
        if p.deadband < 0:
            raise ValueError("%s.deadband must be >= 0" % pat)
