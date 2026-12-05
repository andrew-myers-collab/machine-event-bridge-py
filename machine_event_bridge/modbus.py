"""Read-only Modbus TCP client. It sends function codes 01, 02, 03 and 04 only.

The module has no write function, no write constant and no flag to enable one.
"""
import socket
import struct
import threading

__all__ = ["dial", "Client", "ModbusError", "ForbiddenFunctionError"]

FC_READ_COILS = 0x01
FC_READ_DISCRETE_INPUTS = 0x02
FC_READ_HOLDING_REGISTERS = 0x03
FC_READ_INPUT_REGISTERS = 0x04

MBAP_LEN = 7  # MBAP header bytes
MAX_ADU = 260  # max Modbus TCP frame
MAX_BITS = 2000
MAX_REGS = 125

EXCEPTION_NAMES = {
    0x01: "illegal function",
    0x02: "illegal data address",
    0x03: "illegal data value",
    0x04: "server device failure",
    0x05: "acknowledge",
    0x06: "server device busy",
    0x0A: "gateway path unavailable",
    0x0B: "gateway target failed to respond",
}


class ForbiddenFunctionError(Exception):
    """A function code other than 01 to 04."""

    def __init__(self):
        super().__init__("modbus: function code not allowed, this client is read-only")


class ModbusError(Exception):
    """A client error with a stable code.

    MB001 connect or I/O timeout, MB002 exception response (exception holds the code),
    MB003 malformed or mismatched response, MB004 quantity or address out of range.
    """

    def __init__(self, code, msg, exception=0):
        super().__init__("%s %s" % (code, msg))
        self.code = code
        self.msg = msg
        self.exception = exception


class _ShortRead(Exception):
    pass


class _Eof(Exception):
    pass


def exception_name(code):
    return EXCEPTION_NAMES.get(code, "unknown")


def dial(addr, unit_id, timeout_s):
    """Connect to "host:port". The timeout (seconds, 0 = none) applies to connect and each request."""
    host, _, port = addr.rpartition(":")
    host = host.strip("[]")
    try:
        conn = socket.create_connection((host, int(port)), timeout=timeout_s or None)
    except (OSError, ValueError) as e:
        raise ModbusError("MB001", "connect %s: %s" % (addr, e))
    return Client(conn, unit_id, timeout_s)


def _is_bit_function(fc):
    return fc in (FC_READ_COILS, FC_READ_DISCRETE_INPUTS)


def check_range(fc, addr, qty):
    """Apply the quantity and address limits before a request is sent."""
    limit = MAX_BITS if _is_bit_function(fc) else MAX_REGS
    if qty < 1 or qty > limit:
        raise ModbusError("MB004", "quantity %d out of range 1..%d" % (qty, limit))
    if addr < 0 or addr > 0xFFFF or addr + qty > 0x10000:
        raise ModbusError("MB004", "address %d + quantity %d is past 65535" % (addr, qty))


def encode_request(tid, unit, fc, addr, qty):
    """Build the MBAP header and the request PDU."""
    return struct.pack(">HHHBBHH", tid, 0, 6, unit, fc, addr, qty)


def expected_bytes(fc, qty):
    return (qty + 7) // 8 if _is_bit_function(fc) else 2 * qty


def unpack_bits(data, qty):
    """Read qty bits, least significant bit first in each byte."""
    return [bool(data[i // 8] >> (i % 8) & 1) for i in range(qty)]


def unpack_registers(data):
    """Read big-endian 16-bit registers."""
    return list(struct.unpack(">%dH" % (len(data) // 2), data))


class Client:
    """One Modbus TCP connection. It is safe for concurrent use.

    After a malformed response or an I/O error the connection is closed.
    """

    def __init__(self, conn=None, unit=0, timeout_s=0):
        self._lock = threading.Lock()
        self._conn = conn
        self._unit = unit
        self._timeout = timeout_s
        self._tid = 0

    def close(self):
        """Close the connection. It is safe to call more than once."""
        with self._lock:
            self._close_locked()

    def _close_locked(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None

    def read_coils(self, addr, qty):
        return unpack_bits(self._request(FC_READ_COILS, addr, qty), qty)

    def read_discrete_inputs(self, addr, qty):
        return unpack_bits(self._request(FC_READ_DISCRETE_INPUTS, addr, qty), qty)

    def read_holding_registers(self, addr, qty):
        return unpack_registers(self._request(FC_READ_HOLDING_REGISTERS, addr, qty))

    def read_input_registers(self, addr, qty):
        return unpack_registers(self._request(FC_READ_INPUT_REGISTERS, addr, qty))

    def _request(self, fc, addr, qty):
        """Send one read request and return the data bytes of the response."""
        if not FC_READ_COILS <= fc <= FC_READ_INPUT_REGISTERS:
            raise ForbiddenFunctionError()
        check_range(fc, addr, qty)
        with self._lock:
            if self._conn is None:
                raise ModbusError("MB001", "connection is closed")
            self._tid = (self._tid + 1) & 0xFFFF
            tid = self._tid
            if self._timeout > 0:
                self._conn.settimeout(self._timeout)
            try:
                self._conn.sendall(encode_request(tid, self._unit, fc, addr, qty))
                return self._read_response(tid, fc, expected_bytes(fc, qty))
            except ModbusError as e:
                if e.code != "MB002":
                    self._close_locked()
                raise
            except (_ShortRead, _Eof, OSError) as e:
                self._close_locked()
                raise _io_error("write/read", e)

    def _recv(self, n, what):
        buf = b""
        while len(buf) < n:
            try:
                chunk = self._conn.recv(n - len(buf))
            except socket.timeout:
                raise ModbusError("MB001", "%s: i/o timeout" % what)
            if not chunk:
                raise (_ShortRead() if buf else _Eof())
            buf += chunk
        return buf

    def _read_response(self, tid, fc, want):
        try:
            hdr = self._recv(MBAP_LEN, "read header")
            length = struct.unpack(">H", hdr[4:6])[0]
            if length < 3 or length > MAX_ADU - 6:
                raise ModbusError("MB003", "length field %d out of range" % length)
            pdu = self._recv(length - 1, "read PDU")
        except (_ShortRead, _Eof) as e:
            raise _io_error("read", e)
        got = struct.unpack(">H", hdr[0:2])[0]
        if got != tid:
            raise ModbusError("MB003", "transaction ID %d, want %d" % (got, tid))
        proto = struct.unpack(">H", hdr[2:4])[0]
        if proto != 0:
            raise ModbusError("MB003", "protocol ID %d, want 0" % proto)
        if hdr[6] != self._unit:
            raise ModbusError("MB003", "unit ID %d, want %d" % (hdr[6], self._unit))
        if pdu[0] == fc | 0x80:
            if len(pdu) != 2:
                raise ModbusError("MB003", "exception response has %d bytes, want 2" % len(pdu))
            code = pdu[1]
            raise ModbusError("MB002", "exception 0x%02X %s" % (code, exception_name(code)), code)
        if pdu[0] != fc:
            raise ModbusError("MB003", "function code 0x%02X, want 0x%02X" % (pdu[0], fc))
        if len(pdu) < 2 or pdu[1] != want or len(pdu) != 2 + want:
            raise ModbusError("MB003", "byte count does not match, want %d data bytes" % want)
        return pdu[2:]


def _io_error(op, err):
    """A frame cut short is MB003. All other I/O errors are MB001."""
    if isinstance(err, _ShortRead):
        return ModbusError("MB003", "short read: unexpected EOF")
    if isinstance(err, _Eof):
        return ModbusError("MB001", "%s: EOF" % op)
    return ModbusError("MB001", "%s: %s" % (op, err))
