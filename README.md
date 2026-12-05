# machine-event-bridge-py

[![ci](https://github.com/andrew-myers-collab/machine-event-bridge-py/actions/workflows/ci.yml/badge.svg)](https://github.com/andrew-myers-collab/machine-event-bridge-py/actions/workflows/ci.yml)

## Problem

Many machines show their state only as Modbus TCP registers. Downstream systems want events such as "count changed" or "machine went offline", not raw polls. This bridge polls Modbus TCP registers with a read-only client written on the Python standard library. It turns value changes into JSON events and posts them to an HTTP intake. Failed deliveries retry with backoff and then go to a dead-letter file that you can replay. This project is a Python port of `machine-event-bridge` (Go). It keeps the same rules, rule codes, rounding, event format and exit codes, so a reader can compare the two implementations.

## Quick start (Python 3.12 or later, standard library only)

```sh
python -m machine_event_bridge demo                                   # sim devices + fake intake, 12 polls, replay
python -m machine_event_bridge check -config samples/demo_config.json # validate a config
python -m unittest discover -s tests -t .                             # 86 tests
```

Commands of the bridge:

| Command | What it does | Exit codes |
|---|---|---|
| `run -config FILE.json` | Polls until SIGINT or SIGTERM. Logs one line per event and per delivery outcome to stderr. | 0 clean stop, 2 config error |
| `probe -config FILE.json -device NAME -point NAME` | Reads one point once. Prints `NAME raw=[...] value=<v>`. | 0, 1 Modbus error, 2 config error |
| `replay -config FILE.json` | Posts each dead-letter line again. Removes delivered lines. Prints `replayed N, still dead M`. | 0 if M = 0, else 1 |
| `check -config FILE.json` | Validates the config only. | 0 or 2 |
| `demo` | Runs the demo on 127.0.0.1 and prints a summary. | 0 when no write request reached a device and no dead letter is left, else 1 |

No command or a wrong command prints the usage text and exits 2. Options accept `-config FILE`, `--config FILE` and `-config=FILE`.

## Config

Unknown fields are an error. Durations are Go duration strings (`"1s"`, `"200ms"`). See `samples/demo_config.json`.

| Field | Default | Meaning |
|---|---|---|
| `intake_url` | required | HTTP or HTTPS URL of the intake |
| `poll_interval` | `1s` | Time between polls of each device |
| `request_timeout` | `5s` | HTTP timeout per delivery attempt |
| `max_attempts` | 5 | Attempts before an event goes to the dead-letter file |
| `retry_base`, `retry_max` | `200ms`, `10s` | Backoff base and cap |
| `max_queue` | 10000 | In-memory queue size; a full queue sends new events to the dead-letter file |
| `dead_letter_file` | required | JSONL file |
| `offline_after` | 3 | Failed polls in a row before `machine.device.offline` |
| `emit_initial` | false | Send `machine.point.initial` on the first good read of each point |
| `devices[].name`, `address`, `unit_id`, `timeout` | timeout `2s` | Device name, `host:port`, Modbus unit ID 0..255 |
| `points[].name` | required | Point name (no `/`, no spaces, not `device`) |
| `points[].table` | required | `coil` (FC01), `discrete` (FC02), `holding` (FC03), `input` (FC04) |
| `points[].address` | 0 | Zero-based PDU address. Data model register 40001 is holding address 0 |
| `points[].type` | required | `bool`, `uint16`, `int16`, `uint32`, `int32`, `float32`. Coils and discrete inputs need `bool` |
| `points[].word_order` | `big` | `big` (high word first) or `little`, for 32-bit types |
| `points[].scale` | 1 | Value = raw x scale |
| `points[].deadband` | 0 | Minimum change from the last sent value that produces an event |

## Function codes used, and why no write codes exist

The client in `machine_event_bridge/modbus.py` sends only FC01 Read Coils, FC02 Read Discrete Inputs, FC03 Read Holding Registers and FC04 Read Input Registers. A bridge that only observes a machine must not be able to change it. So the module has no write function, no write constant and no flag to enable one. The private `_request` method raises `ForbiddenFunctionError` for every other code. A test checks the public names of the module and of the `Client` class against this set: `dial`, `Client`, `ModbusError`, `ForbiddenFunctionError`, `close`, `read_coils`, `read_discrete_inputs`, `read_holding_registers`, `read_input_registers`. The simulated device counts any write request (FC05, 06, 15, 16, 22, 23). The tests and the demo check that the count is 0. One negative control test sends raw FC06 bytes and sees the count go to 1.

Client errors:

| Code | Meaning |
|---|---|
| MB001 | Connect or I/O timeout, or the connection closed |
| MB002 | Exception response (code 0x01 to 0x0B, with its name) |
| MB003 | Malformed or mismatched response (transaction ID, protocol ID, unit ID, function code, byte count, short read). The connection closes. |
| MB004 | Quantity or address out of range, checked before send |

## Event types and body

`machine.point.initial`, `machine.point.changed`, `machine.device.offline`, `machine.device.online`.

```json
{"event_id": "DEMO-PRESS-01/temperature_c/1764489600123", "event_type": "machine.point.changed",
 "device": "DEMO-PRESS-01", "point": "temperature_c", "old": 21.5, "new": 22.1, "raw": [221],
 "ts": "2026-11-30T08:00:00.123Z", "seq": 42}
```

`event_id` is `<device>/<point or "device">/<poll time, Unix ms>`. It is built once, so retries and replay send the same ID. The poll time is kept strictly increasing per device, so two polls in the same millisecond do not share an ID. `seq` counts events per bridge process. `old` is absent on initial and device events. A NaN or infinite value is sent as absent, because JSON has no value for it. Whole numbers print without a decimal point (`1201`, not `1201.0`), as in the original.

## Intake contract

`POST <intake_url>` with a JSON object body and the header `Idempotency-Key` (equal to `event_id`). The body also carries `event_id` and `event_type`; the relay routes on `event_type`. Answers: 202 new, 200 duplicate (both mean delivered), 400 bad body, 413 too large, 503 shutting down. `machine_event_bridge/fakeintake.py` follows this contract and dedups by `Idempotency-Key`.

## Retry and dead letter

- One sender thread, FIFO, with an in-memory queue bounded by `max_queue`.
- 2xx is delivered. 408, 429, 5xx and network errors retry. Other 4xx go to the dead-letter file at once.
- Delay = min(retry_max, retry_base x 2^(attempt-1)), with equal jitter: half fixed, half random. The random source is injectable, so tests are exact.
- Dead-letter reasons: `not_retryable`, `max_attempts`, `queue_full`, `shutdown`. On shutdown, queued events go to the dead-letter file.
- Each dead-letter write appends one line and calls `fsync`:

```json
{"event": {...}, "attempts": 3, "last_error": "HTTP 503", "reason": "max_attempts", "dead_at": "2026-11-30T08:00:05Z"}
```

- `replay` posts each line once. Delivered lines are removed by a write to a temp file, `fsync` and rename. The other lines stay unchanged.

## Sample output

Real output of `python -m machine_event_bridge demo` (ports and retry delays change per run):

```
== sim device DEMO-PRESS-01 at 127.0.0.1:64526, intake http://127.0.0.1:64528/events
== sim device DEMO-PRESS-02 at 127.0.0.1:64527, intake http://127.0.0.1:64528/events
poll 1  DEMO-PRESS-01 cycle_count initial 1200       -> 202
poll 1  DEMO-PRESS-01 bad_point initial 0            -> 202
poll 1  DEMO-PRESS-01 running initial 1              -> 503 retry in 118ms -> 202
poll 1  DEMO-PRESS-01 temperature_c initial 21.5     -> 202
poll 1  DEMO-PRESS-02 cycle_count initial 50         -> 503 retry in 143ms -> 202
poll 1  DEMO-PRESS-02 running initial 0              -> 202
poll 1  DEMO-PRESS-02 pressure_bar initial 6         -> 503 retry in 118ms -> 202
poll 2  DEMO-PRESS-01 temperature_c 21.5 -> 22.1     -> 202
poll 3  DEMO-PRESS-01 cycle_count 1200 -> 1201       -> 503 retry in 150ms -> 202
poll 3  DEMO-PRESS-02 running 0 -> 1                 -> 202
poll 4  DEMO-PRESS-01 bad_point 0 -> 1               -> DEAD HTTP 422 (not retryable)
poll 5  DEMO-PRESS-02 pressure_bar 6 -> 6.5          -> 202
poll 6  DEMO-PRESS-02 cycle_count 50 -> 51           -> 202
poll 8  DEMO-PRESS-01 device offline                 -> 503 retry in 169ms -> 202
poll 9  DEMO-PRESS-01 device online                  -> 202
poll 9  DEMO-PRESS-01 cycle_count 1201 -> 1210       -> 503 retry in 198ms -> 202
poll 10 DEMO-PRESS-01 running 1 -> 0                 -> 202
poll 11 DEMO-PRESS-01 temperature_c 22.1 -> 22.7     -> 503 retry in 149ms -> 202
poll 12 DEMO-PRESS-02 cycle_count 51 -> 52           -> 202
== replay: replayed 1, still dead 0
== polls 12, events 19, delivered 19, retries 7, dead letters 1
== write requests seen by device: 0
```

The demo starts two simulated devices and the fake intake on 127.0.0.1. The intake answers 503 to every third request and 422 to a `bad_point` change. Device 01 drops its connection on polls 6 to 8. After poll 12 the intake is "fixed" and the demo replays the dead-letter file. The demo exits 0 when no write request reached a device and no dead letter is left. Apart from ports and retry delays, the lines equal the demo output in the README of the original; `golden/demo_output.txt` holds that text and a test compares it.

## Design notes

- Standard library only: `socket`, `struct`, `threading`, `http.client`, `http.server`, `json`, `unittest`. No third-party package.
- Layout: `machine_event_bridge/` with `modbus.py` (client), `sim.py` (simulated device), `points.py` (decode, change detection, request plan), `poller.py`, `post.py` (sender, retry, dead letter, replay), `config.py`, `fakeintake.py`, `bridge.py` (the long-running `run`), `demo.py`, `cli.py`, and `gofmt.py` (see below).
- Request plan: per device, points are grouped by table and sorted by address. Neighbors merge into one request when the gap is 8 registers (or bits) or fewer and the span stays within 125 registers or 2000 bits. 32-bit types use 2 registers. One failed request fails the whole device poll.
- Change rule: with deadband 0, any difference fires. With deadband > 0, an event fires when |new - last sent| >= deadband, so slow drift still fires. NaN equals NaN; NaN to number and number to NaN are changes.
- A scaled value is rounded to 12 significant digits, so 221 x 0.1 prints as 22.1.
- Concurrency: one thread per device poller, one sender thread, one lock per poller. Durations are integer nanoseconds, so the retry delay is exact, as in the original.
- `gofmt.py` prints floats, durations and JSON as Go does (for example `1e+06`, `7.5ms`, `1201` for a whole number). The probe line, the demo lines, the log lines and the event body then equal the original.
- After any read error the poller closes the connection and dials again on the next poll.

## Differences from the original

- Language: Python threads replace goroutines. There is no equivalent of `go test -race`.
- The demo is the command `demo` of the same program, not a second program (`cmd/demo`). It reads `samples/demo_config.json` from the repository folder; the original embeds that file in the binary. Run it from a checkout of this repository.
- Not ported: the test that parses the Go source with `go/parser` to list exported identifiers. A test with `inspect` checks the public names of the Python module instead.
- Config errors: the rule and the order of checks are the same. The text of a JSON syntax error or of a type error comes from this port, not from Go. The field names of the config are matched exactly; Go also accepts a different letter case.
- Error text of network and socket errors comes from Python. The codes MB001 to MB004 are the same.
- HTTP redirects are not followed by the sender.
- `replay` writes each event again with the same field order and number format, so the spacing of a line that another tool wrote can change. Lines that the bridge wrote are posted unchanged.
- The sender does not cancel an HTTP request that is in progress when the bridge stops. It waits for the request to end or time out (`request_timeout`), then writes the event to the dead-letter file.
- Golden files come from the output that the original commits (README demo output, README event example, demo config, values in its tests), because the Go program cannot run on the build machine. See `golden/README.md`.

## Limits

- No persistence across restart other than the dead-letter file.
- PDU addresses only; no 1-based data model addresses in the config.
- One sender; one slow intake slows all devices' deliveries.
- No Modbus RTU, serial, TLS, OPC UA, metrics endpoint or config reload.
- Do not run `replay` while `run` writes the same dead-letter file.
- This is a portfolio example. It is not a certified product and has no safety rating. The `run` command was tested with simulated devices only, not with real machines.

## References

- Modbus Application Protocol Specification V1.1b3 (function codes 01 to 04, quantity limits, exception codes, bit and register encoding).
- Modbus Messaging on TCP/IP Implementation Guide V1.0b (MBAP header, ADU size).
- RFC 9110 HTTP Semantics (status code classes).

All data is synthetic. Device names such as `DEMO-PRESS-01` and all values are made up.

## License

MIT. See [LICENSE](LICENSE).
