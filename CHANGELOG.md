# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - Unreleased

First release.

### Added

- `OBSERVABILITY` setting: one block for service identity (service, optional
  component, environment, release), metrics and error capture, validated in every process when Django loads the app.
- `MetricsMiddleware`: request count by method, status and view; request
  duration by method; streaming response count. Sync and async.
- Queue gauges (depth, oldest age, collector errors) from readers the project
  supplies, read at scrape time with a deadline and never at startup.
- `app_build_info` gauge carrying the release.
- `start_metrics_server()` for single-process servers.
- Gunicorn hooks `when_ready` and `child_exit` for multi-worker servers, with
  the metrics served from the master.
- Optional `errors` extra: starts one `sentry-sdk` 3.x client for any
  Sentry-compatible server, with redaction by key name, value shape and
  secret setting value applied to every event. Events carry `service` and
  `component` tags. Django's tracing-only spans are off by default.
- System checks `E001` to `E006`, `W001` and `W002`.
