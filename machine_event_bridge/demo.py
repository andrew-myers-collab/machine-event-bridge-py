"""The demo: two simulated devices and a fake intake, 12 polls, then a replay.

Everything runs on 127.0.0.1. The intake answers 503 to every third request and 422 to a
bad_point change. Device 01 drops its connection on polls 6 to 8. After poll 12 the intake is
"fixed" and the demo replays the dead-letter file.
"""
import os
import struct
import tempfile
import threading
import time
from pathlib import Path

from . import config, post
from .bridge import new_sender
from .fakeintake import Intake
from .gofmt import duration_str, format_float, round_duration
from .poller import TYPE_CHANGED, TYPE_INITIAL, TYPE_OFFLINE, TYPE_ONLINE, Counter, Poller
from .sim import Device

POLLS = 12
CONFIG_PATH = Path(__file__).resolve().parent.parent / "samples" / "demo_config.json"


def run(out):
    """Run the demo and print the summary to out. Returns the exit code."""
    try:
        cfg = config.load(str(CONFIG_PATH))
    except config.ConfigError as e:
        print(e, file=out)
        return 1
    sims, closers = {}, []
    try:
        for d in cfg.devices:
            s = Device()
            closers.append(s.close)
            d.address = s.addr
            sims[d.name] = s
        return _run(out, cfg, sims, closers)
    finally:
        for c in reversed(closers):
            c()


def _run(out, cfg, sims, closers):
    p1, p2 = sims["DEMO-PRESS-01"], sims["DEMO-PRESS-02"]

    # The bad_point initial event is accepted, so the replay has one line to send.
    intake = Intake()
    closers.append(intake.close)

    def rule(ev, n):
        if ev.get("point") == "bad_point" and ev.get("event_type") == TYPE_CHANGED:
            return 422
        return 503 if n % 3 == 0 else 0
    intake.set_rule(rule)

    tmp = tempfile.TemporaryDirectory(prefix="machine-event-bridge-demo-")
    closers.append(tmp.cleanup)
    dead_file = os.path.join(tmp.name, "dead.jsonl")
    cfg.dead_letter_file = dead_file
    cfg.intake_url = intake.url

    for d in cfg.devices:
        print("== sim device %s at %s, intake %s" % (d.name, d.address, intake.url), file=out)

    # Collect one line per finished event; retries add to the line.
    lock = threading.Lock()
    lines, trail = [], {}

    def on_outcome(o):
        with lock:
            eid = o.event.event_id
            if o.delivered:
                lines.append(_row(o.event, trail.pop(eid, "") + " -> %d" % o.status))
            elif o.dead:
                lines.append(_row(o.event, trail.pop(eid, "") + " -> DEAD %s (%s)"
                                  % (o.last_error, o.dead.replace("_", " "))))
            else:
                trail[eid] = trail.get(eid, "") + " -> %s retry in %s" % (
                    "network error" if o.err is not None else o.status,
                    _ms(o.retry_in))

    sender = new_sender(cfg, on_outcome)
    sender.start()
    seq = Counter()
    pollers = [Poller(d, cfg.offline_after, cfg.emit_initial, seq, sender.enqueue) for d in cfg.devices]
    closers.append(lambda: [p.close() for p in pollers])

    for cycle in range(1, POLLS + 1):
        _script(cycle, p1, p2)
        for p in pollers:
            p.poll()  # a failed poll counts toward the offline event
        if not _wait_idle(sender, 30.0):
            print("== sender did not finish in 30s", file=out)
            sender.stop()
            return 1
        with lock:
            for line in lines:
                print("poll %-2d %s" % (cycle, line), file=out)
            lines.clear()
    sender.stop()

    # The intake is "fixed": it now accepts every event. Replay the dead letters.
    intake.set_rule(None)
    replayed, still, err = post.replay(dead_file, intake.url, cfg.request_timeout / 1e9)
    if err is not None:
        print("== replay error: %s" % err, file=out)
        return 1
    print("== replay: replayed %d, still dead %d" % (replayed, still), file=out)
    st = sender.stats()
    print("== polls %d, events %d, delivered %d, retries %d, dead letters %d"
          % (POLLS, st.events, st.delivered + replayed, st.retries, st.dead), file=out)
    writes = p1.write_attempts() + p2.write_attempts()
    print("== write requests seen by device: %d" % writes, file=out)
    return 1 if writes != 0 or still != 0 else 0


def _script(cycle, p1, p2):
    """Set the device values before each poll."""
    if cycle == 1:
        _set_uint32(p1, 0, 1200)
        p1.set_coil(0, True)
        p1.set_input(10, 215)  # 21.5 C
        _set_uint32(p2, 0, 50)
        _set_float32_little(p2, 0, 6.0)
    elif cycle == 2:
        p1.set_input(10, 221)  # 22.1 C
    elif cycle == 3:
        _set_uint32(p1, 0, 1201)
        p2.set_coil(0, True)
    elif cycle == 4:
        p1.set_holding(4, 1)  # bad_point, the intake rejects it
    elif cycle == 5:
        p1.set_input(10, 223)  # 22.3 C, inside the deadband: no event
        _set_float32_little(p2, 0, 6.5)
    elif cycle == 6:
        p1.drop_next(3)  # polls 6, 7 and 8 fail
        _set_uint32(p2, 0, 51)
    elif cycle == 9:
        _set_uint32(p1, 0, 1210)  # counted while offline
    elif cycle == 10:
        p1.set_coil(0, False)
    elif cycle == 11:
        p1.set_input(10, 227)  # 22.7 C, 0.6 from the last event: slow drift fires
    elif cycle == 12:
        _set_uint32(p2, 0, 52)


def _set_uint32(d, addr, v):
    d.set_holding(addr, v >> 16)
    d.set_holding(addr + 1, v & 0xFFFF)


def _set_float32_little(d, addr, v):
    b = struct.unpack(">I", struct.pack(">f", v))[0]
    d.set_input(addr, b & 0xFFFF)
    d.set_input(addr + 1, b >> 16)


def _wait_idle(sender, limit_s):
    end = time.monotonic() + limit_s
    while sender.pending() > 0:
        if time.monotonic() > end:
            return False
        time.sleep(0.005)
    return True


def _ms(ns):
    """Go Duration.Round(time.Millisecond).String() for small delays."""
    return duration_str(round_duration(ns, 10 ** 6))


def _row(ev, tail):
    if ev.event_type == TYPE_INITIAL:
        what = "%s initial %s" % (ev.point, _value(ev.new))
    elif ev.event_type == TYPE_CHANGED:
        what = "%s %s -> %s" % (ev.point, _value(ev.old), _value(ev.new))
    elif ev.event_type == TYPE_OFFLINE:
        what = "device offline"
    elif ev.event_type == TYPE_ONLINE:
        what = "device online"
    else:
        what = ""
    return "%s %-30s%s" % (ev.device, what, tail)


def _value(v):
    return format_float(v) if isinstance(v, float) else "null"
