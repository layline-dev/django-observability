"""ASGI entry point for multi-worker servers, which serve metrics themselves."""

from django.core.asgi import get_asgi_application

application = get_asgi_application()
