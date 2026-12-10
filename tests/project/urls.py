from django.urls import path

from tests.project import views

urlpatterns = [
    path("ok/", views.ok, name="ok"),
    path("async-ok/", views.async_ok, name="async-ok"),
    path("redirect/", views.redirect, name="redirect"),
    path("not-found/", views.not_found, name="not-found"),
    path("boom/", views.boom, name="boom"),
    path("async-boom/", views.async_boom, name="async-boom"),
    path("pid/", views.pid, name="pid"),
    path("slow/", views.slow, name="slow"),
    path("stream/", views.stream, name="stream"),
    path("async-stream/", views.async_stream, name="async-stream"),
    path("leak/", views.leak, name="leak"),
    path("sse/", views.server_sent_events, name="sse"),
]
