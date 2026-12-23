import logging
from collections.abc import Callable
from typing import Any

import structlog

from app.core.logging import configure_logging

ReadLogs = Callable[[], list[dict[str, Any]]]


def test_stdlib_loggers_are_json_and_carry_the_request_id(read_logs: ReadLogs) -> None:
    configure_logging("INFO")
    with structlog.contextvars.bound_contextvars(request_id="abc"):
        logging.getLogger("uvicorn.error").info("started on port %d", 8000)

    [line] = read_logs()
    assert line["event"] == "started on port 8000"
    assert line["level"] == "info"
    assert line["logger"] == "uvicorn.error"
    assert line["request_id"] == "abc"
    assert "timestamp" in line


def test_level_is_respected(read_logs: ReadLogs) -> None:
    configure_logging("WARNING")
    structlog.stdlib.get_logger("app").info("hidden")
    structlog.stdlib.get_logger("app").warning("shown")
    assert [line["event"] for line in read_logs()] == ["shown"]


def test_tracebacks_do_not_include_local_variables(read_logs: ReadLogs) -> None:
    configure_logging("INFO")

    def fail() -> None:
        api_key = "-".join(["sk", "local", "secret"])
        raise RuntimeError(f"failed with a key of length {len(api_key)}")

    try:
        fail()
    except RuntimeError:
        structlog.stdlib.get_logger("app").exception("boom")

    [line] = read_logs()
    assert "RuntimeError: failed with a key" in line["exception"]
    assert "sk-local-secret" not in str(line)
