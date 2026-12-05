"""Decode register values, detect changes and plan merged read requests."""
import math
import struct
from dataclasses import dataclass, field

MAX_GAP = 8  # largest gap (registers or bits) that still merges two points into one request
TABLE_ORDER = ("coil", "discrete", "holding", "input")


def _join(p, raw):
    """Make one 32-bit value from two registers in the point word order."""
    hi, lo = raw[0], raw[1]
    if p.word_order == "little":
        hi, lo = lo, hi
    return hi << 16 | lo


def decode(p, raw):
    """Turn raw words into a value: raw x scale, rounded to 12 significant digits."""
    t = p.type
    if t == "bool":
        v = 1.0 if raw[0] else 0.0
    elif t == "uint16":
        v = float(raw[0])
    elif t == "int16":
        v = float(struct.unpack(">h", struct.pack(">H", raw[0]))[0])
    elif t == "uint32":
        v = float(_join(p, raw))
    elif t == "int32":
        v = float(struct.unpack(">i", struct.pack(">I", _join(p, raw)))[0])
    else:  # float32
        v = struct.unpack(">f", struct.pack(">I", _join(p, raw)))[0]
    if p.scale not in (0, 1):
        v = float("%.12g" % (v * p.scale))
    return v


def changed(p, last, v):
    """True when v must produce an event. NaN equals NaN; NaN to number is a change."""
    ln, vn = math.isnan(last), math.isnan(v)
    if ln or vn:
        return ln != vn
    if p.deadband > 0:
        return abs(v - last) >= p.deadband
    return v != last


@dataclass
class Request:
    """One merged read."""
    table: str
    start: int
    qty: int
    points: list = field(default_factory=list)


def plan(pts):
    """Group points by table, sort by address, merge neighbors when the gap is MAX_GAP or less
    and the merged span stays within the quantity limit."""
    out = []
    for table in TABLE_ORDER:
        group = sorted((p for p in pts if p.table == table), key=lambda p: p.address)
        limit = 2000 if table in ("coil", "discrete") else 125
        cur = None
        for p in group:
            end = p.address + p.width
            if cur is not None:
                span = max(end, cur.start + cur.qty) - cur.start
                if p.address - (cur.start + cur.qty) <= MAX_GAP and span <= limit:
                    cur.qty = span
                    cur.points.append(p)
                    continue
            cur = Request(table, p.address, p.width, [p])
            out.append(cur)
    return out


def read(client, reqs):
    """Run all requests and return the raw words of each point by name.
    One failed request fails the whole read."""
    raws = {}
    for r in reqs:
        if r.table in ("coil", "discrete"):
            fn = client.read_coils if r.table == "coil" else client.read_discrete_inputs
            bits = fn(r.start, r.qty)
            for p in r.points:
                raws[p.name] = [1 if bits[p.address - r.start] else 0]
        else:
            fn = client.read_holding_registers if r.table == "holding" else client.read_input_registers
            regs = fn(r.start, r.qty)
            for p in r.points:
                off = p.address - r.start
                raws[p.name] = list(regs[off:off + p.width])
    return raws
