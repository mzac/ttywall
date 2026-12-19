import io
import json
import logging

from ttywall import logfmt


def _logger(fmt):
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    if fmt == "json":
        h.setFormatter(logfmt.JsonFormatter())
    lg = logging.Logger("ttywall.test")
    lg.addHandler(h)
    return lg, buf


def test_json_line_fields_and_source():
    lg, buf = _logger("json")
    lg.warning("plugin %s failed: %s (retry in %ds)", "icinga1", "boom", 5, extra={"source": "icinga1"})
    d = json.loads(buf.getvalue())
    assert d["level"] == "WARNING" and d["logger"] == "ttywall.test" and d["source"] == "icinga1"
    assert "boom" in d["message"] and d["time"].endswith("+00:00")


def test_source_from_message_and_none():
    lg, buf = _logger("json")
    lg.error("plugin node1: cannot start: x")
    lg.info("hello")
    a, b = (json.loads(x) for x in buf.getvalue().splitlines())
    assert a["source"] == "node1" and "source" not in b


def test_secrets_redacted_and_traceback_dropped():
    lg, buf = _logger("json")
    try:
        raise ValueError("pw=hunter2")
    except ValueError:
        lg.exception("GET https://user:hunter2@example.com/x?token=abc123 failed")
    d = json.loads(buf.getvalue())
    assert "hunter2" not in buf.getvalue() and "abc123" not in buf.getvalue()
    assert d["exc"] == "ValueError"


def test_multiline_message_stays_one_line():
    lg, buf = _logger("json")
    lg.info("a\nb")
    assert len(buf.getvalue().splitlines()) == 1


def test_setup_text_default_and_json():
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    try:
        root.handlers.clear()
        logfmt.setup("INFO", None)
        assert not isinstance(root.handlers[0].formatter, logfmt.JsonFormatter)
        root.handlers.clear()
        logfmt.setup("INFO", "JSON")
        assert isinstance(root.handlers[0].formatter, logfmt.JsonFormatter)
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])
