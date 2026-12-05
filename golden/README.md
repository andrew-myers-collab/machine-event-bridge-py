# Golden files

The original (`machine-event-bridge`, Go) could not run on the build machine: the computer blocks new
compiled programs, and the original has no committed JSON output. So these golden cases come from
what the original commits: the demo output in its README, the event body example in its README, the
demo config, and the literal values that its tests assert. No expected value is invented.

| File | Case | Source in the original |
|---|---|---|
| `demo_output.txt` | Planted defects: one 422 dead letter, one offline period, retries, replay | demo output in the README (ports and retry delays masked) |
| `decode.json` | Edge cases: signed values, word order, float32, scale rounding, deadband drift | `points_test.go` |
| `plan.json` | Request merge: gap 8 merges, gap 9 splits, 32-bit width | `points_test.go` |
| `backoff.json` | Retry delay with a fixed random value | `post_test.go` |
| `config.json` | Clean config (`config OK`) and three rejected configs | `config_test.go`, demo config |
| `event_body.json` | The JSON event body | README example |

The README example shows `ts` 2026-11-30 for an `event_id` that ends in 1764489600123 (2025-11-30 in UTC).
The original README has this mismatch. The golden test only checks the encoding of the fields.
