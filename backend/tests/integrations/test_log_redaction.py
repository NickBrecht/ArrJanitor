"""Nothing secret reaches the container output or the log file, tracebacks included; the setup token only the former."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

import pytest

from arrjanitor import logging_setup
from arrjanitor.logging_setup import MASK, JsonFormatter, RedactingFormatter, configure, redact

S = "s3cr3tValue0123"


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch):
    """The root logger without handlers; everything is put back afterwards."""
    r = logging.getLogger()
    before, level = r.handlers[:], r.level
    r.handlers[:] = []
    yield r
    for h in r.handlers:
        h.close()
    r.handlers[:] = before
    r.setLevel(level)


def fail_with_cause() -> None:
    try:
        raise RuntimeError(f"POST http://user:{S}@127.0.0.1:1/x?apikey={S} failed")
    except RuntimeError as exc:
        raise ValueError(f"could not log in with password='{S}'") from exc


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_tracebacks_are_redacted_everywhere(root: logging.Logger, tmp_path: Path, capsys, fmt: str) -> None:
    configure("debug", tmp_path, stdout_format=fmt)
    try:
        fail_with_cause()
    except ValueError:
        logging.getLogger("arrjanitor.x").exception("run failed, token=%s", S, stack_info=True)
    for text in (capsys.readouterr().err, (tmp_path / "arrjanitor.log").read_text()):
        assert "ValueError" in text and "RuntimeError" in text and "fail_with_cause" in text  # still useful
        assert S not in text and MASK in text


def test_setup_token_only_in_the_container_output(root: logging.Logger, tmp_path: Path, capsys) -> None:
    configure("info", tmp_path)
    logging.getLogger("arrjanitor.setup").warning("Setup token: %s (first run)", S, extra={"no_redact": True})
    assert f"Setup token: {S}" in capsys.readouterr().err
    text = (tmp_path / "arrjanitor.log").read_text()
    assert "Setup token: " in text and S not in text


def test_request_logging_of_the_http_library_is_off(root: logging.Logger, capsys) -> None:
    """It would log search terms (queries) at INFO and session cookies (response headers) at DEBUG."""
    configure("debug", None)
    logging.getLogger("httpx").info("HTTP Request: GET http://127.0.0.1/api?query=Some.Title")
    logging.getLogger("httpcore.http11").debug("headers [(b'Set-Cookie', b'SID=%s')]", S)
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "text",
    [
        f"apikey={S}",
        f'{{"apiKey": "{S} with space"}}',
        f"{{'password': '{S}'}}",
        f"('X-Api-Key', '{S}')",
        f"(b'x-plex-token', b'{S}')",
        f"Authorization: Basic {S}",
        f"authorization=Bearer {S}",
        f"Cookie: a=1; SID={S}",
        f"_session_id={S};",
        f"rsskey={S}&x=1",
        f"http://name:{S}@host/x",
        f"[SQL: ...]\n[parameters: ('x', '{S}')]",
        f"https://t.example/{S}{S}/announce",
    ],
)
def test_patterns(text: str) -> None:
    assert S not in redact(text)
    assert redact(redact(text)) == redact(text)


@pytest.mark.parametrize(
    "text", ["Web UI password rejected", "the token is not set", "Deluge 'x': timed out talking to http://h:8112/json"]
)
def test_ordinary_text_is_left_alone(text: str) -> None:
    assert redact(text) == text


def test_json_lines() -> None:
    out = io.StringIO()
    h = logging.StreamHandler(out)
    h.setFormatter(JsonFormatter())
    log = logging.getLogger("arrjanitor.test_json")
    log.addHandler(h)
    log.propagate = False
    try:
        log.warning("two\nlines, ü", extra={"fields": {"client": "x", "n": 3, "url": f"http://a:{S}@h/"}})
        log.error("%d %d", 1)  # wrong number of arguments: the line is not lost
    finally:
        log.removeHandler(h)
        log.propagate = True
    one, two = (json.loads(x) for x in out.getvalue().splitlines())
    assert one["message"] == "two\nlines, ü" and one["level"] == "warning" and one["logger"] == "arrjanitor.test_json"
    assert one["fields"] == {"client": "x", "n": 3, "url": f"http://{MASK}@h/"} and one["time"].endswith("Z")
    assert two["message"] == "%d %d"


def test_formatter_masks_a_traceback_cached_by_another_handler() -> None:
    rec = logging.LogRecord("x", logging.ERROR, "f", 1, "m", None, None)
    rec.exc_text = f"Traceback ...\nValueError: token={S}"
    assert S not in RedactingFormatter("%(message)s").format(rec) and S not in "".join(logging_setup.message_parts(rec))
