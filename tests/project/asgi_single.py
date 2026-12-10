"""ASGI entry point for a single-process server, which starts the listener."""

from django.core.asgi import get_asgi_application

from layline_observability.metrics import start_metrics_server

application = get_asgi_application()
start_metrics_server()
