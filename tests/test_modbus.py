"""Modbus client tests."""
import inspect
import socket
import threading
import unittest

from machine_event_bridge import modbus
from machine_event_bridge.modbus import ModbusError

from .helpers import Base


class ModbusTests(Base):
    def want_code(self, fn, code):
        with self.assertRaises(ModbusError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code)
        return cm.exception

    def dial(self, addr, timeout=1.0):
        c = modbus.dial(addr, 1, timeout)
        self.addCleanup(c.close)
        return c

    def script_server(self, reply):
        """Accept one connection, read one 12-byte request and write reply(req)."""
        ln = socket.socket()
        ln.bind(("127.0.0.1", 0))
        ln.listen(1)
        self.addCleanup(ln.close)

        def serve():
            try:
                conn, _ = ln.accept()
            except OSError:
                return
            with conn:
                req = b""
                while len(req) < 12:
                    chunk = conn.recv(12 - len(req))
                    if not chunk:
                        return
                    req += chunk
                conn.sendall(reply(req))
        threading.Thread(target=serve, daemon=True).start()
        return "127.0.0.1:%d" % ln.getsockname()[1]

    def test_encode_request_fc03(self):
        got = modbus.encode_request(0x0102, 1, modbus.FC_READ_HOLDING_REGISTERS, 0x0010, 3)
        self.assertEqual(got, bytes([0x01, 0x02, 0, 0, 0, 6, 1, 0x03, 0x00, 0x10, 0x00, 0x03]))

    def test_unpack_bits_fc01_q10(self):
        got = modbus.unpack_bits(bytes([0xCD, 0x01]), 10)
        self.assertEqual(got, [True, False, True, True, False, False, True, True, True, False])
        self.assertEqual(modbus.expected_bytes(modbus.FC_READ_COILS, 10), 2)

    def test_unpack_registers(self):
        self.assertEqual(modbus.unpack_registers(bytes([0, 10, 255, 255, 0x12, 0x34])), [10, 65535, 0x1234])

    def test_quantity_limits(self):
        for fc in (1, 2):
            modbus.check_range(fc, 0, 2000)
            self.want_code(lambda: modbus.check_range(fc, 0, 2001), "MB004")
            self.want_code(lambda: modbus.check_range(fc, 0, 0), "MB004")
        for fc in (3, 4):
            modbus.check_range(fc, 0, 125)
            self.want_code(lambda: modbus.check_range(fc, 0, 126), "MB004")
        # The check runs before send, so a client with no connection still gives MB004.
        self.want_code(lambda: modbus.Client().read_holding_registers(0, 126), "MB004")

    def test_address_overflow(self):
        modbus.check_range(3, 65535, 1)
        self.want_code(lambda: modbus.check_range(3, 65535, 2), "MB004")
        self.want_code(lambda: modbus.check_range(1, 64000, 1537), "MB004")
        self.want_code(lambda: modbus.check_range(3, -1, 1), "MB004")
        self.want_code(lambda: modbus.check_range(3, 65536, 1), "MB004")

    def test_reads_values_from_sim(self):
        d = self.start_sim()
        d.set_holding(2, 77)
        d.set_input(5, 9)
        d.set_coil(3, True)
        d.set_discrete(1, True)
        c = self.dial(d.addr)
        self.assertEqual(c.read_holding_registers(1, 2), [0, 77])
        self.assertEqual(c.read_input_registers(5, 1), [9])
        self.assertEqual(c.read_coils(2, 3), [False, True, False])
        self.assertEqual(c.read_discrete_inputs(0, 2), [False, True])

    def test_exception_02_is_mb002_and_keeps_connection(self):
        d = self.start_sim()
        c = self.dial(d.addr)
        d.exception_next(0x02)
        e = self.want_code(lambda: c.read_holding_registers(0, 1), "MB002")
        self.assertEqual(e.exception, 2)
        self.assertIn("illegal data address", e.msg)
        self.assertEqual(c.read_holding_registers(0, 1), [0])

    def test_address_past_end_of_device_is_mb002(self):
        d = self.start_sim()
        c = self.dial(d.addr)
        self.want_code(lambda: c.read_holding_registers(999, 2), "MB002")

    def test_transaction_id_mismatch_is_mb003_and_closes(self):
        d = self.start_sim()
        c = self.dial(d.addr)
        d.garble(1)
        self.want_code(lambda: c.read_input_registers(0, 2), "MB003")
        self.want_code(lambda: c.read_input_registers(0, 2), "MB001")

    def test_protocol_id_not_zero_is_mb003(self):
        addr = self.script_server(lambda req: bytes([req[0], req[1], 0, 1, 0, 5, 1, 3, 2, 0, 7]))
        c = self.dial(addr)
        self.want_code(lambda: c.read_holding_registers(0, 1), "MB003")

    def test_short_read_is_mb003(self):
        addr = self.script_server(lambda req: bytes([req[0], req[1], 0, 0, 0, 9, 1, 3, 6, 0]))
        c = self.dial(addr)
        self.want_code(lambda: c.read_holding_registers(0, 3), "MB003")

    def test_wrong_byte_count_is_mb003(self):
        addr = self.script_server(lambda req: bytes([req[0], req[1], 0, 0, 0, 5, 1, 3, 2, 0, 7]))
        c = self.dial(addr)
        self.want_code(lambda: c.read_holding_registers(0, 2), "MB003")

    def test_timeout_is_mb001(self):
        d = self.start_sim()
        d.delay(0.5)
        c = self.dial(d.addr, 0.1)
        self.want_code(lambda: c.read_holding_registers(0, 1), "MB001")

    def test_connect_refused_is_mb001(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.want_code(lambda: modbus.dial("127.0.0.1:%d" % port, 1, 0.5), "MB001")

    def test_request_rejects_every_other_function_code(self):
        c = modbus.Client()
        for fc in range(256):
            if 1 <= fc <= 4:
                continue
            with self.assertRaises(modbus.ForbiddenFunctionError):
                c._request(fc, 0, 1)

    def test_no_write_function_exists(self):
        public = {n for n, _ in inspect.getmembers(modbus.Client, inspect.isfunction) if not n.startswith("_")}
        self.assertEqual(public, {"close", "read_coils", "read_discrete_inputs", "read_holding_registers",
                                  "read_input_registers"})
        self.assertEqual(set(modbus.__all__), {"dial", "Client", "ModbusError", "ForbiddenFunctionError"})
        consts = {n for n in dir(modbus) if n.startswith("FC_")}
        self.assertEqual(consts, {"FC_READ_COILS", "FC_READ_DISCRETE_INPUTS", "FC_READ_HOLDING_REGISTERS",
                                  "FC_READ_INPUT_REGISTERS"})


if __name__ == "__main__":
    unittest.main()
