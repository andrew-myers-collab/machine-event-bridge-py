"""The long-running bridge: one poller thread per device and one sender."""
import sys
import threading
import time

from . import post
from .poller import Counter, Poller


def make_logger(stream):
    """A logger with the Go log.LstdFlags format: "2006/01/02 15:04:05 text"."""
    lock = threading.Lock()

    def log(text):
        with lock:
            stream.write("%s %s\n" % (time.strftime("%Y/%m/%d %H:%M:%S"), text))
            stream.flush()
    return log


def new_sender(cfg, on_outcome=None):
    return post.Sender(cfg.intake_url, cfg.max_attempts, cfg.retry_base, cfg.retry_max, cfg.max_queue,
                       post.DeadLetter(cfg.dead_letter_file), timeout_s=cfg.request_timeout / 1e9,
                       on_outcome=on_outcome)


def run_bridge(cfg, stop, log):
    """Poll until the stop event is set. Returns 0 after a clean stop."""
    sender = new_sender(cfg, lambda o: log(str(o)))
    sender.start()
    seq = Counter()
    pollers, threads = [], []
    for d in cfg.devices:
        def emit(ev):
            log("event %s %s" % (ev.event_type, ev.event_id))
            sender.enqueue(ev)
        p = Poller(d, cfg.offline_after, cfg.emit_initial, seq, emit)
        pollers.append(p)
        t = threading.Thread(target=p.run, args=(stop, cfg.poll_interval / 1e9, log), daemon=True)
        threads.append(t)
        t.start()
    log("bridge started: %d devices, intake %s" % (len(cfg.devices), cfg.intake_url))
    stop.wait()
    for t in threads:
        t.join()
    for p in pollers:
        p.close()
    # The sender stops after the pollers.
    sender.stop()
    st = sender.stats()
    log("bridge stopped: events %d, delivered %d, retries %d, dead letters %d"
        % (st.events, st.delivered, st.retries, st.dead))
    return 0


def stderr_logger():
    return make_logger(sys.stderr)
