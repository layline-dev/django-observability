import logging

from layline_observability import _ratelimit
from layline_observability._ratelimit import RateLimitedLog


def test_one_record_per_interval(monkeypatch, caplog):
    now = 1000.0
    monkeypatch.setattr(_ratelimit, "monotonic", lambda: now)
    log = RateLimitedLog(logging.getLogger("layline_observability"), interval=60)

    log.error("first %s", "a")
    log.error("suppressed")
    now += 59.9
    log.error("suppressed")
    now += 0.1
    log.error("second")

    assert [record.getMessage() for record in caplog.records] == ["first a", "second"]


def test_exception_is_attached_when_asked(caplog):
    log = RateLimitedLog(logging.getLogger("layline_observability"), interval=60)

    try:
        raise ValueError("bad")
    except ValueError:
        log.error("failed", exc_info=True)

    assert caplog.records[0].exc_info[0] is ValueError
