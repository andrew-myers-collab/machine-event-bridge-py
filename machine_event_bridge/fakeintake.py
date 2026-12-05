"""A test HTTP intake: POST /events with a JSON object body and an Idempotency-Key header.

It answers 202 new, 200 duplicate, 400 bad body, 413 too large.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 1 << 20


class Intake:
    """The fake intake server on 127.0.0.1.

    script is a list of answers used in order, for example 202, 503, 422.
    An answer of 200 or 202 means "accept" (200 if the key is a duplicate).
    """

    def __init__(self, *script):
        self._lock = threading.Lock()
        self._script = list(script)
        self._rule = None
        self._seen = set()
        self._accepted = []
        self._requests = 0
        intake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                intake._handle(self)

            def _other(self):
                intake._answer(self, 404 if self.path != "/events" else 405)

            do_GET = do_PUT = do_DELETE = do_HEAD = do_PATCH = _other

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._srv.daemon_threads = True
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self):
        """The event endpoint."""
        return "http://127.0.0.1:%d/events" % self._srv.server_address[1]

    def close(self):
        self._srv.shutdown()
        self._srv.server_close()

    def set_script(self, *codes):
        with self._lock:
            self._script = list(codes)

    def set_rule(self, rule):
        """rule(event, n) picks the answer when the script is empty.
        n counts valid requests from 1. Return 0 to accept. None removes the rule."""
        with self._lock:
            self._rule = rule

    def accepted(self):
        """The unique events that got 202."""
        with self._lock:
            return list(self._accepted)

    def requests(self):
        """Count of valid POST requests."""
        with self._lock:
            return self._requests

    @staticmethod
    def _answer(h, code):
        h.send_response(code)
        h.send_header("Content-Length", "0")
        h.end_headers()

    def _handle(self, h):
        if h.path != "/events":
            self._answer(h, 404)
            return
        try:
            n = int(h.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        body = h.rfile.read(min(n, MAX_BODY + 1))
        if len(body) > MAX_BODY:
            self._answer(h, 413)
            return
        key = h.headers.get("Idempotency-Key") or ""
        try:
            ev = json.loads(body)
        except ValueError:
            ev = None
        if not isinstance(ev, dict) or not key or ev.get("event_id") is None or ev.get("event_type") is None:
            self._answer(h, 400)
            return
        with self._lock:
            self._requests += 1
            code = 0
            if self._script:
                code = self._script.pop(0)
            elif self._rule is not None:
                code = self._rule(ev, self._requests)
            if code not in (0, 200, 202):
                status = code
            elif key in self._seen:
                status = 200
            else:
                self._seen.add(key)
                self._accepted.append(ev)
                status = 202
        self._answer(h, status)
