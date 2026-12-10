# layline-django-observability

Prometheus metrics and Sentry-compatible error capture for Django, configured
from one settings block.

- **Metrics.** One middleware counts and times every request. A queue reader
  you write reports queue depth and age. A build-info gauge says which release
  is running. They are served on a separate port, never through a Django URL.
- **Errors.** If you install the `errors` extra and configure a DSN, error
  events can include request data, stack locals and breadcrumbs. Known secret
  keys, values and patterns are redacted before sending, but a secret in
  free text can still reach your error server. See [Redaction](#redaction).
- **One identity.** Service name, environment and release are declared once
  and used for both.

It is a thin layer over [prometheus-client](https://prometheus.github.io/client_python/)
and [sentry-sdk](https://docs.sentry.io/platforms/python/). It adds no
dashboard, no tracing and no agent.

## What it deliberately does not do

- No `/metrics` URL in your application, so metrics cannot be published by a
  routing mistake.
- No metric labels from request data: no path, user, host or exception class.
- No performance traces, profiles, session tracking or log shipping.
- No database, cache or Celery metrics. Use the exporters built for those.
- It never deletes files and never changes how your server starts workers.

## Compatibility

| | Supported |
|---|---|
| Python | 3.12, 3.13, 3.14 |
| Django | 5.2, 6.0, 6.1 |
| prometheus-client | 0.26 or newer |
| sentry-sdk (the `errors` extra) | 3.x, from 3.0.2 |
| Servers tested | Gunicorn 23.0, 25.1 and 27.0 with sync and Uvicorn workers; Daphne 4.2 |

Every Python and Django pair above is tested on each change, along with the
lowest versions the metadata allows. Linux only: multi-worker metrics rely on
`fork` and `/proc` is used by the tests.

## Install

Install the wheel from [GitHub Releases](https://github.com/layline-dev/django-observability/releases),
not PyPI. Once `v0.1.0` is published, download `SHA256SUMS` from that release
and copy the 64-character digest for `layline_django_observability-0.1.0-py3-none-any.whl`
(not the source archive). Replace `WHEEL_SHA256` in the line below with that
digest and add the line to your app's requirements file:

```text
layline-django-observability @ https://github.com/layline-dev/django-observability/releases/download/v0.1.0/layline_django_observability-0.1.0-py3-none-any.whl#sha256=WHEEL_SHA256
```

For error capture, change the name before ` @ ` to
`layline-django-observability[errors]`; the wheel URL and checksum stay the
same. Install with `python -m pip install -r requirements.txt`. Keep the
version and digest together in source control so pip checks the same wheel
on every build.

## Settings

```python
# settings.py
INSTALLED_APPS = [
    "layline_observability",
    # ...
]

MIDDLEWARE = [
    "layline_observability.middleware.MetricsMiddleware",  # first, and only once
    # ...
]

OBSERVABILITY = {
    "SERVICE": "shop-api",
    "COMPONENT": env("COMPONENT", default=None),
    "ENVIRONMENT": "production",
    "RELEASE": env("RELEASE"),
    "METRICS": {
        "LISTEN": env("METRICS_ADDR", default=None),
        "QUEUES": {"orders": "shop.metrics.read_orders_queue"},
    },
    "ERRORS": {
        "DSN": env("ERRORS_DSN", default=None),
    },
}
```

| Key | Default | Meaning |
|---|---|---|
| `SERVICE` | required | Name of the service. Use the value your Prometheus scrape config sets as the target's service label, so metrics and errors agree. |
| `COMPONENT` | `None` | Which process of the service this is, such as `web` or `worker`. Sent as the `component` tag on error events. The settings file is usually shared, so set it per process from the environment. Use the value of your Prometheus target's component label. |
| `ENVIRONMENT` | required | `production`, `staging` and so on. |
| `RELEASE` | required | What is deployed: an image tag or commit SHA. Empty and `unknown` are refused. |
| `METRICS["LISTEN"]` | `None` | `"host:port"` for the metrics listener, such as `"127.0.0.1:9101"` or `"[::1]:9101"`. `None` starts no listener. |
| `METRICS["ALLOW_NON_LOOPBACK"]` | `False` | Must be `True` to listen on anything but a literal loopback IP. See [Exposure](#exposure). |
| `METRICS["QUEUES"]` | `{}` | Queue name to a reader: a callable or its dotted path. See [Queues](#queues). |
| `METRICS["QUEUE_READ_TIMEOUT"]` | `5.0` | Seconds one scrape waits for all queue readers together. Keep it below your Prometheus `scrape_timeout`. |
| `ERRORS["DSN"]` | `None` | DSN of a Sentry-compatible server. `None` turns error capture off. Needs the `errors` extra. |
| `ERRORS["REDACT_KEYS"]` | `[]` | Extra key names to mask, added to the built-in list. |
| `ERRORS["REDACT_PATTERNS"]` | `[]` | Extra regular expressions to mask, added to the built-in shapes. |
| `ERRORS["SDK_OPTIONS"]` | `{}` | Other `sentry_sdk.init()` options. `dsn`, `release`, `environment`, `before_send` and `transport` belong to this package and are refused here. Django's signal, cache and middleware spans are off because tracing is off; to trace, pass your own `DjangoIntegration` in `integrations`. |

The identity values (`SERVICE`, `COMPONENT`, `ENVIRONMENT`, `RELEASE`) are 1 to
128 printable ASCII characters with no spaces. Unknown keys are refused, so a typo cannot silently disable something.

The block is validated when Django loads the app, in every process: web
server, Celery worker and management command alike. A process with an invalid
block does not start. In particular `RELEASE` must be set wherever Django
starts, including a `collectstatic` step in an image build.

### System checks

`manage.py check` reports the following. The settings problems also stop
startup, with the same ID in the error message.

| ID | Problem |
|---|---|
| `layline_observability.E001` | `OBSERVABILITY` is missing, malformed, has an unknown key, or has an invalid identity value. |
| `layline_observability.E002` | The middleware is listed more than once. |
| `layline_observability.E003` | `LISTEN` is not a loopback IP and `ALLOW_NON_LOOPBACK` is not `True`. |
| `layline_observability.E004` | A DSN is set but sentry-sdk is not installed, or `SDK_OPTIONS` sets a reserved option. |
| `layline_observability.E005` | A queue name is not a simple token, or its reader cannot be imported or called. |
| `layline_observability.E006` | A DSN is set but the middleware is not in `MIDDLEWARE`. |
| `layline_observability.W001` | The middleware is not first in `MIDDLEWARE`. |
| `layline_observability.W002` | django-prometheus middleware is also installed, so requests are measured twice. |

The checks never open a database connection or use the network.

## Serving the metrics

There are two process models. Use the one that matches your server.

### One process (Daphne, or any single-process ASGI or WSGI server)

Start the listener from the module only the web server imports:

```python
# asgi.py
from django.core.asgi import get_asgi_application

from layline_observability.metrics import start_metrics_server

application = get_asgi_application()
start_metrics_server()
```

`manage.py` commands and Celery workers never import `asgi.py`, so they never
open the port. If the port cannot be bound the server does not start.

### Several workers (Gunicorn)

Each worker writes its metrics to files in a shared directory, and the
Gunicorn master serves their sum. Three things are needed.

1. Import the hooks in the Gunicorn configuration file:

   ```python
   # gunicorn.conf.py
   from layline_observability.gunicorn import child_exit, when_ready
   ```

   If your configuration already defines `when_ready` or `child_exit`, call
   these from yours.

2. Make the start script create the directory, empty it, and export its path
   and the settings module, before Gunicorn starts:

   ```sh
   export DJANGO_SETTINGS_MODULE=shop.settings
   export PROMETHEUS_MULTIPROC_DIR=/tmp/shop-metrics
   rm -rf "$PROMETHEUS_MULTIPROC_DIR"
   mkdir -p "$PROMETHEUS_MULTIPROC_DIR"
   exec gunicorn shop.wsgi --config gunicorn.conf.py
   ```

   Under systemd, `RuntimeDirectory=shop-metrics` with
   `Environment=PROMETHEUS_MULTIPROC_DIR=%t/shop-metrics` does the same with
   no script: systemd creates the directory empty on every start.

3. Leave `preload_app` off.

The start script owns the cleanup because
[prometheus-client requires it](https://prometheus.github.io/client_python/multiprocess/):
the variable has to be set before Python starts, and files left from the last
run would be added to the new totals. This package never deletes anything.
Instead `when_ready` refuses to start unless the directory exists and is
completely empty.

**If the start script does not empty the directory, Gunicorn exits before it
starts a worker.** A wrong count that looks right would be worse than a
service that says why it will not start.

Limits in this version:

- `preload_app = True` is refused. A preloaded master can write metric files
  before the check runs, and nothing tells them apart from stale ones.
- Gunicorn's `USR2` binary upgrade is not supported: the new master finds the
  old workers' files and stops, while the old master keeps serving.
- Gunicorn's dirty workers (`dirty_workers`) are not supported together with
  multi-worker metrics.
- The master must be able to import your settings module, and queue readers
  run in the master, where Django's apps are not loaded. See [Queues](#queues).
- The listener is a thread in the master. Workers are forked while it exists,
  which Python 3.12 and newer report as a `DeprecationWarning` when warnings
  are shown. Gunicorn 25.1 and newer already run a thread of their own in the
  master. Each worker closes its inherited copy of the listening socket.

### Exposure

The listener serves plain HTTP with no authentication, as Prometheus
exporters do. It listens on loopback unless told otherwise. Inside a container
you usually need `0.0.0.0` so the port can be published; set
`ALLOW_NON_LOOPBACK` to `True` for that, publish the port to a private address
only, and never route it through your public proxy. A host name, including
`localhost`, also needs the flag, because proving it is loopback would take a
DNS lookup.

## Metrics

| Name | Type | Labels | Meaning |
|---|---|---|---|
| `http_server_requests_total` | counter | `method`, `status`, `view` | Requests answered. Counted once each, including redirects, 404s, responses from other middleware, and streams. |
| `http_server_request_duration_seconds` | histogram | `method` | Time from the middleware receiving a request to having its response. Not observed for streaming responses. |
| `http_server_streaming_responses_total` | counter | `view` | Streaming and server-sent-event responses started. |
| `app_queue_depth` | gauge | `queue` | Items waiting. |
| `app_queue_oldest_age_seconds` | gauge | `queue` | Age of the oldest waiting item. 0 when empty. |
| `app_queue_collector_errors` | gauge | `queue` | 1 if the last read failed or timed out, else 0. |
| `app_build_info` | gauge | `version` | Always 1. `version` is `RELEASE`. |

Label values:

- `method` is `GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE` or `OTHER`.
- `status` is the status code actually returned. It is `500` when an exception
  escapes the whole middleware chain.
- `view` is the URL pattern's name (`namespace:name`), or `unmatched` when no
  view was resolved. Name your URL patterns: an unnamed one is reported by its
  import path.
- Histogram buckets are 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8 and 16 seconds.

Behavior worth knowing:

- A request the client abandons (an ASGI disconnect) is not counted and not
  timed. It is not a server error.
- A streaming response is counted when it starts. The middleware never reads
  the body, so it cannot time it. A response whose content type starts with
  `text/event-stream` is treated as a stream.
- If a queue read fails, only `app_queue_collector_errors` is reported for it.
  No stale or zero depth is invented.
- Recording never changes a response. If it fails, the failure is logged, at
  most once a minute, and the request carries on.

In the single-process model the listener serves prometheus-client's default
registry, so its standard `python_*` and `process_*` metrics appear as well.
In the multi-worker model they do not.

Names, labels and buckets are part of the public API.

### Queues

A queue reader is a function you write that returns a `QueueSnapshot`. It runs
when Prometheus scrapes, on a thread of its own, never at startup.

```python
# shop/metrics.py
from django.db import connection
from django.utils import timezone

from layline_observability.metrics import QueueSnapshot


def read_orders_queue() -> QueueSnapshot:
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT COUNT(*), MIN(created_at) FROM shop_order WHERE status = %s",
                ["waiting"],
            )
            depth, oldest = cursor.fetchone()
    finally:
        connection.close()  # the scrape thread owns this connection
    age = (timezone.now() - oldest).total_seconds() if depth else 0
    return QueueSnapshot(depth=depth, oldest_age_seconds=max(age, 0))
```

Rules for a reader:

- Close what you open. The reader runs outside the request cycle, so Django
  does not close its database connection for you.
- Make it one cheap, indexed query. It runs on every scrape.
- In the single-process model you can use the ORM. Under Gunicorn the reader
  runs in the master, where apps are not loaded: use `django.db.connection`
  as above, or another client, and do not import models.
- Queue names are fixed tokens (letters, digits, `_`, `-`), never IDs.

A reader that hangs costs one scrape `QUEUE_READ_TIMEOUT` seconds, shared by
all queues. Until it returns, later scrapes do not wait for it and do not start
it again: they report the error at once. Each queue has at most one read in
flight.

## Errors

Set `ERRORS["DSN"]` and install the `errors` extra. The package starts the
client when Django loads the app. Do not call `sentry_sdk.init()` yourself.

What is sent: unhandled exceptions in views and Celery tasks, and log records
at `ERROR` and above, with stack traces, local variables, source lines,
breadcrumbs (log lines and SQL queries), the request, and the user. `release`
and `environment` come from the settings block, and every event carries a
`service` tag, and a `component` tag when `COMPONENT` is set.

What is not sent: traces, profiles, sessions, structured logs and SDK
metrics. They do not pass through the redaction below, so they are off. You
can turn one on through `SDK_OPTIONS` at your own risk: it will not be
redacted.

**One client only.** If a client is already active when the app loads, startup
fails with a message telling you to remove your `sentry_sdk.init()` call. A
second client would report everything twice, without redaction. Code that
replaces the client later cannot be stopped, but the middleware notices on the
next request and logs an error, at most once a minute. That is also why error
capture requires the middleware to be installed (E006).

### Redaction

Every event is redacted in the process before it is sent. Three layers apply to
the whole event: exception messages, local variables, breadcrumbs, request
data, tags, extras and contexts.

1. **Key names.** A value stored under a name containing any of these is
   replaced with `[Filtered]`, at any depth: `password`, `passwd`, `secret`,
   `token`, `api_key`, `apikey`, `authorization`, `cookie`, `session`, `csrf`,
   `signature`, `dsn`, `credential`, `private_key`, `encryption_key`,
   `signing_key`. Matching ignores case and treats `-` and `_` alike. The same
   names are recognized inside text, as in `token=abc` or `"password": "abc"`.
   `code` and `state` are masked as request parameters only, for OAuth
   callbacks.
2. **Shapes.** Text that looks like a credential is masked wherever it
   appears, even inside a longer string: `Bearer` and `Basic` values, JSON Web
   Tokens, credentials in URLs (database, cache and broker URLs, DSNs), PEM
   private keys, payment card numbers that pass the Luhn check, AWS access key
   IDs, and Stripe, SendGrid, Notion, Google, Dropbox and `sk-` style API
   keys.
3. **Setting values.** The value of every Django setting whose name contains
   `KEY`, `SECRET`, `TOKEN` or `PASSWORD` is masked wherever it appears,
   including nested values such as `DATABASES["default"]["PASSWORD"]`. Values
   shorter than 8 characters are skipped.

Add your own with `REDACT_KEYS` and `REDACT_PATTERNS`.

In source lines shown with a stack frame, only quoted literals after a
sensitive name, and shapes, are masked, so the code stays readable.

If redaction itself fails, the event is not sent as it was and is not dropped:
a minimal event with only the exception type and a `redaction: failed` tag is
sent, and the failure is logged.

**The limit.** This removes secrets that have a known name, a known shape, or
are the value of a secret setting. A secret with none of those, such as a
password typed into a free-text field or passed as a bare SQL parameter, is
not recognized. Keep your error server's own scrubbing on as a second line.

## Logging

The package logs to the `layline_observability` logger: recording failures,
failed queue reads (the exception class only, never its message), and a
replaced error client. Each is limited to one record a minute.

## Public API

Covered by the deprecation policy:

- The `OBSERVABILITY` setting and its keys.
- `layline_observability.middleware.MetricsMiddleware`
- `layline_observability.metrics.QueueSnapshot`
- `layline_observability.metrics.start_metrics_server`
- `layline_observability.gunicorn.when_ready`
- `layline_observability.gunicorn.child_exit`
- `layline_observability.__version__`
- Metric names, label names, label values and histogram buckets.
- System check IDs.
- The `service` and `component` tags on error events.

Modules whose names start with an underscore are internal and can change in
any release.

### Deprecation policy

The project follows [Semantic Versioning](https://semver.org/). Before 1.0 a
minor release may change the public API. Such a change is announced in the
[changelog](CHANGELOG.md), and where the old behavior can be kept it stays for
one minor release with a `DeprecationWarning`. Metric names and labels are
treated more strictly, because dashboards and alerts depend on them: they
change only with a major version, or a minor version before 1.0, never in a
patch release.

## Overhead

Measured with [`benchmarks/overhead.py`](benchmarks/overhead.py). Run it on
your own hardware before relying on the numbers.

Added time per request, median of five runs of 100,000 requests through
Django's handlers, on Python 3.14, Django 6.1 and sentry-sdk 3.0.2:

| | Added at p50 | Added at p99 |
|---|---|---|
| Metrics, single process | 10 to 18 µs | 2 to 33 µs |
| Metrics, multi-worker files | 15 to 29 µs | 15 to 27 µs |
| Metrics and idle error capture, simple request | 0.2 to 0.4 ms | 0.4 to 1.1 ms |
| Metrics and idle error capture, request with 5 queries and 5 log lines | 0.5 to 0.8 ms | 0.7 to 1.1 ms |

The lower figure in each range is WSGI and the higher is ASGI. Nearly all of
the error-capture cost is sentry-sdk's own per-request work: the same request
with a bare `sentry_sdk.init()` and without this package costs within 0.1 ms
of it. The check that the error client has not been replaced takes about 1 µs.

Under Gunicorn with two workers: no measurable memory for metrics, about
19 MB more per worker with sentry-sdk loaded, and a scrape of 15 series in
about 1 ms.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Released under the
[BSD 3-Clause License](LICENSE).
