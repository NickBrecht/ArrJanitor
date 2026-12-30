# Logging

**Activity** in the app is the complete record of what ArrJanitor did and why. The log is for other tools and for
finding problems. You can also send it to a log server.

## On this machine

ArrJanitor writes to the container output (`docker logs arrjanitor`) and to `/config/logs/arrjanitor.log` (5 files of 5
MB).

| Variable | Default | Meaning |
|---|---|---|
| `ARRJANITOR_LOG_LEVEL` | `info` | `debug`, `info`, `warning` or `error` |
| `ARRJANITOR_LOG_FORMAT` | `text` | `json` writes one JSON object per line to the container output, for tools that collect it there. Every line has `app`, `app_version`, `time`, `level`, `message`; the values of an event are in `fields` |

## Sending events to a log server

**Settings > Logging.** Two standard formats, each over UDP or TCP (TCP also with TLS):

- **GELF**, for example Graylog, or Logstash and Fluentd with a GELF input;
- **syslog** (RFC 5424), for example rsyslog, syslog-ng, Loki through Promtail or Alloy, or a NAS.

With syslog-ng, use a `syslog()` source for TCP, not `network()`: messages are sent with their length in front.

Enter the address and port of the input on your log server, then press the test. It sends one message with a code to
search for. **UDP cannot tell whether anything arrived**, so look on the other side. TCP reports a refused connection.

Example for Graylog: create an input of type *GELF UDP* (System > Inputs), use its port here (12201 by default), press
the test and search for the code.

**It cannot slow down or stop a scan.** Events wait in a list of 10,000; if the server does not answer, the oldest are
dropped and counted, and the dashboard and the local log say so (`log_dropped`). Activity stays complete.

### What is sent

- **Never:** API keys, passwords, passkeys, cookies, announce addresses, your IP address.
- **Torrent names, info hashes and titles only if you switch them on.** Without the switch an event says for example
  "remove keep data, candidate 12: ok"; look up the number in ArrJanitor.
- Your own names for connections and rules, tracker host names, sizes and counts are always sent.

### Fields

Names stay the same within version 2. The most useful ones:

| Field | Example |
|---|---|
| `event` | `action`, `run_finished`, `source_failed`, `tracker_hold_started`, `approval_withdrawn`, `would_remove`, `auth` |
| `result` | `ok`, `failed`, `aborted`, `dry_run` |
| `run_id`, `activity_id`, `candidate_id` | numbers that connect events with each other and with the app |
| `action`, `delete_data`, `bytes_freed` | what was done |
| `client_name`, `tracker_host`, `rule_name`, `reason_codes` | where and why |
| `torrent_name`, `torrent_hash`, `detail` | only with names switched on |

On a log server they have the prefix `aj_`, for example `aj_event`. Useful alerts: `event = action` with `result =
failed`, `event = source_failed`, and `event = auth` with `result = failed`.
