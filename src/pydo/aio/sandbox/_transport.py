# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""How the async sandbox SDK calls the generated operations.

Hand-written; preserved across ``make generate``.
"""

from typing import Any, Optional

from azure.core.exceptions import HttpResponseError, ServiceResponseError
from azure.core.rest import HttpRequest

from pydo.sandbox._exec import stalled_error
from pydo.sandbox._transport import (
    RetryableGatewayError,
    _exec_path,
    _json_or_none,
    exec_read_timeout,
    guard_response,
    keep_response,
    response_error,
)
from pydo.sandbox.errors import (
    TRANSPORT_ERRORS,
    build_error,
    transport_error,
    is_no_content,
    to_sandbox_error,
    unwrap,
    with_response,
)


async def call(operation: Any, *args: Any, **kwargs: Any) -> Any:
    """Runs a generated operation and raises a typed error for any failure."""
    try:
        return unwrap(
            await operation(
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


async def open_stream(client: Any, sandbox_id: str, pid: int) -> Any:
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
        return (await client._client._pipeline.run(request, stream=True)).http_response
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err


async def open_exec(client: Any, sandbox_id: str, body: Any) -> Any:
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
        return (
            await client._client._pipeline.run(request, stream=True, **options)
        ).http_response
    except TRANSPORT_ERRORS as err:
        if read_timeout and isinstance(err, ServiceResponseError):
            raise stalled_error() from err  # no answer within the command timeout
        raise transport_error(err) from err


async def open_exec_attach(client: Any, sandbox_id: str, exec_id: str) -> Any:
    """Opens an attach stream for an exec and returns the HTTP response.

    Hand-written: the generated client has no list, get, attach or kill routes.
    """
    # pylint: disable=protected-access
    request = HttpRequest(
        method="GET",
        url=_exec_path(sandbox_id, exec_id, "stream"),
        headers={"Accept": "application/json"},
    )
    request.url = client._client.format_url(request.url)
    try:
        return (await client._client._pipeline.run(request, stream=True)).http_response
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err


async def request_json(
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
        response = (await client._client._pipeline.run(request)).http_response
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err
    if response.status_code >= 400:
        raise build_error(
            response.status_code, _json_or_none(response), None, response.headers
        )
    if response.status_code == 204:
        return None
    return _json_or_none(response)


async def list_execs(client: Any, sandbox_id: str) -> Any:
    """``GET /v2/sandboxes/{id}/exec`` — lists background and keep_alive execs."""
    return await request_json(client, "GET", _exec_path(sandbox_id))


async def get_exec(client: Any, sandbox_id: str, exec_id: str) -> Any:
    """``GET /v2/sandboxes/{id}/exec/{exec_id}`` — one exec's state."""
    return await request_json(client, "GET", _exec_path(sandbox_id, exec_id))


async def kill_exec(client: Any, sandbox_id: str, exec_id: str) -> Any:
    """``POST /v2/sandboxes/{id}/exec/{exec_id}/kill``."""
    return await request_json(client, "POST", _exec_path(sandbox_id, exec_id, "kill"))


async def download(operation: Any, *args: Any, **kwargs: Any) -> bytes:
    """Runs a generated binary download and returns its whole body.

    The pipeline does not retry by status here (``retry_status=0``): the files
    facade retries a ``503`` itself, so it is not retried twice.
    """
    try:
        status, response = await operation(
            *args, cls=keep_response, retry_status=0, **kwargs
        )
        body = await response.read()
    except HttpResponseError as err:
        raise to_sandbox_error(err) from err
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err
    if status >= 400:
        raise response_error(status, body, response.headers)
    return body
