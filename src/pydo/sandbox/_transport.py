# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""How the sync sandbox SDK calls the generated operations.

Hand-written; preserved across ``make generate``.
"""

import json
from typing import Any, Optional
from urllib.parse import quote

from azure.core.exceptions import AzureError, HttpResponseError, ServiceResponseError
from azure.core.rest import HttpRequest

from ._exec import stalled_error
from .errors import (
    TRANSPORT_ERRORS,
    transport_error,
    build_error,
    is_no_content,
    to_sandbox_error,
    unwrap,
    with_response,
)


#: Statuses on a non-JSON answer that the retry policy may try again. A gateway
#: sends these as HTML pages while the API behind it is briefly unavailable.
GATEWAY_RETRY_STATUSES = frozenset([408, 429, 500, 502, 503, 504])


class RetryableGatewayError(AzureError):
    """Carries a typed error for a non-JSON answer the retry policy may retry.

    The hook runs inside the retry policy, which retries only an ``AzureError``,
    and only for an idempotent method (never ``POST``). :func:`call` raises the
    typed ``error`` when no retry is left.
    """

    def __init__(self, error: Any) -> None:
        super().__init__(str(error))
        self.error = error


def guard_response(pipeline_response: Any) -> None:
    """``raw_response_hook``: every sandbox endpoint answers JSON.

    Any other content type means something else replied (a gateway's HTML 404 or
    502 page, a route that is not deployed). The generated operation would fail
    on it with a bare JSON decode error that hides the status, so raise the usual
    typed error with the status and the start of the body instead. A status in
    :data:`GATEWAY_RETRY_STATUSES` is raised so the retry policy can retry it.
    """
    response = pipeline_response.http_response
    ctype = (response.headers.get("Content-Type") or "").lower()
    if response.status_code == 204 or not ctype or "json" in ctype:
        return
    try:
        body = " ".join(response.text().split())[:200]
    except Exception:  # pylint: disable=broad-except
        body = ""
    message = "unexpected %s response (HTTP %d)" % (
        ctype.split(";")[0],
        response.status_code,
    )
    error = build_error(
        response.status_code,
        None,
        message + (": " + body if body else ""),
        response.headers,
    )
    if response.status_code in GATEWAY_RETRY_STATUSES:
        raise RetryableGatewayError(error)
    raise error


def call(operation: Any, *args: Any, **kwargs: Any) -> Any:
    """Runs a generated operation and raises a typed error for any failure."""
    try:
        return unwrap(
            operation(
                *args,
                cls=with_response,
                raw_response_hook=guard_response,
                **kwargs,
            )
        )
    except RetryableGatewayError as err:
        raise err.error from None
    except HttpResponseError as err:
        if is_no_content(err):
            return None
        raise to_sandbox_error(err) from err
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err


def open_stream(client: Any, sandbox_id: str, pid: int) -> Any:
    """Opens the attach stream and returns the streaming HTTP response.

    The request is built by the generated request builder and sent through the
    client's own pipeline with ``stream=True``.
    """
    # pylint: disable=protected-access,import-outside-toplevel
    from pydo.operations._operations import build_sandboxes_get_commands_stream_request

    request = build_sandboxes_get_commands_stream_request(
        sandbox_id=sandbox_id, pid=pid, headers={"Accept": "application/json"}
    )
    request.url = client._client.format_url(request.url)
    try:
        return client._client._pipeline.run(request, stream=True).http_response
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err


#: Seconds the stream may stay silent past the command's own ``timeout_seconds``
#: before the client gives up on it. The server is expected to end the stream at
#: the timeout; if it does not, this stops the call from hanging.
EXEC_TIMEOUT_GRACE = 15


def exec_read_timeout(body: Any) -> Any:
    """The per-read timeout for an exec with a ``timeout_seconds``, else ``None``."""
    seconds = body.get("timeout_seconds") if isinstance(body, dict) else None
    return int(seconds) + EXEC_TIMEOUT_GRACE if seconds else None


def open_exec(client: Any, sandbox_id: str, body: Any) -> Any:
    """Opens the exec stream and returns the streaming HTTP response.

    The request is built by the generated request builder and sent through the
    client's own pipeline with ``stream=True``: the generated operation would
    buffer the whole body.
    """
    # pylint: disable=protected-access,import-outside-toplevel
    from pydo.operations._operations import build_sandboxes_create_exec_request

    request = build_sandboxes_create_exec_request(
        sandbox_id=sandbox_id,
        json=body,
        content_type="application/json",
        headers={"Accept": "application/json"},
    )
    request.url = client._client.format_url(request.url)
    options = {}
    read_timeout = exec_read_timeout(body)
    if read_timeout:
        options["read_timeout"] = read_timeout
    try:
        return client._client._pipeline.run(
            request, stream=True, **options
        ).http_response
    except TRANSPORT_ERRORS as err:
        if read_timeout and isinstance(err, ServiceResponseError):
            raise stalled_error() from err  # no answer within the command timeout
        raise transport_error(err) from err


def _exec_path(sandbox_id: str, *parts: str) -> str:
    """``/v2/sandboxes/{id}/exec`` plus optional ``/{exec_id}/{action}`` segments."""
    path = "/v2/sandboxes/%s/exec" % quote(sandbox_id, safe="")
    for part in parts:
        path += "/" + quote(part, safe="")
    return path


def open_exec_attach(client: Any, sandbox_id: str, exec_id: str) -> Any:
    """Opens an attach stream for a keep_alive exec and returns the HTTP response.

    Hand-written until the OpenAPI list/attach/kill routes are generated.
    """
    # pylint: disable=protected-access
    request = HttpRequest(
        method="GET",
        url=_exec_path(sandbox_id, exec_id, "stream"),
        headers={"Accept": "application/json"},
    )
    request.url = client._client.format_url(request.url)
    try:
        return client._client._pipeline.run(request, stream=True).http_response
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err


def _json_or_none(response: Any) -> Any:
    try:
        return response.json()
    except Exception:  # pylint: disable=broad-except
        return None


def request_json(
    client: Any,
    method: str,
    url: str,
    body: Optional[Any] = None,
) -> Any:
    """Sends a JSON request through the client's pipeline and returns the body."""
    # pylint: disable=protected-access
    headers = {"Accept": "application/json"}
    kwargs: Any = {"headers": headers}
    if body is not None:
        headers["Content-Type"] = "application/json"
        kwargs["json"] = body
    request = HttpRequest(method=method, url=url, **kwargs)
    request.url = client._client.format_url(request.url)
    try:
        response = client._client._pipeline.run(request).http_response
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err
    if response.status_code >= 400:
        raise build_error(
            response.status_code, _json_or_none(response), None, response.headers
        )
    if response.status_code == 204:
        return None
    return _json_or_none(response)


def list_execs(client: Any, sandbox_id: str) -> Any:
    """``GET /v2/sandboxes/{id}/exec`` — lists keep_alive exec sessions."""
    return request_json(client, "GET", _exec_path(sandbox_id))


def kill_exec(client: Any, sandbox_id: str, exec_id: str) -> Any:
    """``POST /v2/sandboxes/{id}/exec/{exec_id}/kill``."""
    return request_json(client, "POST", _exec_path(sandbox_id, exec_id, "kill"))


def write_direct(
    client: Any,
    sandbox_id: str,
    path: str,
    source: Any,
    digest: str,
    is_archive: bool,
) -> None:
    """POST raw bytes to ``/v2/sandboxes/{id}/files/write``."""
    # pylint: disable=protected-access,too-many-arguments
    request = HttpRequest(
        method="POST",
        url=f"/v2/sandboxes/{quote(sandbox_id, safe='')}/files/write",
        params={"path": quote(path, safe=""), "is_archive": str(is_archive).lower()},
        headers={
            "Accept": "application/json",
            "Content-Type": "application/octet-stream",
            "Content-Length": str(source.size),
            "X-Content-Sha256": digest,
        },
        content=source.body(),
    )
    request.url = client.format_url(request.url)
    try:
        response = client._pipeline.run(request, retry_status=0).http_response
    except HttpResponseError as err:
        raise to_sandbox_error(err) from err
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err
    if response.status_code >= 400:
        raise response_error(response.status_code, response.read(), response.headers)


def read_direct(client: Any, sandbox_id: str, path: str, as_archive: bool) -> bytes:
    """GET raw bytes from ``/v2/sandboxes/{id}/files/read``."""
    # pylint: disable=protected-access
    request = HttpRequest(
        method="GET",
        url=f"/v2/sandboxes/{quote(sandbox_id, safe='')}/files/read",
        params={"path": quote(path, safe=""), "as_archive": str(as_archive).lower()},
        headers={"Accept": "application/octet-stream"},
    )
    request.url = client.format_url(request.url)
    try:
        response = client._pipeline.run(request, retry_status=0).http_response
    except HttpResponseError as err:
        raise to_sandbox_error(err) from err
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err
    body = response.read()
    if response.status_code >= 400:
        raise response_error(response.status_code, body, response.headers)
    return body


def keep_response(pipeline_response: Any, _deserialized: Any, _headers: Any) -> Any:
    """``cls`` callback for a binary operation: returns the status and raw response."""
    response = pipeline_response.http_response
    return response.status_code, response


def response_error(status: int, body: bytes, headers: Any) -> Any:
    """Builds the typed error for a binary operation's error response."""
    try:
        parsed = json.loads(body)
    except ValueError:
        parsed = None
    return build_error(status, parsed, None, headers)


def download(operation: Any, *args: Any, **kwargs: Any) -> bytes:
    """Runs a generated binary download and returns its whole body.

    The pipeline does not retry by status here (``retry_status=0``): the files
    facade retries a ``503`` itself, so it is not retried twice.
    """
    try:
        status, response = operation(*args, cls=keep_response, retry_status=0, **kwargs)
        body = response.read()
    except HttpResponseError as err:
        raise to_sandbox_error(err) from err
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err
    if status >= 400:
        raise response_error(status, body, response.headers)
    return body
