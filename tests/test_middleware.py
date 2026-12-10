import asyncio
import logging

import pytest
from asgiref.sync import iscoroutinefunction
from django.core.handlers.wsgi import WSGIHandler
from django.http import HttpResponse

from layline_observability import middleware
from layline_observability._ratelimit import RateLimitedLog
from tests import handlers, samples
from tests.project import views

HANDLERS = pytest.mark.parametrize("call", [handlers.wsgi, handlers.asgi])


@HANDLERS
@pytest.mark.parametrize(
    ("method", "label"),
    [
        ("GET", "GET"),
        ("HEAD", "HEAD"),
        ("POST", "POST"),
        ("PUT", "PUT"),
        ("PATCH", "PATCH"),
        ("DELETE", "DELETE"),
        ("OPTIONS", "OTHER"),
        ("PURGE", "OTHER"),
        ("get", "GET"),
    ],
)
def test_method_is_normalized(call, method, label):
    changes = samples.http_changes(lambda: call(method, "/ok/"))

    assert changes == {
        samples.requests(label, "200", "ok"): 1,
        samples.duration(label): 1,
    }


@HANDLERS
@pytest.mark.parametrize(
    ("path", "status", "view"),
    [
        ("/ok/", "200", "ok"),
        ("/async-ok/", "200", "async-ok"),
        ("/redirect/", "302", "redirect"),
        ("/forbidden/", "403", "unmatched"),
        ("/no-such-page/", "404", "unmatched"),
        ("/not-found/", "404", "not-found"),
        ("/boom/", "500", "boom"),
        ("/async-boom/", "500", "async-boom"),
    ],
)
def test_one_count_and_one_duration_with_the_real_status(call, path, status, view):
    changes = samples.http_changes(lambda: call("GET", path))

    assert changes == {
        samples.requests("GET", status, view): 1,
        samples.duration("GET"): 1,
    }


@HANDLERS
@pytest.mark.parametrize("path", ["/boom/", "/async-boom/"])
def test_escaped_exception_is_counted_as_500_and_still_raised(call, path, settings):
    settings.DEBUG_PROPAGATE_EXCEPTIONS = True

    def request():
        with pytest.raises(RuntimeError, match="view failed"):
            call("GET", path)

    assert samples.http_changes(request) == {
        samples.requests("GET", "500", path.strip("/")): 1,
        samples.duration("GET"): 1,
    }


@HANDLERS
@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/stream/", b"one two three"),
        ("/async-stream/", b"one two three"),
        ("/sse/", b"data: hello\n\n"),
    ],
)
# Django warns when a handler has to adapt an iterator of the other kind.
@pytest.mark.filterwarnings("ignore:StreamingHttpResponse must consume")
def test_streaming_response_is_counted_but_not_timed(call, path, body):
    replies = []

    changes = samples.http_changes(lambda: replies.append(call("GET", path)))

    view = path.strip("/")
    assert changes == {
        samples.requests("GET", "200", view): 1,
        samples.streaming(view): 1,
    }
    assert replies[0].body == body


def test_streaming_body_is_not_consumed_by_the_middleware(rf):
    views.CountingIterator.pulled = 0

    response = WSGIHandler().get_response(rf.get("/stream/"))

    assert views.CountingIterator.pulled == 0
    assert b"".join(response) == b"one two three"


def test_cancelled_request_is_not_counted():
    changes = samples.http_changes(handlers.asgi_disconnect_during_slow_view)

    assert changes == {}


@pytest.fixture
def broken_recording(monkeypatch):
    def fail(*labels):
        raise ValueError("recording failed")

    monkeypatch.setattr(middleware._requests, "labels", fail)
    fresh_log = RateLimitedLog(logging.getLogger("layline_observability"), interval=60)
    monkeypatch.setattr(middleware, "_recording_failures", fresh_log)


@HANDLERS
def test_recording_failure_does_not_replace_the_response(call, broken_recording):
    assert call("GET", "/ok/") == handlers.Reply(200, b"ok")


@HANDLERS
@pytest.mark.parametrize("path", ["/boom/", "/async-boom/"])
def test_recording_failure_does_not_replace_the_exception(
    call, path, broken_recording, settings
):
    settings.DEBUG_PROPAGATE_EXCEPTIONS = True

    with pytest.raises(RuntimeError, match="view failed"):
        call("GET", path)


def test_recording_failure_is_logged_once_per_minute(broken_recording, caplog):
    for _ in range(3):
        handlers.wsgi("GET", "/ok/")

    failures = [r for r in caplog.records if r.name == "layline_observability"]
    assert len(failures) == 1
    assert failures[0].levelname == "ERROR"
    assert failures[0].exc_info[0] is ValueError


def test_async_middleware_is_called_like_a_coroutine_function(rf):
    async def get_response(request):
        return HttpResponse("ok")

    instance = middleware.MetricsMiddleware(get_response)

    assert iscoroutinefunction(instance)
    assert asyncio.run(instance(rf.get("/ok/"))).status_code == 200
