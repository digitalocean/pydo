# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""How the async sandbox SDK calls the generated operations.

Hand-written; preserved across ``make generate``.
"""

from typing import Any

from azure.core.exceptions import HttpResponseError, ServiceResponseError

from pydo.sandbox._exec import stalled_error
from pydo.sandbox._transport import (
    RetryableGatewayError,
    exec_read_timeout,
    guard_response,
    keep_response,
    response_error,
)
from pydo.sandbox.errors import (
    TRANSPORT_ERRORS,
    closed_connection_error,
    from_harness_error,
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
    except AttributeError as err:
        closed = closed_connection_error(err)
        if closed is None:
            raise
        raise closed from err
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err


async def via_harness(operation: Any, *args: Any, **kwargs: Any) -> Any:
    """Awaits a Hosted Agents call and raises its failure as a sandbox error."""
    try:
        return await operation(*args, **kwargs)
    except Exception as err:  # pylint: disable=broad-except
        mapped = from_harness_error(err)
        if mapped is err:
            raise
        raise mapped from err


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
    """Opens ``GET .../exec/{exec_id}/stream`` and returns the streaming response."""
    # pylint: disable=protected-access,import-outside-toplevel
    from pydo.operations._operations import build_sandboxes_get_exec_stream_request

    request = build_sandboxes_get_exec_stream_request(
        sandbox_id=sandbox_id,
        exec_id=exec_id,
        headers={"Accept": "application/json"},
    )
    request.url = client._client.format_url(request.url)
    try:
        return (
            await client._client._pipeline.run(request, stream=True, retry_total=0)
        ).http_response
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err


async def open_agent_events(client: Any, sandbox_id: str, **params: Any) -> Any:
    """Opens ``GET agent/events`` and returns the streaming HTTP response.

    Sent through the client's own pipeline with ``stream=True``: the generated
    operation would buffer a feed that never ends. A status other than 200
    raises the usual typed error.
    """
    # pylint: disable=protected-access,import-outside-toplevel
    from pydo.operations._operations import build_sandboxes_get_agent_events_request

    request = build_sandboxes_get_agent_events_request(
        sandbox_id=sandbox_id, headers={"Accept": "text/event-stream"}, **params
    )
    request.url = client._client.format_url(request.url)
    try:
        response = (
            await client._client._pipeline.run(request, stream=True)
        ).http_response
        if response.status_code != 200:
            body = await response.read()
            await response.close()
            raise response_error(response.status_code, body, response.headers)
    except TRANSPORT_ERRORS as err:
        raise transport_error(err) from err
    return response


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
