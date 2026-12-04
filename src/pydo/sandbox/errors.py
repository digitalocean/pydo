# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Typed errors for the Sandbox SDK.

Hand-written; preserved across ``make generate``. Every failed API call
surfaces as a :class:`SandboxError` subclass chosen by HTTP status, so callers
can branch on the type instead of reading status codes.
"""

from typing import Any, Optional

from azure.core.exceptions import (
    HttpResponseError,
    ServiceRequestError,
    ServiceRequestTimeoutError,
    ServiceResponseError,
    ServiceResponseTimeoutError,
)


class SandboxError(Exception):
    """Any failed sandbox call."""

    def __init__(
        self,
        message: str,
        *,
        status: int = 0,
        code: Optional[str] = None,
        request_id: Optional[str] = None,
        retry_after: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        #: HTTP status, or 0 when the failure happened before a response.
        self.status = status
        #: Short stable error id from the API body, such as ``not_found``.
        self.code = code
        #: the request ID (body ``request_id``, else the ``x-request-id`` header), for support.
        self.request_id = request_id
        #: ``Retry-After`` in seconds, when the server sent one.
        self.retry_after = retry_after
        #: The file transfer this failure belongs to, when there was one. Quote it
        #: to support. Set by ``upload_file`` and ``download_file``.
        self.transfer_id: Optional[str] = None


class AuthenticationError(SandboxError):
    """No token, or 401."""


class PermissionDeniedError(SandboxError):
    """403: the token lacks the ``sandbox:*`` scope, or the feature is not enabled."""


class NotFoundError(SandboxError):
    """404: the sandbox or template does not exist, or belongs to another team."""


class InvalidRequestError(SandboxError):
    """400 or 422: malformed request, or the sandbox cannot take it in its current state."""


class ConflictError(SandboxError):
    """409: the sandbox state conflicts with the request."""


class RateLimitError(SandboxError):
    """429: see ``retry_after``."""


class TooLargeError(SandboxError):
    """413: the file is larger than the 50 GiB a transfer can carry."""


class ServiceError(SandboxError):
    """5xx: the service failed. Usually worth retrying."""


class SandboxTimeoutError(SandboxError):
    """A wait ran out of time. The operation may still finish later."""


class UnsupportedError(SandboxError):
    """The SDK or API cannot do this yet. Raised before any request is sent.

    Also exported as ``NotSupportedError``.
    """


class BuildError(SandboxError):
    """An image build failed. ``log`` holds the build log when the API returned one."""

    def __init__(self, message: str, log: Optional[str] = None) -> None:
        super().__init__(message)
        self.log = log


#: The names the Agent Sandbox spec uses for the errors above. Either name works with ``except``.
AuthError = AuthenticationError
StateError = ConflictError
CommandTimeoutError = SandboxTimeoutError
NotSupportedError = UnsupportedError


class CommandError(SandboxError):
    """A command exited non-zero and the call asked to ``check`` it.

    ``result`` is the :class:`~pydo.sandbox.ExecResult` with the output.
    """

    def __init__(self, message: str, result: Any) -> None:
        super().__init__(message)
        self.result = result


_BY_STATUS = {
    400: InvalidRequestError,
    401: AuthenticationError,
    403: PermissionDeniedError,
    404: NotFoundError,
    409: ConflictError,
    413: TooLargeError,
    422: InvalidRequestError,
    429: RateLimitError,
}


def _header(headers: Any, name: str) -> Optional[str]:
    """Reads a response header, ignoring case. ``None`` when it is not there."""
    if headers is None:
        return None
    value = headers.get(name)
    if value is None:
        wanted = name.lower()
        for key in headers:
            if str(key).lower() == wanted:
                value = headers[key]
                break
    return str(value) if value else None


def build_error(
    status: int, body: Any, message: Optional[str] = None, headers: Any = None
) -> SandboxError:
    """Builds the typed error for a status and its ``{id, message, request_id}`` body.

    The request ID comes from the body when it has one, and otherwise from the
    ``x-request-id`` response header, which the API sends on every response.
    """
    if not isinstance(body, dict):
        body = {}
    retry_after = None
    if headers is not None:
        raw = headers.get("Retry-After")
        if raw is not None and str(raw).isdigit():
            retry_after = int(raw)
    cls = _BY_STATUS.get(status) or (ServiceError if status >= 500 else SandboxError)
    return cls(
        body.get("message") or message or "HTTP %s" % status,
        status=status,
        code=body.get("id"),
        request_id=body.get("request_id") or _header(headers, "x-request-id"),
        retry_after=retry_after,
    )


#: What the HTTP pipeline raises when no response came back at all: the host was
#: not reachable, the connection broke, or a read timed out.
TRANSPORT_ERRORS = (ServiceRequestError, ServiceResponseError)


def transport_error(err: BaseException) -> SandboxError:
    """Converts a pipeline failure with no HTTP response into a typed error.

    A timeout becomes :class:`SandboxTimeoutError`, anything else a plain
    :class:`SandboxError`, so ``except SandboxError`` catches every failure.
    """
    detail = " ".join(str(err).split())[:200]
    if isinstance(err, (ServiceRequestTimeoutError, ServiceResponseTimeoutError)):
        return SandboxTimeoutError(
            "the request to the sandbox API timed out: " + detail
        )
    if "timed out" in detail.lower():
        return SandboxTimeoutError(
            "the request to the sandbox API timed out: " + detail
        )
    return SandboxError("could not complete the request to the sandbox API: " + detail)


def is_no_content(err: HttpResponseError) -> bool:
    """True for a ``204``. The generated client only lists ``200`` for some calls, so a ``204`` reaches us as an error even though it succeeded."""
    return getattr(err, "status_code", None) == 204


def to_sandbox_error(err: HttpResponseError) -> SandboxError:
    """Converts what the generated client raises into a typed error."""
    response = getattr(err, "response", None)
    try:
        body = response.json() if response is not None else None
    except Exception:  # pylint: disable=broad-except
        body = None
    return build_error(
        getattr(err, "status_code", None) or 0,
        body,
        getattr(err, "message", None),
        getattr(response, "headers", None),
    )


def with_response(pipeline_response: Any, deserialized: Any, _headers: Any) -> Any:
    """``cls`` callback for generated operations: keeps the status with the body.

    The generated operations return an error response's body as a normal result
    for any status the spec lists without ``x-ms-error-response``. Reading the
    status here makes failures raise whatever the spec says.
    """
    response = pipeline_response.http_response
    return response.status_code, deserialized, response.headers


def unwrap(result: Any) -> Any:
    """Returns the body of a :func:`with_response` result, or raises the typed error."""
    status, body, headers = result
    if status >= 400:
        raise build_error(status, body, None, headers)
    return body


def closed_connection_error(err: BaseException) -> Optional[SandboxError]:
    """A typed error for the failure a closed client gives, or ``None`` for any other error.

    A closed client has no HTTP session left, so the transport fails on ``None``.
    """
    if isinstance(err, AttributeError) and "'NoneType' object has no attribute" in str(
        err
    ):
        return SandboxError(
            "the connection is closed: create a new handle or use the class method with the id"
        )
    return None


def from_harness_error(err: BaseException) -> BaseException:
    """Maps an error from the Hosted Agents client to the sandbox error of the same status.

    One ``except`` then covers both APIs. Anything it does not know passes through.
    """
    # pylint: disable=import-outside-toplevel
    from pydo.agents.custom_sessions import HarnessStreamError

    if isinstance(err, SandboxError):
        return err
    if isinstance(err, HttpResponseError):
        return to_sandbox_error(err)
    if isinstance(err, HarnessStreamError):
        return build_error(err.http_code or 0, None, str(err))
    if isinstance(err, TimeoutError):
        return SandboxTimeoutError(str(err))
    if isinstance(err, TRANSPORT_ERRORS):
        return transport_error(err)
    return closed_connection_error(err) or err


def via_harness(operation: Any, *args: Any, **kwargs: Any) -> Any:
    """Runs a Hosted Agents call and raises its failure as a sandbox error."""
    try:
        return operation(*args, **kwargs)
    except Exception as err:  # pylint: disable=broad-except
        mapped = from_harness_error(err)
        if mapped is err:
            raise
        raise mapped from err
