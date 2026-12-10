"""A middleware that answers before the view, to test short circuits."""

from collections.abc import Callable
from typing import Any

from asgiref.sync import iscoroutinefunction
from django.http import HttpRequest, HttpResponseForbidden
from django.utils.decorators import sync_and_async_middleware

FORBIDDEN_PATH = "/forbidden/"


@sync_and_async_middleware
def block_forbidden_path(get_response: Callable[[HttpRequest], Any]) -> Callable:
    if iscoroutinefunction(get_response):

        async def async_middleware(request: HttpRequest) -> Any:
            if request.path == FORBIDDEN_PATH:
                return HttpResponseForbidden()
            return await get_response(request)

        return async_middleware

    def middleware(request: HttpRequest) -> Any:
        if request.path == FORBIDDEN_PATH:
            return HttpResponseForbidden()
        return get_response(request)

    return middleware
