"""A simulated Modbus TCP device for tests and the demo.

It answers function codes 01 to 04 and counts any write request it receives.
"""
import socket
import struct
import threading
import time

SIZE = 1000  # entries in each table


class Device:
    """A simulated Modbus TCP server on 127.0.0.1."""

    def __init__(self):
        self._lock = threading.Lock()
        self.coils = [False] * SIZE
        self.discrete = [False] * SIZE
        self.holding = [0] * SIZE
        self.input = [0] * SIZE
        self._write_attempts = 0
        self._drop_next = 0
        self._delay = 0.0
        self._exception_next = 0
        self._garble = 0
        self._conns = set()
        self._closed = False
        self._ln = socket.socket()
        self._ln.bind(("127.0.0.1", 0))
        self._ln.listen(8)
        self._ln.settimeout(0.1)
        self._threads = [threading.Thread(target=self._accept, daemon=True)]
        self._threads[0].start()

    @property
    def addr(self):
        host, port = self._ln.getsockname()
        return "%s:%d" % (host, port)

    def close(self):
        """Stop the listener and all connections."""
        with self._lock:
            self._closed = True
            conns = list(self._conns)
        for c in conns:
            try:
                c.close()
            except OSError:
                pass
        for t in list(self._threads):
            t.join()
        self._ln.close()

    # Test hooks.

    def set_holding(self, addr, v):
        with self._lock:
            self.holding[addr] = v

    def set_input(self, addr, v):
        with self._lock:
            self.input[addr] = v

    def set_coil(self, addr, v):
        with self._lock:
            self.coils[addr] = v

    def set_discrete(self, addr, v):
        with self._lock:
            self.discrete[addr] = v

    def drop_next(self, n):
        """Close the connection on the next n requests, with no answer."""
        with self._lock:
            self._drop_next = n

    def delay(self, seconds):
        """Wait before each answer. delay(0) turns it off."""
        with self._lock:
            self._delay = seconds

    def exception_next(self, code):
        """Answer the next request with this exception code."""
        with self._lock:
            self._exception_next = code

    def garble(self, n):
        """Send a wrong transaction ID on the next n answers."""
        with self._lock:
            self._garble = n

    def write_attempts(self):
        """Requests with function code 05, 06, 15, 16, 22 or 23."""
        with self._lock:
            return self._write_attempts

    def _accept(self):
        while not self._closed:
            try:
                conn, _ = self._ln.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with self._lock:
                if self._closed:
                    conn.close()
                    return
                self._conns.add(conn)
                t = threading.Thread(target=self._serve, args=(conn,), daemon=True)
                self._threads.append(t)
            t.start()

    def _recv(self, conn, n):
        buf = b""
        while len(buf) < n:
            try:
                chunk = conn.recv(n - len(buf))
            except socket.timeout:
                if self._closed:
                    return None
                continue
            except OSError:
                return None
            if not chunk:
                return None
            buf += chunk
        return buf

    def _serve(self, conn):
        conn.settimeout(0.2)
        try:
            while True:
                hdr = self._recv(conn, 7)
                if hdr is None:
                    return
                length = struct.unpack(">H", hdr[4:6])[0]
                if length < 2 or length > 254:
                    return
                req = self._recv(conn, length - 1)
                if req is None:
                    return
                pdu, drop, delay, garble = self._handle(req)
                if drop:
                    return
                if delay > 0:
                    time.sleep(delay)
                tid = struct.unpack(">H", hdr[0:2])[0]
                if garble:
                    tid = (tid + 1) & 0xFFFF
                out = struct.pack(">HHHB", tid, 0, 1 + len(pdu), hdr[6]) + pdu
                try:
                    conn.sendall(out)
                except OSError:
                    return
        finally:
            with self._lock:
                self._conns.discard(conn)
            conn.close()

    def _handle(self, req):
        with self._lock:
            fc = req[0]
            if fc in (5, 6, 15, 16, 22, 23):
                self._write_attempts += 1
            if self._drop_next > 0:
                self._drop_next -= 1
                return b"", True, 0.0, False
            delay = self._delay
            garble = False
            if self._garble > 0:
                self._garble -= 1
                garble = True
            if self._exception_next:
                code, self._exception_next = self._exception_next, 0
                return _exception(fc, code), False, delay, garble
            return self._read(req), False, delay, garble

    def _read(self, req):
        """Answer FC01 to FC04. Any other code gets exception 0x01."""
        fc = req[0]
        if fc < 1 or fc > 4:
            return _exception(fc, 0x01)
        if len(req) != 5:
            return _exception(fc, 0x03)
        addr, qty = struct.unpack(">HH", req[1:5])
        limit = 2000 if fc <= 2 else 125
        if qty < 1 or qty > limit:
            return _exception(fc, 0x03)
        if addr + qty > SIZE:
            return _exception(fc, 0x02)
        if fc <= 2:
            bits = self.coils if fc == 1 else self.discrete
            n = (qty + 7) // 8
            data = bytearray(n)
            for i in range(qty):
                if bits[addr + i]:
                    data[i // 8] |= 1 << (i % 8)
            return bytes([fc, n]) + bytes(data)
        regs = self.holding if fc == 3 else self.input
        return bytes([fc, 2 * qty]) + struct.pack(">%dH" % qty, *regs[addr:addr + qty])


def _exception(fc, code):
    return bytes([fc | 0x80, code])
