"""SPEC 11.1: which events exist, what they hold, and that a log server is never noticed."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import pytest

from arrjanitor.contracts.events import PRIVATE_FIELDS, PUBLIC_FIELDS, EventName, LogLevel
from arrjanitor.services import events, log_target

from .conftest import Harness
from .movies import old
from .test_advance import movies
from .test_real_engine import rh  # noqa: F401 - fixture

TARGET = {"enabled": True, "protocol": "gelf_udp", "host": "127.0.0.1", "port": 12201}


@pytest.fixture(autouse=True)
def _quiet():  # noqa: ANN202
    yield
    events.remote.use(None, None)
    log_target.startup_error = None


def on(h: Harness, **kw):  # noqa: ANN003, ANN201
    r = h.patch("/api/v1/logging", {**TARGET, **kw})
    assert r.status_code == 200, r.text
    return h.world.sinks[-1]


def test_a_removal_from_scan_to_confirmation_without_names(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 2, seeded=20)
    sink = on(rh, min_level="debug")
    rh.scan()
    m.verb(old(0), "approve")
    names = {e.event for e in sink.events}
    assert {EventName.RUN_STARTED, EventName.RUN_FINISHED, EventName.USER_DECISION, EventName.ACTION} <= names
    act = next(e for e in sink.events if e.event is EventName.ACTION)
    assert act.level is LogLevel.INFO and act.fields["action"] == "remove_with_data" and act.fields["result"] == "ok"
    assert act.fields["run_id"] and act.fields["activity_id"] == m.audit("action")[0]["id"]
    assert act.fields["candidate_id"] == m.cand(old(0))["id"]
    text = json.dumps([[e.message, dict(e.fields)] for e in sink.events], default=str)
    assert "Movie" not in text and old(0) not in text and "reasons_text" not in text
    assert all(set(e.fields) <= PUBLIC_FIELDS for e in sink.events)
    full = on(rh, include_names=True)
    assert sink.closed
    m.verb(old(1), "approve")
    act = next(e for e in full.events if e.event is EventName.ACTION)
    assert act.fields["torrent_name"] == "Movie.1.old" and act.fields["torrent_hash"] == old(1)
    assert all(set(e.fields) <= PUBLIC_FIELDS | PRIVATE_FIELDS for e in full.events)


def test_level_and_failed_removals(rh: Harness) -> None:  # noqa: F811
    from arrjanitor.contracts.errors import IntegrationError

    m = movies(rh, 1, seeded=20)
    sink = on(rh, min_level="error")
    m.client.fail_on = {old(0): IntegrationError("no", service="deluge")}
    m.verb(old(0), "approve")
    assert [e.event for e in sink.events] == [EventName.ACTION]


def test_nothing_is_told_that_was_rolled_back(rh: Harness) -> None:  # noqa: F811
    from arrjanitor.services.audit import audit

    sink = on(rh)
    with rh.client.app.state.sessionmaker() as db:
        audit(db, actor="x", event="config_changed", result="ok", message="never", commit=False)
        db.flush()
        db.rollback()
        db.commit()
        assert sink.events == []
        audit(db, actor="x", event="config_changed", result="ok", message="yes", commit=False)
        assert sink.events == []
        db.commit()
    assert [e.event for e in sink.events] == [EventName.CONFIG_CHANGED]


def test_a_broken_sink_does_not_stop_a_removal(rh: Harness, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    m = movies(rh, 1, seeded=20)
    sink = on(rh)

    def broken(event) -> None:  # noqa: ANN001
        raise RuntimeError("boom")

    monkeypatch.setattr(sink, "submit", broken)
    m.verb(old(0), "approve")
    assert m.calls == [("remove", old(0), True)]


def test_ordinary_lines_keep_their_text_at_home(rh: Harness) -> None:  # noqa: F811
    sink = on(rh)
    log = logging.getLogger("arrjanitor.somewhere")
    log.warning("The torrent %s is odd", "Secret.Movie")
    log.info("not sent")
    log.warning("Setup token: abc", extra={"no_redact": True})
    (e,) = sink.events
    assert e.event is EventName.LOG and e.message == "warning in arrjanitor.somewhere" and "detail" not in e.fields


def test_settings_page(rh: Harness) -> None:  # noqa: F811
    r = rh.client.get("/api/v1/logging").json()
    assert r["remote"]["enabled"] is False and r["status"] is None and r["local_format"] == "text"
    for bad in ({"enabled": True}, {"host": "http://x"}, {"host": "169.254.169.254"}, {"host": "a", "tls": True}):
        assert rh.patch("/api/v1/logging", bad).status_code == 422, bad
    assert rh.client.get("/api/v1/logging").json()["remote"]["host"] == ""
    rh.world.sink_error = "connection refused"
    on(rh, protocol="gelf_tcp")
    r = rh.client.get("/api/v1/logging").json()
    assert r["status"]["last_error"] == "connection refused"
    assert rh.client.get("/api/v1/dashboard").json()["log_error"] == "connection refused"
    out = rh.post("/api/v1/logging/test", {}).json()
    assert out == {"ok": False, "code": None, "message": "connection refused"}
    rh.world.sink_error = None
    for protocol, word in (("syslog_udp", "does not confirm"), ("syslog_tcp", "accepted")):
        out = rh.post("/api/v1/logging/test", {"protocol": protocol}).json()
        e = rh.world.sinks[-1].events[0]
        assert out["ok"] and out["code"] in out["message"] and out["code"] in e.message and word in out["message"]
        assert e.fields["test_code"] == out["code"]
    assert rh.patch("/api/v1/logging", {"enabled": False}).json()["status"] is None


def test_a_target_that_cannot_start_is_reported(rh: Harness, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    def no(cfg):  # noqa: ANN001, ANN202
        raise OSError("no route")

    monkeypatch.setattr(rh.client.app.state.integrations, "make_log_sink", no)
    r = rh.patch("/api/v1/logging", TARGET)
    assert r.status_code == 200 and r.json()["status"]["last_error"]
    assert rh.client.get("/api/v1/dashboard").json()["log_error"]


def test_sources_read_and_failed(rh: Harness) -> None:  # noqa: F811
    from arrjanitor.contracts.errors import ServiceUnreachableError

    m = movies(rh)
    sink = on(rh, min_level="debug")
    rh.scan()
    read = [e for e in sink.events if e.event is EventName.SOURCE_READ]
    assert [(e.fields["source_kind"], e.fields["source_name"], e.level) for e in read] == [
        ("arr", "tv", LogLevel.DEBUG),
        ("client", "deluge", LogLevel.DEBUG),
    ]
    assert read[1].fields["count"] == 2 and read[1].fields["duration_ms"] >= 0
    rh.world.arr_fail[m.iid] = ServiceUnreachableError("cannot connect to http://10.1.2.3:8989")
    rh.scan()
    (e,) = [e for e in sink.events if e.event is EventName.SOURCE_FAILED]
    assert e.level is LogLevel.WARNING and e.fields["source_name"] == "tv" and "10.1.2.3" not in str(e)


def test_dropped_events_are_told_locally_and_rarely(rh: Harness, caplog: pytest.LogCaptureFixture) -> None:  # noqa: F811
    from arrjanitor.contracts.events import LogSinkStatus

    sink, lost, now = on(rh), [0], [0.0]
    sink.status = lambda: LogSinkStatus(0, 0, lost[0], None, None, None)
    caplog.set_level(logging.INFO, logger=events.LOGGER)

    def told() -> list[str]:
        events.remote.note_dropped(lambda: now[0])
        return [r.fields["event"] for r in caplog.records if getattr(r, "fields", {}).get("event") == "log_dropped"]

    assert told() == []
    lost[0] = 3
    assert len(told()) == 1
    lost[0] = 9
    now[0] = 60
    assert len(told()) == 1
    now[0] = 601
    assert len(told()) == 2 and "6 log event(s)" in caplog.records[-1].getMessage()
    assert not [e for e in sink.events if e.event is EventName.LOG_DROPPED]


ROOT = Path(__file__).parents[3]


def test_every_event_in_the_catalogue_is_emitted_and_documented_names_exist() -> None:
    """A name that nothing sends is an alert that never fires."""
    src = ROOT / "backend" / "src" / "arrjanitor"
    code = "\n".join(p.read_text() for d in ("services", "api/routes", ".") for p in sorted((src / d).glob("*.py")))
    sent = {e for e in EventName if re.search(rf"EventName\.{e.name}\b", code)}
    sent |= {e for e in EventName if re.search(rf"(event=|note\(){chr(34)}{e.value}{chr(34)}", code)}
    assert set(EventName) - sent == set()
    page = (ROOT / "docs" / "user" / "logging.md").read_text()
    row = next(x for x in page.splitlines() if x.startswith("| `event` |"))
    named = set(re.findall(r"`(\w+)`", row)) - {"event"} | set(re.findall(r"event\s*=\s*(\w+)", page))
    assert named and named <= {e.value for e in EventName}
    fields = {
        f
        for x in page.splitlines()
        if re.match(r"\| `\w+`.* \|", x)
        for f in re.findall(r"`([a-z_]+)`", x.split("|")[1])
    }
    assert fields - {"event"} <= PUBLIC_FIELDS | PRIVATE_FIELDS


def test_json_lines_carry_app_and_version() -> None:
    from arrjanitor import DISPLAY_VERSION
    from arrjanitor.logging_setup import JsonFormatter

    record = logging.LogRecord("x", logging.INFO, "f", 1, "hello", (), None)
    out = json.loads(JsonFormatter().format(record))
    assert (out["app"], out["app_version"], out["message"]) == ("arrjanitor", DISPLAY_VERSION, "hello")


def test_unknown_fields_are_a_bug() -> None:
    with pytest.raises(ValueError, match="unknown log fields"):
        events.emit(EventName.LOG, LogLevel.INFO, "x", password="y")
    with pytest.raises(TypeError):
        events.emit(EventName.LOG)  # type: ignore[call-arg]


def test_every_activity_event_has_a_log_event() -> None:
    from arrjanitor.api.schemas import AuditEvent

    assert {e.value for e in AuditEvent} <= {e.value for e in EventName}
