"""Command line: run, probe, replay, check, and demo."""
import signal
import sys
import threading

from . import config, demo, modbus, post
from .bridge import run_bridge, stderr_logger
from .gofmt import format_float
from .points import decode, plan, read

USAGE = """usage:
  bridge run    -config FILE.json
  bridge probe  -config FILE.json -device NAME -point NAME
  bridge replay -config FILE.json
  bridge check  -config FILE.json
  bridge demo"""

COMMANDS = ("run", "probe", "replay", "check", "demo")
FLAGS = ("config", "device", "point")


class _FlagError(Exception):
    pass


def _parse_flags(args):
    """Parse -name value, -name=value and --name value. Stops at the first non-flag argument,
    like the Go flag package."""
    vals = {k: "" for k in FLAGS}
    i = 0
    while i < len(args):
        a = args[i]
        if len(a) < 2 or a[0] != "-" or a == "--":
            break
        name = a.lstrip("-")
        if a.startswith("---") or name.startswith("=") or name == "":
            raise _FlagError("bad flag syntax: %s" % a)
        name, eq, val = name.partition("=")
        if name in ("h", "help"):
            raise _FlagError("help requested")
        if name not in FLAGS:
            raise _FlagError("flag provided but not defined: -%s" % name)
        if not eq:
            i += 1
            if i >= len(args):
                raise _FlagError("flag needs an argument: -%s" % name)
            val = args[i]
        vals[name] = val
        i += 1
    return vals


def main(argv=None, stdout=None, stderr=None):
    argv = sys.argv[1:] if argv is None else argv
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    if not argv or argv[0] not in COMMANDS:
        print(USAGE, file=stderr)
        return 2
    cmd = argv[0]
    if cmd == "demo":
        return demo.run(stdout)
    try:
        flags = _parse_flags(argv[1:])
    except _FlagError as e:
        print(e, file=stderr)
        print("usage: bridge %s -config FILE.json" % cmd, file=stderr)
        return 2
    try:
        cfg = config.load(flags["config"])
    except config.ConfigError as e:
        print(e, file=stderr)
        return 2
    if cmd == "check":
        print("config OK", file=stdout)
        return 0
    if cmd == "probe":
        return _probe(cfg, flags["device"], flags["point"], stdout, stderr)
    if cmd == "replay":
        return _replay(cfg, stdout, stderr)
    return _run(cfg)


def _probe(cfg, device, point, stdout, stderr):
    for d in cfg.devices:
        if d.name != device:
            continue
        for p in d.points:
            if p.name != point:
                continue
            try:
                c = modbus.dial(d.address, d.unit_id, d.timeout / 1e9)
            except modbus.ModbusError as e:
                print(e, file=stderr)
                return 1
            try:
                raw = read(c, plan([p]))[p.name]
            except modbus.ModbusError as e:
                print(e, file=stderr)
                return 1
            finally:
                c.close()
            print("%s raw=[%s] value=%s" % (p.name, " ".join(map(str, raw)), format_float(decode(p, raw))),
                  file=stdout)
            return 0
        print("config: device %s has no point %s" % (config.quote(device), config.quote(point)), file=stderr)
        return 2
    print("config: no device %s" % config.quote(device), file=stderr)
    return 2


def _replay(cfg, stdout, stderr):
    n, m, err = post.replay(cfg.dead_letter_file, cfg.intake_url, cfg.request_timeout / 1e9)
    print("replayed %d, still dead %d" % (n, m), file=stdout)
    if err is not None:
        print("replay: %s" % err, file=stderr)
        return 1
    return 1 if m > 0 else 0


def _run(cfg):
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    return run_bridge(cfg, stop, stderr_logger())
