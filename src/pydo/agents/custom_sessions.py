# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Sync Hosted Agents session operations (``/v2/agents/sessions/...``)."""

from __future__ import annotations

import base64
import hashlib
import json as _json
import os
import time
import warnings
from typing import (
    Any,
    BinaryIO,
    Dict,
    Iterator,
    List,
    NamedTuple,
    Optional,
    Sequence,
    Union,
)
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from azure.core.exceptions import (
    ClientAuthenticationError,
    HttpResponseError,
    ResourceExistsError,
    ResourceNotFoundError,
    ResourceNotModifiedError,
    map_error,
)
from azure.core.rest import HttpRequest

from pydo.custom_extensions import SSEStream, _wrap

_ERROR_MAP = {
    401: ClientAuthenticationError,
    404: ResourceNotFoundError,
    409: ResourceExistsError,
    304: ResourceNotModifiedError,
}

_BASE_PATH = "/v2/agents/sessions"
_OK_STATUS = (200, 201, 202, 204)

# Cap on children created by one ``fork`` call (matches godo HostedAgentForkMaxCount).
FORK_MAX_COUNT = 4

# CreateSession often blocks until the sandbox is READY (Firecracker boot).
# doctl tolerates several minutes; azure-core's default absolute timeout is ~120s
# and surfaces as ServiceResponseTimeoutError.
_DEFAULT_CREATE_TIMEOUT = 600.0
_DEFAULT_REQUEST_TIMEOUT = 120.0

# Private Beta contract: a session is created from an ``agents.yaml`` manifest
# uploaded verbatim. The server routes on this media type (handlers.go:
# isYAMLContentType) and parses the body as the agent spec.
_YAML_MEDIA_TYPE = "application/x-yaml"


def _manifest_bytes(manifest: Union[str, bytes]) -> bytes:
    """Normalize an agents.yaml manifest to non-empty UTF-8 bytes."""
    if isinstance(manifest, str):
        data = manifest.encode("utf-8")
    elif isinstance(manifest, (bytes, bytearray)):
        data = bytes(manifest)
    else:
        raise TypeError("manifest must be a str or bytes YAML document")
    if not data.strip():
        raise ValueError("manifest is empty")
    return data


# Staged workspace transfers (``.../workspace/transfers``). Prefer these over
# the older streaming upload/download routes for all payload sizes.
_OCTET_STREAM = "application/octet-stream"
_TRANSFERS_SUFFIX = "workspace/transfers"
_MAX_TRANSFER_BYTES = 50 * 1024 * 1024 * 1024  # 50 GiB
_DEFAULT_POLL_INTERVAL = 1.0
_DEFAULT_POLL_TIMEOUT = 600.0
_DOWNLOAD_CHUNK = 1024 * 1024

UploadData = Union[bytes, bytearray, str, "os.PathLike[str]", BinaryIO]


class WorkspaceTransferError(RuntimeError):
    """A workspace transfer failed (integrity check, timeout, or server error)."""


class SessionConfigUpdateError(RuntimeError):
    """A live session config update finished in the FAILED state.

    ``reverted`` is true when the server rolled the session back to its previous
    config; ``detail`` is the server's explanation; ``update`` is the full
    ``session["update"]`` object.
    """

    def __init__(
        self,
        message: str,
        *,
        reverted: bool = False,
        detail: Optional[str] = None,
        update: Any = None,
    ) -> None:
        super().__init__(message)
        self.reverted = reverted
        self.detail = detail
        self.update = update


def _manifest_yaml_arg(manifest_yaml: Any) -> str:
    """Validate the ``manifest_yaml`` argument of ``update_config``.

    Only a string is accepted: PyYAML is an optional dependency, so dicts are not
    serialised here.
    """
    if not isinstance(manifest_yaml, str) or not manifest_yaml.strip():
        raise ValueError("manifest_yaml is required")
    return manifest_yaml


def _field(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    getter = getattr(obj, "get", None)
    if getter is not None:
        return getter(key, default)
    return getattr(obj, key, default)


def _coerce_upload_content(data: UploadData) -> "tuple[Any, int, Any]":
    """Normalize an upload payload to ``(content, size, handle_to_close)``.

    Size is required by the staged transfer API.
    """
    if isinstance(data, (bytes, bytearray)):
        payload = bytes(data)
        return payload, len(payload), None
    if isinstance(data, (str, os.PathLike)):
        path = os.fspath(data)
        size = os.path.getsize(path)
        handle = open(path, "rb")  # pylint: disable=consider-using-with
        return handle, size, handle
    if hasattr(data, "read"):
        try:
            current = data.tell()
            data.seek(0, os.SEEK_END)
            size = data.tell() - current
            data.seek(current)
        except (OSError, AttributeError, ValueError) as exc:
            raise ValueError(
                "upload streams must support seek/tell so size_bytes can be "
                "determined; pass bytes or a filesystem path instead"
            ) from exc
        return data, int(size), None
    raise TypeError(
        "data must be bytes, a filesystem path, or a readable binary stream"
    )


def _read_exact(source: Any, size: int) -> bytes:
    if isinstance(source, (bytes, bytearray)):
        raise TypeError("use slicing for bytes payloads")
    chunks: List[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = source.read(remaining)
        if not chunk:
            raise WorkspaceTransferError(
                f"unexpected EOF while reading upload part "
                f"({size - remaining} of {size} bytes read)"
            )
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _http_put_bytes(url: str, data: bytes) -> None:
    """PUT part bytes to a presigned Spaces URL (not via OHS)."""
    request = Request(
        url,
        data=data,
        method="PUT",
        headers={"Content-Type": _OCTET_STREAM},
    )
    try:
        with urlopen(request) as resp:  # noqa: S310 — caller-supplied Spaces URL
            body = resp.read()
            status = getattr(resp, "status", None) or resp.getcode()
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        raise WorkspaceTransferError(
            f"part upload failed: HTTP {exc.code}"
            + (f": {detail.strip()}" if detail.strip() else "")
        ) from exc
    except URLError as exc:
        raise WorkspaceTransferError(f"part upload failed: {exc.reason}") from exc
    if status not in (200, 201, 204):
        raise WorkspaceTransferError(
            f"part upload failed: HTTP {status}" + (f": {body[:200]!r}" if body else "")
        )


def _http_get_iter(url: str) -> Iterator[bytes]:
    """Stream bytes from a presigned download URL (not via OHS)."""
    request = Request(url, method="GET")
    try:
        resp = urlopen(request)  # noqa: S310 — caller-supplied Spaces URL
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        raise WorkspaceTransferError(
            f"download failed: HTTP {exc.code}"
            + (f": {detail.strip()}" if detail.strip() else "")
        ) from exc
    except URLError as exc:
        raise WorkspaceTransferError(f"download failed: {exc.reason}") from exc
    try:
        status = getattr(resp, "status", None) or resp.getcode()
        if status != 200:
            raise WorkspaceTransferError(f"download failed: HTTP {status}")
        while True:
            chunk = resp.read(_DOWNLOAD_CHUNK)
            if not chunk:
                break
            yield chunk
    finally:
        try:
            resp.close()
        except Exception:  # noqa: BLE001
            pass


def _verify_transfer_sha256(
    computed_hex: str,
    expected: Optional[str],
    *,
    total_bytes: int,
    size_hint: Optional[int],
    require_checksum: bool,
) -> None:
    if expected:
        if expected.strip().lower() != computed_hex.lower():
            raise WorkspaceTransferError(
                "workspace download integrity check failed: SHA-256 mismatch "
                f"(expected {expected.strip()!r} != computed {computed_hex!r}) — "
                "discard the output."
            )
        return
    if size_hint is not None and size_hint != total_bytes:
        raise WorkspaceTransferError(
            "workspace download is truncated: received "
            f"{total_bytes} bytes but the server reported {size_hint} — "
            "discard the output."
        )
    if require_checksum:
        raise WorkspaceTransferError(
            "workspace download integrity check failed: sha256 was missing "
            "from the completed transfer response."
        )
    warnings.warn(
        "workspace download completed without a sha256 digest; integrity was "
        + (
            "confirmed via bytes_written."
            if size_hint is not None
            else "NOT independently verified."
        ),
        stacklevel=2,
    )


_DROPPED_TENANT_FIELDS = ("tenant_id", "team_id")


def session_create_warnings(obj: Any) -> List[str]:
    """Return create-time advisories from a session object or create response.

    Mirrors godo ``HostedAgentSession.Warnings`` / doctl session-create
    printing (MARSOHS-1019). Accepts either the create envelope
    ``{"session": {...}}`` or the inner session object. Populated on create
    only (manifest + policy fidelity); typically omitted on get/list.
    """
    if obj is None:
        return []
    get = getattr(obj, "get", None)
    if get is None:
        return []
    inner = get("session")
    source = inner if inner is not None else obj
    get_s = getattr(source, "get", None)
    if get_s is None:
        return []
    raw = get_s("warnings")
    if not raw:
        return []
    return [str(item) for item in raw if item]


def emit_session_create_warnings(warns: List[str], *, stacklevel: int = 2) -> None:
    """Emit each create-time advisory as a :class:`UserWarning`.

    Used by high-level :meth:`pydo.agents.AgentsResources.start` so callers
    see the same signals doctl prints on stderr after CreateSession.
    """
    for msg in warns:
        warnings.warn(
            f"hosted agents session create: {msg}",
            UserWarning,
            stacklevel=stacklevel,
        )


def _strip_tenant_fields(obj: Any) -> Any:
    """Recursively remove tenant/team identifiers from a parsed response.

    Neither identifier is part of the client-facing contract for hosted-agent
    sessions or events: the tenant is implied by the credential the request
    was made with. This walks nested dicts/lists so it strips consistently
    whether it runs on a single SSE event or a whole ``{"sessions": [...]}``
    GET/LIST response body.
    """
    if isinstance(obj, dict):
        for key in _DROPPED_TENANT_FIELDS:
            obj.pop(key, None)
        for value in obj.values():
            _strip_tenant_fields(value)
    elif isinstance(obj, list):
        for item in obj:
            _strip_tenant_fields(item)
    return obj


def _unwrap_harness_sse_chunk(chunk: Dict[str, Any]) -> Optional[Any]:
    """Normalize SSE JSON to a harness Event.

    harness-api's HTTP handler emits SPI canonical events
    (``event_id``, ``type``, ``data``).  grpc-gateway streaming uses a
    ``{result, error}`` envelope — accept both.  Either shape may still carry
    a tenant/team identifier, which is dropped before the event is yielded.
    """
    if chunk.get("result") is not None:
        return _strip_tenant_fields(chunk["result"])
    if chunk.get("event_id") and chunk.get("type"):
        return _strip_tenant_fields(chunk)
    return None


def _quote(value: str) -> str:
    return quote(str(value), safe="")


def _encode_source_raw(source_raw: Union[bytes, bytearray, memoryview, str]) -> str:
    """Proto ``bytes`` fields are standard-base64 on the JSON wire."""
    if isinstance(source_raw, str):
        raw = source_raw.encode("utf-8")
    else:
        raw = bytes(source_raw)
    if not raw:
        raise ValueError("source_raw must be non-empty")
    return base64.b64encode(raw).decode("ascii")


def _port_forward_ws_url(base_url: str, session_id: str, remote_port: int) -> str:
    """Build ``ws[s]://…/v2/agents/sessions/{id}/port-forward/{port}``."""
    port = int(remote_port)
    if port < 1024 or port > 65535:
        raise ValueError(f"remote_port must be between 1024 and 65535 (got {port})")
    if not session_id:
        raise ValueError("session_id is required")
    base = (base_url or "").rstrip("/")
    if base.startswith("https://"):
        ws = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        ws = "ws://" + base[len("http://") :]
    elif base.startswith("wss://") or base.startswith("ws://"):
        ws = base
    else:
        raise ValueError(f"unsupported agents base URL scheme in {base_url!r}")
    return f"{ws}{_BASE_PATH}/{_quote(session_id)}/port-forward/{port}"


def _response_body_text(response) -> str:
    try:
        if hasattr(response, "read"):
            try:
                response.read()
            except Exception:  # noqa: BLE001
                pass
        body = response.text() if hasattr(response, "text") else response.body()
        if isinstance(body, bytes):
            body = body.decode("utf-8", errors="replace")
        return body or ""
    except Exception:  # noqa: BLE001 — best-effort error detail for callers
        return ""


def _raise_agents_http_error(response) -> None:
    body = _response_body_text(response)
    map_error(
        status_code=response.status_code,
        response=response,
        error_map=_ERROR_MAP,
    )
    message = body.strip() or getattr(response, "reason", None) or "request failed"
    raise HttpResponseError(message=message, response=response)


class HistoryPage(NamedTuple):
    """One backward page of session history.

    ``next_before`` is the cursor to pass as ``before`` for the page before
    this one; it is ``None`` when the page came back empty.
    """

    events: List[Any]
    has_more: Optional[bool]
    next_before: Optional[str]


class HarnessEventStream:
    """Unwraps grpc-gateway SSE envelopes ``{result, error}`` into harness Events."""

    def __init__(self, sse_stream: SSEStream):
        self._sse = sse_stream
        self.oldest_event_id: Optional[str] = None

    @property
    def has_more(self) -> Optional[bool]:
        """Whether older history remains, per the server's trailing comment.

        Only history pages (``before=``) carry this; ``None`` until the
        ``: has_more=...`` frame arrives, so read it after iterating.
        """
        return getattr(self._sse, "has_more", None)

    def __iter__(self) -> Iterator[Any]:
        for chunk in self._sse:
            if not isinstance(chunk, dict):
                continue
            if chunk.get("error"):
                err = chunk["error"]
                raise HarnessStreamError(
                    grpc_code=err.get("grpc_code"),
                    http_code=err.get("http_code"),
                    message=err.get("message") or "stream error",
                    http_status=err.get("http_status"),
                    details=err.get("details") or [],
                )
            event = _unwrap_harness_sse_chunk(chunk)
            if event is not None:
                if self.oldest_event_id is None:
                    event_id = _field(event, "event_id")
                    if event_id:
                        self.oldest_event_id = str(event_id)
                yield event

    def close(self) -> None:
        self._sse.close()

    def __enter__(self) -> "HarnessEventStream":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


class HarnessStreamError(RuntimeError):
    """SSE stream error frame from harness-api."""

    def __init__(
        self,
        *,
        grpc_code: Optional[int],
        http_code: Optional[int],
        message: str,
        http_status: Optional[str] = None,
        details: Optional[List[Any]] = None,
    ):
        self.grpc_code = grpc_code
        self.http_code = http_code
        self.http_status = http_status
        self.details = details or []
        super().__init__(message)


class SessionsOperations:
    """Hosted Agents session REST operations."""

    def __init__(self, base_url_proxy):
        self._client = base_url_proxy

    def _send(
        self,
        method: str,
        path: str,
        *,
        body: Optional[Dict[str, Any]] = None,
        content: Optional[Any] = None,
        content_type: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        stream: bool = False,
        timeout: Optional[float] = None,
    ):
        headers = {"Accept": "application/json", **(headers or {})}
        kwargs: Dict[str, Any] = {"headers": headers}
        if params:
            kwargs["params"] = {
                k: v for k, v in params.items() if v is not None and v != ""
            }
        if body is not None:
            headers["Content-Type"] = "application/json"
            kwargs["json"] = body
        elif content is not None:
            if content_type:
                headers["Content-Type"] = content_type
            kwargs["content"] = content

        request = HttpRequest(method, path, **kwargs)
        request.url = self._client.format_url(request.url)
        run_kwargs: Dict[str, Any] = {"stream": stream}
        if timeout is not None:
            # azure-core: connection_timeout + read_timeout; also raise the
            # retry policy's absolute deadline so long CreateSession calls
            # are not aborted mid-provision.
            run_kwargs["connection_timeout"] = float(timeout)
            run_kwargs["read_timeout"] = float(timeout)
            run_kwargs["timeout"] = float(timeout)
        pipeline_response = self._client._pipeline.run(request, **run_kwargs)
        response = pipeline_response.http_response

        if response.status_code not in _OK_STATUS:
            _raise_agents_http_error(response)
        return pipeline_response

    @staticmethod
    def _parse_json(pipeline_response) -> Any:
        response = pipeline_response.http_response
        body = response.text() if hasattr(response, "text") else response.body()
        if not body:
            return None
        if isinstance(body, bytes):
            body = body.decode("utf-8")
        return _strip_tenant_fields(_wrap(_json.loads(body)))

    def list(
        self,
        *,
        page_token: Optional[str] = None,
        page_size: Optional[int] = None,
        status: Optional[str] = None,
        name: Optional[str] = None,
    ) -> Any:
        """List sessions, optionally filtered by ``status`` and/or ``name``.

        ``name`` filters server-side (``GET /v2/agents/sessions?name=...``) and
        may match more than one session (e.g. a name reused over time).
        """
        return self._parse_json(
            self._send(
                "GET",
                _BASE_PATH,
                params={
                    "page_token": page_token,
                    "page_size": page_size,
                    "status": status,
                    "name": name,
                },
            ),
        )

    def create_from_manifest(
        self,
        manifest: Union[str, bytes],
        *,
        openai_session_id: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        """Create a session from an ``agents.yaml`` manifest.

        This is the supported creation path: the manifest defines everything
        about the session (runtime adapter, sandbox, env vars, egress). It is
        uploaded verbatim as ``application/x-yaml`` and the server owns parsing
        and validation. There are no ``agent_kind``/``repo_hint`` arguments.

        For OpenAI sandbox-provider sessions (``AGENT_KIND_OPENAI_CODEX``),
        pass ``openai_session_id`` (the ``sess_…`` from OpenAI's create-session
        call). The server persists it for attach correlation; doctl /
        :meth:`pydo.agents.AgentsResources.start` resolve ``${ENV_ID}`` /
        ``${REMOTE_URL}`` / ``${OPENAI_API_KEY}`` client-side before calling
        this method.

        A persistent workspace cannot be attached when creating from a
        manifest; save the manifest as a config and use
        :meth:`create_from_config` with ``workspace_id``.

        :param manifest: The agent spec as a YAML ``str`` or ``bytes`` document.
        :param openai_session_id: Optional OpenAI session id query param.
        :param timeout: HTTP timeout in seconds (defaults to 600 for create —
            sandbox boot can exceed the client-wide 120s default).
        :returns: Create envelope ``{"session": {...}}``. The session may
            include ``warnings`` (non-fatal create-time advisories such as
            policy fidelity / manifest parse notes); see
            :func:`session_create_warnings`.
        """
        data = _manifest_bytes(manifest)
        params: Optional[Dict[str, Any]] = None
        if openai_session_id:
            params = {"openai_session_id": openai_session_id}
        return self._parse_json(
            self._send(
                "POST",
                _BASE_PATH,
                content=data,
                content_type=_YAML_MEDIA_TYPE,
                params=params,
                timeout=(
                    _DEFAULT_CREATE_TIMEOUT if timeout is None else float(timeout)
                ),
            ),
        )

    def create_from_config(
        self,
        *,
        name: str,
        config_id: str,
        workspace_id: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        """Create a session from a durable Agent Config (``POST /v2/agents/sessions``).

        Sends ``application/json`` with ``name`` and ``config_id``. The server
        loads the config, resolves credentials from Secrets Manager, and
        provisions the sandbox. No inline secrets are accepted.

        Pass ``workspace_id`` to attach a persistent workspace; it is sent as
        a JSON body field and must be ``AVAILABLE`` (``409`` otherwise).
        """
        if not name or not config_id:
            raise ValueError("name and config_id are required")
        body: Dict[str, Any] = {"name": name, "config_id": config_id}
        if workspace_id:
            body["workspace_id"] = workspace_id
        return self._parse_json(
            self._send(
                "POST",
                _BASE_PATH,
                body=body,
                timeout=(
                    _DEFAULT_CREATE_TIMEOUT if timeout is None else float(timeout)
                ),
            ),
        )

    def get(self, session_id: str) -> Any:
        return self._parse_json(
            self._send("GET", f"{_BASE_PATH}/{_quote(session_id)}"),
        )

    def destroy(self, session_id: str) -> None:
        self._send("DELETE", f"{_BASE_PATH}/{_quote(session_id)}")

    def pause(self, session_id: str) -> Any:
        """Pause a running session (``POST .../{session_id}/pause``)."""
        return self._parse_json(
            self._send("POST", f"{_BASE_PATH}/{_quote(session_id)}/pause"),
        )

    def resume(self, session_id: str) -> Any:
        """Resume a paused session (``POST .../{session_id}/resume``)."""
        return self._parse_json(
            self._send("POST", f"{_BASE_PATH}/{_quote(session_id)}/resume"),
        )

    def update(
        self,
        session_id: str,
        *,
        resume_on_topoff: Optional[bool] = None,
        name: Optional[str] = None,
        keep_warm: Optional[bool] = None,
    ) -> Any:
        """Patch session-scoped settings (``PATCH .../sessions/{session_id}``).

        Only allowlisted fields may be set; the server rejects an empty body.
        The fields are ``resume_on_topoff`` (auto-resume after a low-balance
        pause once prepayment is restored), ``name`` (rename the session) and
        ``keep_warm`` (exemption from idle auto-pause).

        A ``name`` follows the create rules (1-64 characters of letters,
        digits, ``-``, ``.`` and ``_``, starting and ending with a letter or a
        digit, never UUID-shaped) and has to be free among the team's live
        sessions, otherwise ``409``. The rename is immediate, so the old name
        no longer resolves. ``keep_warm`` set to false starts a full idle
        timeout from the time of the call; set to true it neither resumes a
        paused session nor stops a pause already under way, and it is ``409``
        on a session created with an idle timeout. ``name`` and ``keep_warm``
        must be enabled for the team (``403`` otherwise).
        """
        body: Dict[str, Any] = {}
        if resume_on_topoff is not None:
            body["resume_on_topoff"] = bool(resume_on_topoff)
        if name is not None:
            body["name"] = str(name)
        if keep_warm is not None:
            body["keep_warm"] = bool(keep_warm)
        if not body:
            raise ValueError("update must set at least one field")
        return self._parse_json(
            self._send(
                "PATCH",
                f"{_BASE_PATH}/{_quote(session_id)}",
                body=body,
            ),
        )

    # The generated operations module still describes the older rules (``model``
    # and ``permissions`` as 501, ``tools: []`` as a way to detach every MCP
    # server, URL-bound secrets and egress as fixed at create) and catches up on
    # the next regeneration from openapi. Do not reconcile the docstring below
    # back to it.
    def update_config(self, session_id: str, *, manifest_yaml: str) -> Any:
        """Patch the live config of a session (``PATCH .../sessions/{session_id}``).

        ``manifest_yaml`` holds only the sections to change (``tools``, ``env``,
        ``secrets``, ``egress``); absent sections are untouched. ``tools`` is the full
        replacement list: Action Gateway (``do.actions``) entries can change, and
        a custom MCP server (``name`` and ``url``) can be added, modified or
        removed only where the session's ``mutability.custom_tools`` is true (and
        ``tools`` is too); otherwise it is ``409``. Include the session's other
        custom MCP servers exactly as they are. ``env`` and ``secrets`` are
        full sets (a key left out is removed). A top-level ``model`` or
        ``permissions`` section is ``400``.

        A custom MCP server change restarts the agent when it alters the agent's
        environment (a server added, removed or moved, or a changed credential),
        and the update then ends ``APPLIED_RESTARTED``; a change that doesn't,
        such as editing the ``tools`` allowlist of an existing server, ends
        ``APPLIED``. A server with ``auth`` that is added, moved to
        another ``url`` or given another secret slot must carry its credential in
        the same request: send the secret's value in ``secrets``, or use a
        URL-bound secret whose ``url`` covers the server's URL (the host, a path
        prefix and the default port; it needs that even when you send the value).
        Otherwise it is ``400``. A new server host under an egress allowlist also
        needs ``mutability.egress``.

        The model is set in ``env``, in the key that matches the endpoint the
        session was created with:

        - DigitalOcean Serverless Inference (``HARNESS_INFERENCE_MODEL``, no
          endpoint of its own): ``HARNESS_INFERENCE_MODEL``, set to a model id
          or ``router:<name>``.
        - Its own OpenAI-compatible endpoint (``OPENAI_BASE_URL``): ``MODEL``,
          which is read before ``OPENAI_MODEL``.
        - Its own Anthropic endpoint (``ANTHROPIC_BASE_URL``) or the Anthropic
          API (an ``ANTHROPIC_API_KEY`` secret): ``ANTHROPIC_MODEL``, which is
          read before ``MODEL``.

        A session keeps its endpoint: changing the provider or the base URL, or
        adding or removing ``HARNESS_INFERENCE_MODEL``, is ``422``. On a session
        with its own endpoint, removing the model key selects the agent's
        default model, and the provider key (``OPENAI_API_KEY`` or
        ``ANTHROPIC_API_KEY``) can only be rotated (a new value, or ``{}`` to
        keep it): removing it, adding it, or changing its ``url`` or ``scheme``
        is ``422``. Rotating a URL-bound provider key follows the URL-bound
        secret rules below. A model name must be one line of at most 256 bytes,
        with no leading or trailing whitespace and no ``" #"`` or ``": "``
        (``400``).

        URL-bound secrets: the egress proxy sends the value only to requests that
        match the secret's ``url``; the agent never receives it. In ``secrets``:

        - a new value as a string rotates the secret; ``url`` and ``scheme`` stay
          the same.
        - ``{value, url, scheme}`` moves it. A new host or path, or a change to
          ``scheme: raw``, requires ``value`` (``400`` otherwise).
        - ``{value, url}`` adds one. ``scheme`` defaults to ``bearer``.
        - ``{url}`` binds an existing plain secret to a URL and keeps its value.
        - ``{}`` keeps it; leaving it out removes it.

        ``url`` must use ``https://`` and an exact hostname, with an optional path
        and no port, query or fragment. A URL-bound secret cannot be changed back
        to a plain secret.

        ``egress`` replaces the session's allowlist. Send it as an object with
        ``allow_hosts`` (hostnames) and ``allow_ips`` (exact IPv4 or IPv6
        addresses, not CIDR ranges); only this form is supported in an update. A
        host or IP address left out is removed. The VPC cannot change: leave out
        ``vpc_uuid`` and ``subnet_uuid``, or send their current values (a
        different value is ``422``).

        URL-bound secret and ``egress`` changes do not restart the agent (an
        update with only those ends ``APPLIED``) and take effect on the session's
        next outbound connection; open connections stay open. They require
        URL-bound secret and egress updates to be enabled for the team (``403``
        otherwise). A session created with unrestricted egress and no URL-bound
        secrets cannot gain either one: the update ends ``FAILED`` with
        ``requires_new_session``.

        OAuth connection: an OAuth secret that names a provider connection with
        ``actor`` can switch to another connection of the same provider. In
        ``secrets``, set it to ``{source: oauth, provider, actor}`` with the new
        connection's ``user_id`` as ``actor`` (see
        :meth:`list_connections`), and keep every other secret as ``{}``. The
        new connection must be active and owned by you (``400`` otherwise,
        including for another team member's connection); switching back to the
        connection the agent config names doesn't need that. The agent restarts to read the new token;
        sending the connection the secret already uses is ``UNCHANGED``. The
        switch applies to this session only: new sessions from the same config
        start on the config's connection, and a rollback or fork uses the
        connection recorded in its checkpoint. Action Gateway (``do.actions``)
        tools keep using the connection Action Gateway picks for the session.
        Adding or removing an OAuth secret, changing its provider, or switching
        one that has no ``actor`` is ``422``; switching must be enabled for the
        team (``403`` otherwise).

        The session status must be ``SESSION_STATUS_READY``,
        ``SESSION_STATUS_DETACHED`` or ``SESSION_STATUS_PAUSED`` (a paused session
        is resumed for the update and paused again, unless it was paused for zero
        balance), with no turn running and no approval pending. Any other status,
        including ``SESSION_STATUS_PROVISIONING`` and ``SESSION_STATUS_UPDATING``,
        is ``409``; a locked session is ``423``. Returns
        ``{"session", "outcome", "warnings"}``. ``outcome`` is
        ``ACCEPTED`` (HTTP 202; the session is ``SESSION_STATUS_UPDATING``, poll
        until it leaves that status, see ``AgentSession.wait_until_updated``) or
        ``UNCHANGED`` (HTTP 200). Cannot be combined with ``resume_on_topoff``
        (use :meth:`update` for that).
        """
        return self._parse_json(
            self._send(
                "PATCH",
                f"{_BASE_PATH}/{_quote(session_id)}",
                body={"manifest_yaml": _manifest_yaml_arg(manifest_yaml)},
            ),
        )

    def validate_policy(self, manifest: Union[str, bytes]) -> Any:
        """Validate a manifest's tool-permission policy without creating a session.

        ``POST /v2/agents/sessions/policy/validate`` with ``application/x-yaml``.
        """
        data = _manifest_bytes(manifest)
        if not data.strip():
            raise ValueError("manifest is required")
        return self._parse_json(
            self._send(
                "POST",
                f"{_BASE_PATH}/policy/validate",
                content=data,
                content_type=_YAML_MEDIA_TYPE,
            ),
        )

    def list_sandbox_sizes(self) -> Any:
        """List customer-selectable sandbox sizes (``GET .../sandbox/sizes``).

        Ordered smallest-to-largest. Every returned ``slug`` is accepted as
        ``spec.sandbox.sizeSlug`` on create.
        """
        return self._parse_json(
            self._send("GET", f"{_BASE_PATH}/sandbox/sizes"),
        )

    def exec_in_sandbox(
        self,
        session_id: str,
        *,
        argv: Sequence[str],
        workdir: Optional[str] = None,
        timeout_seconds: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        """Run a command in the session sandbox (``POST .../sandbox/exec``).

        Works on managed-agent and bare-sandbox sessions. ``argv`` is the
        argv vector (not a shell string). ``timeout`` is the HTTP client
        deadline; ``timeout_seconds`` is forwarded to the guest.
        """
        if not argv:
            raise ValueError("argv is required")
        body: Dict[str, Any] = {"argv": [str(a) for a in argv]}
        if workdir is not None:
            body["workdir"] = workdir
        if timeout_seconds is not None:
            body["timeout_seconds"] = int(timeout_seconds)
        return self._parse_json(
            self._send(
                "POST",
                f"{_BASE_PATH}/{_quote(session_id)}/sandbox/exec",
                body=body,
                timeout=(
                    _DEFAULT_REQUEST_TIMEOUT if timeout is None else float(timeout)
                ),
            ),
        )

    def relay_request(
        self,
        session_id: str,
        *,
        source_raw: Union[bytes, bytearray, memoryview, str],
        timeout: Optional[float] = None,
    ) -> Any:
        """Forward one native agent-protocol frame (``POST .../request``).

        ``source_raw`` is the caller's own protocol request (for Codex, a
        JSON-RPC request object). On the wire it is standard-base64. An empty
        ``source_raw`` in the response means the in-sandbox adapter declined
        the method.
        """
        body = {"source_raw": _encode_source_raw(source_raw)}
        return self._parse_json(
            self._send(
                "POST",
                f"{_BASE_PATH}/{_quote(session_id)}/request",
                body=body,
                timeout=(
                    _DEFAULT_REQUEST_TIMEOUT if timeout is None else float(timeout)
                ),
            ),
        )

    def create_checkpoint(
        self,
        session_id: str,
        *,
        label: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        """Capture a session checkpoint (``POST .../checkpoints``).

        Blocks until the checkpoint is READY (or the server errors). Only
        allowed between turns.
        """
        body: Dict[str, Any] = {}
        if label is not None:
            body["label"] = label
        return self._parse_json(
            self._send(
                "POST",
                f"{_BASE_PATH}/{_quote(session_id)}/checkpoints",
                body=body,
                timeout=(
                    _DEFAULT_CREATE_TIMEOUT if timeout is None else float(timeout)
                ),
            ),
        )

    def list_checkpoints(
        self,
        session_id: str,
        *,
        page_token: Optional[str] = None,
        page_size: Optional[int] = None,
    ) -> Any:
        """List checkpoints for a session, newest first."""
        return self._parse_json(
            self._send(
                "GET",
                f"{_BASE_PATH}/{_quote(session_id)}/checkpoints",
                params={
                    "page_token": page_token,
                    "page_size": page_size,
                },
            ),
        )

    def get_checkpoint(self, session_id: str, checkpoint_id: str) -> Any:
        """Get one checkpoint by id."""
        if not checkpoint_id:
            raise ValueError("checkpoint_id is required")
        return self._parse_json(
            self._send(
                "GET",
                f"{_BASE_PATH}/{_quote(session_id)}/checkpoints/{_quote(checkpoint_id)}",
            ),
        )

    def delete_checkpoint(self, session_id: str, checkpoint_id: str) -> Any:
        """Delete a checkpoint (idempotent)."""
        if not checkpoint_id:
            raise ValueError("checkpoint_id is required")
        return self._parse_json(
            self._send(
                "DELETE",
                f"{_BASE_PATH}/{_quote(session_id)}/checkpoints/{_quote(checkpoint_id)}",
            ),
        )

    def rollback_to_checkpoint(self, session_id: str, checkpoint_id: str) -> Any:
        """Rewind the session in place to a checkpoint (``POST .../rollback``).

        The session id is unchanged; the underlying sandbox is replaced.
        """
        if not checkpoint_id:
            raise ValueError("checkpoint_id is required")
        return self._parse_json(
            self._send(
                "POST",
                f"{_BASE_PATH}/{_quote(session_id)}/checkpoints/"
                f"{_quote(checkpoint_id)}/rollback",
                body={},
                timeout=_DEFAULT_CREATE_TIMEOUT,
            ),
        )

    def fork(
        self,
        session_id: str,
        *,
        from_checkpoint_id: Optional[str] = None,
        count: int = 1,
        timeout: Optional[float] = None,
    ) -> Any:
        """Fork child sessions from a checkpoint (or from "now").

        ``count`` defaults to 1 and must be in ``1..FORK_MAX_COUNT``. All-or-
        nothing: on failure no children are left running.
        """
        if count < 1 or count > FORK_MAX_COUNT:
            raise ValueError(
                f"fork count must be between 1 and {FORK_MAX_COUNT} (got {count})"
            )
        body: Dict[str, Any] = {"count": int(count)}
        if from_checkpoint_id:
            body["from_checkpoint_id"] = from_checkpoint_id
        return self._parse_json(
            self._send(
                "POST",
                f"{_BASE_PATH}/{_quote(session_id)}/fork",
                body=body,
                timeout=(
                    _DEFAULT_CREATE_TIMEOUT if timeout is None else float(timeout)
                ),
            ),
        )

    def port_forward_url(self, session_id: str, remote_port: int) -> str:
        """Return the WebSocket URL for ``port-forward`` to a guest port.

        Does not open the tunnel — callers dial with a WebSocket client using
        the same bearer token as the REST API. Remote ports must be
        ``1024..65535``.
        """
        return _port_forward_ws_url(self._client._base_url, session_id, remote_port)

    def send_input(self, session_id: str, *, text: str) -> Any:
        return self._parse_json(
            self._send(
                "POST",
                f"{_BASE_PATH}/{_quote(session_id)}/input",
                body={"text": text},
            ),
        )

    def resolve_hitl(
        self,
        session_id: str,
        request_id: str,
        *,
        outcome: str,
        reason: Optional[str] = None,
        source: Optional[str] = None,
    ) -> None:
        body: Dict[str, Any] = {"outcome": outcome}
        if reason is not None:
            body["reason"] = reason
        if source is not None:
            body["source"] = source
        self._send(
            "POST",
            f"{_BASE_PATH}/{_quote(session_id)}/hitl/{_quote(request_id)}",
            body=body,
        )

    def start_provider_auth(self, provider: str) -> Any:
        """Start (or resume) the team-scoped connect flow for an external
        provider (e.g. GitHub).

        The team is derived from the API token; there is no session and no
        request body. Returns the parsed JSON: ``status`` ("pending" or
        "success") and, while pending, ``connect_url`` / ``poll_url`` /
        ``verification_code`` for the browser authorization step. The
        authorization handle is never exposed — tokens are exchanged
        server-side at session time.
        """
        return self._parse_json(
            self._send(
                "POST",
                f"/v2/agents/auth/{_quote(provider)}",
                body={},
            ),
        )

    def poll_provider_auth(self, provider: str, poll_url: str) -> Any:
        """Check whether a pending connect link has been authorized.

        ``poll_url`` is the value returned by :meth:`start_provider_auth`.
        Returns the parsed JSON with ``status`` ("pending" or "success").
        """
        if not poll_url:
            raise ValueError("poll_url is required")
        return self._parse_json(
            self._send(
                "GET",
                f"/v2/agents/auth/{_quote(provider)}/poll",
                params={"poll_url": poll_url},
            ),
        )

    def list_connections(
        self,
        provider: str,
        *,
        user_id: Optional[str] = None,
        status: Optional[str] = None,
        page: Optional[int] = None,
        per_page: Optional[int] = None,
    ) -> Any:
        """List the team's external-provider connections (actor-scoped auth).

        ``GET /v2/agents/auth/{provider}/connections``. This is the newer
        actor-scoped flow, separate from the team-wide
        :meth:`start_provider_auth`. Each connection binds a ``user_id`` (the
        actor a manifest's oauth slot references) to the provider and holds the
        OAuth grant server-side. Optional filters: ``user_id`` (single actor),
        ``status`` (``active``/``pending``/``expired``), and ``page`` /
        ``per_page``. Returns ``{"connections": [...], "pagination": {...}}``.
        """
        return self._parse_json(
            self._send(
                "GET",
                f"/v2/agents/auth/{_quote(provider)}/connections",
                params={
                    "user_id": user_id,
                    "status": status,
                    "page": page,
                    "per_page": per_page,
                },
            ),
        )

    def create_connection(
        self,
        provider: str,
        *,
        user_id: str,
        scopes: Optional[Sequence[str]] = None,
    ) -> Any:
        """Create a connection for an actor.

        ``POST /v2/agents/auth/{provider}/connections`` with ``{"user_id":
        ..., "scopes": [...]}``. ``user_id`` is the actor the connection acts
        for (required). Omit ``scopes`` to request the provider's full
        configured scope set. A new connection comes back ``pending`` with an
        ``authorization`` block (``connect_url`` / ``verification_code``) for
        the browser step. Returns ``{"connection": {...}, "authorization": {...}}``.

        Create is strict: if the actor already has an active, pending, or
        expired connection for the provider, the API answers 409 Conflict
        rather than resuming it. Use :meth:`reconnect_connection` to resume or
        restart that connection's authorization.
        """
        if not user_id or not str(user_id).strip():
            raise ValueError("user_id is required")
        body: Dict[str, Any] = {"user_id": user_id}
        if scopes:
            body["scopes"] = [str(s) for s in scopes]
        return self._parse_json(
            self._send(
                "POST",
                f"/v2/agents/auth/{_quote(provider)}/connections",
                body=body,
            ),
        )

    def get_connection(self, provider: str, connection_id: str) -> Any:
        """Get one connection by id (``GET .../connections/{id}``).

        Useful to check a pending connection's status after authorizing.
        Returns ``{"connection": {...}}``.
        """
        if not connection_id:
            raise ValueError("connection_id is required")
        return self._parse_json(
            self._send(
                "GET",
                f"/v2/agents/auth/{_quote(provider)}/connections/"
                f"{_quote(connection_id)}",
            ),
        )

    def delete_connection(self, provider: str, connection_id: str) -> Any:
        """Revoke a connection by id (``DELETE .../connections/{id}``).

        Agents referencing its actor can no longer act through it. Returns the
        connection envelope for the revoked connection.
        """
        if not connection_id:
            raise ValueError("connection_id is required")
        return self._parse_json(
            self._send(
                "DELETE",
                f"/v2/agents/auth/{_quote(provider)}/connections/"
                f"{_quote(connection_id)}",
            ),
        )

    def reconnect_connection(self, provider: str, connection_id: str) -> Any:
        """Resume or restart a connection by id.

        ``POST .../connections/{id}/reconnect`` with ``{}``. Resumes a pending
        connection's authorization, or starts a new one for an expired or
        revoked connection. The connection keeps its id, actor, and scopes, so
        agent configs that use it keep working once it is active again. An
        active connection comes back unchanged. Only the connection's owner can
        reconnect it. Returns the same envelope as
        :meth:`create_connection`: ``{"connection": {...}, "authorization": {...}?}``.
        """
        if not connection_id:
            raise ValueError("connection_id is required")
        return self._parse_json(
            self._send(
                "POST",
                f"/v2/agents/auth/{_quote(provider)}/connections/"
                f"{_quote(connection_id)}/reconnect",
                body={},
            ),
        )

    def stream(
        self,
        session_id: str,
        *,
        replay_from: Optional[str] = None,
        replay_only: bool = False,
        before: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> HarnessEventStream:
        """Attach to a session's SSE event feed.

        A cursorless attach replays only the newest events the server keeps
        within its replay budget, then goes live — it is not the session's
        full history. Older history is read a page at a time with ``before``,
        an ``event_id`` to page backwards from (exclusive): the server sends
        up to ``limit`` older events, oldest-first, then closes without going
        live. ``before`` implies ``replay_only``, which the server requires.

        Prefer :meth:`history_page` for scrollback; it drains one page and
        hands back the next cursor.
        """
        if limit is not None:
            if before is None:
                raise ValueError("limit is only meaningful together with before")
            if int(limit) < 1:
                raise ValueError("limit must be a positive integer")

        params: Dict[str, Any] = {}
        if replay_from:
            params["replay_from"] = replay_from
        if before:
            params["before"] = before
            replay_only = True
        if limit is not None:
            params["limit"] = int(limit)
        if replay_only:
            params["replay_only"] = "true"

        request = HttpRequest(
            "GET",
            f"{_BASE_PATH}/{_quote(session_id)}/stream",
            headers={"Accept": "text/event-stream, application/json"},
            params=params,
        )
        request.url = self._client.format_url(request.url)
        pipeline_response = self._client._pipeline.run(request, stream=True)
        response = pipeline_response.http_response
        if response.status_code != 200:
            _raise_agents_http_error(response)
        return HarnessEventStream(SSEStream(response))

    def history_page(
        self,
        session_id: str,
        *,
        before: str,
        limit: Optional[int] = None,
    ) -> HistoryPage:
        """Read one page of history older than ``before``, oldest-first.

        Walk backwards by feeding ``next_before`` into the next call::

            cursor = oldest_event_id_you_hold
            while cursor:
                page = sessions.history_page(session_id, before=cursor)
                older = page.events + older
                cursor = page.next_before if page.has_more else None
        """
        if not before:
            raise ValueError("before is required")
        stream = self.stream(session_id, before=before, limit=limit)
        with stream:
            events = list(stream)
        return HistoryPage(
            events=events,
            has_more=stream.has_more,
            next_before=stream.oldest_event_id,
        )

    def _transfers_path(self, session_id: str, *parts: str) -> str:
        path = f"{_BASE_PATH}/{_quote(session_id)}/{_TRANSFERS_SUFFIX}"
        for part in parts:
            path = f"{path}/{_quote(part)}"
        return path

    def create_transfer(
        self,
        session_id: str,
        *,
        direction: str,
        path: str,
        is_archive: bool = False,
        as_archive: bool = False,
        size_bytes: Optional[int] = None,
        sha256: Optional[str] = None,
    ) -> Any:
        """Start a staged workspace transfer (``POST .../workspace/transfers``).

        ``direction`` is ``"upload"`` or ``"download"``. Upload responses are
        ``201`` and include ``part_size``; download responses are ``202``.
        """
        if not path:
            raise ValueError("path is required")
        if direction not in ("upload", "download"):
            raise ValueError('direction must be "upload" or "download"')
        body: Dict[str, Any] = {"direction": direction, "path": path}
        if direction == "upload":
            body["is_archive"] = bool(is_archive)
            if size_bytes is not None:
                body["size_bytes"] = int(size_bytes)
            if sha256 is not None:
                body["sha256"] = sha256
        else:
            body["as_archive"] = bool(as_archive)
        return self._parse_json(
            self._send("POST", self._transfers_path(session_id), body=body),
        )

    def create_part_upload_urls(
        self,
        session_id: str,
        transfer_id: str,
        *,
        part_numbers: List[int],
    ) -> Any:
        """Get presigned URLs for one or more upload parts (upload only).

        Request body is ``{"part_numbers": [1, 2, ...]}``. The response includes
        ``part_urls``: ``[{"part_number": N, "upload_url": "..."}, ...]``.
        """
        numbers = [int(n) for n in part_numbers]
        if not numbers or any(n < 1 for n in numbers):
            raise ValueError("part_numbers must be a non-empty list of integers >= 1")
        return self._parse_json(
            self._send(
                "POST",
                self._transfers_path(session_id, transfer_id, "part-upload-urls"),
                body={"part_numbers": numbers},
            ),
        )

    def create_part_upload_url(
        self,
        session_id: str,
        transfer_id: str,
        *,
        part_number: int,
    ) -> Any:
        """Convenience wrapper: request a single part URL via the batch endpoint.

        Returns the matching ``part_urls`` entry (``part_number`` + ``upload_url``).
        """
        resp = self.create_part_upload_urls(
            session_id, transfer_id, part_numbers=[part_number]
        )
        urls = _field(resp, "part_urls") or []
        for entry in urls:
            if int(_field(entry, "part_number") or 0) == int(part_number):
                return entry
        if len(urls) == 1:
            return urls[0]
        raise WorkspaceTransferError(
            f"CreatePartUploadURL response missing part_number={part_number}"
        )

    def commit_upload(
        self,
        session_id: str,
        transfer_id: str,
        *,
        sha256: Optional[str] = None,
    ) -> Any:
        """Finalize uploaded parts and start applying them into the workspace."""
        body: Dict[str, Any] = {}
        if sha256 is not None:
            body["sha256"] = sha256
        return self._parse_json(
            self._send(
                "POST",
                self._transfers_path(session_id, transfer_id, "commit"),
                body=body,
            ),
        )

    def get_transfer(self, session_id: str, transfer_id: str) -> Any:
        """Poll transfer status; downloads expose ``download_url`` + ``sha256``."""
        return self._parse_json(
            self._send("GET", self._transfers_path(session_id, transfer_id)),
        )

    def cancel_transfer(
        self,
        session_id: str,
        transfer_id: str,
        *,
        reason: Optional[str] = None,
    ) -> Any:
        """Abort an in-flight transfer (idempotent)."""
        body: Dict[str, Any] = {}
        if reason is not None:
            body["reason"] = reason
        return self._parse_json(
            self._send(
                "POST",
                self._transfers_path(session_id, transfer_id, "cancel"),
                body=body,
            ),
        )

    def wait_transfer(
        self,
        session_id: str,
        transfer_id: str,
        *,
        poll_interval: float = _DEFAULT_POLL_INTERVAL,
        timeout: float = _DEFAULT_POLL_TIMEOUT,
    ) -> Any:
        """Poll :meth:`get_transfer` until ``completed`` or ``failed``."""
        deadline = time.monotonic() + timeout
        while True:
            info = self.get_transfer(session_id, transfer_id)
            status = _field(info, "status")
            if status in ("completed", "failed"):
                if status == "failed":
                    message = _field(info, "error_message") or "transfer failed"
                    raise WorkspaceTransferError(str(message))
                return info
            if time.monotonic() >= deadline:
                raise WorkspaceTransferError(
                    f"transfer {transfer_id!r} timed out after {timeout:g}s "
                    f"(last status={status!r})"
                )
            time.sleep(max(poll_interval, 0.05))

    def workspace_upload(
        self,
        session_id: str,
        *,
        path: str,
        data: UploadData,
        is_archive: bool = False,
        content_sha256: Optional[str] = None,
        poll_interval: float = _DEFAULT_POLL_INTERVAL,
        timeout: float = _DEFAULT_POLL_TIMEOUT,
    ) -> Any:
        """Upload a file/tar into the workspace via staged transfers.

        Uses ``CreateTransfer`` → part PUTs to Spaces → ``CommitUpload`` →
        poll ``GetTransfer`` for all sizes (up to 50 GiB). ``data`` is bytes, a
        filesystem path, or a seekable binary stream. Returns the completed
        transfer record (includes ``bytes_written`` / ``sha256`` when present).
        """
        if not path:
            raise ValueError("path is required")
        content, size, handle = _coerce_upload_content(data)
        try:
            if size > _MAX_TRANSFER_BYTES:
                raise ValueError(
                    f"upload of {size} bytes exceeds the 50 GiB transfer limit"
                )
            created = self.create_transfer(
                session_id,
                direction="upload",
                path=path,
                is_archive=is_archive,
                size_bytes=size,
                sha256=content_sha256,
            )
            transfer_id = _field(created, "transfer_id")
            part_size = int(_field(created, "part_size") or 0)
            if not transfer_id:
                raise WorkspaceTransferError(
                    "CreateTransfer response missing transfer_id"
                )
            if part_size < 1:
                raise WorkspaceTransferError(
                    "CreateTransfer response missing a positive part_size"
                )

            hasher = hashlib.sha256()
            if size == 0:
                # Still need at least one empty part URL? Skip parts; commit only.
                part_url_by_number: Dict[int, str] = {}
            else:
                num_parts = (size + part_size - 1) // part_size
                part_numbers = list(range(1, num_parts + 1))
                batch = self.create_part_upload_urls(
                    session_id, transfer_id, part_numbers=part_numbers
                )
                part_url_by_number = {}
                for entry in _field(batch, "part_urls") or []:
                    n = int(_field(entry, "part_number") or 0)
                    url = _field(entry, "upload_url")
                    if n and url:
                        part_url_by_number[n] = str(url)
                missing = [n for n in part_numbers if n not in part_url_by_number]
                if missing:
                    raise WorkspaceTransferError(
                        f"CreatePartUploadURL missing upload_url for parts {missing}"
                    )

            offset = 0
            part_number = 1
            while offset < size:
                length = min(part_size, size - offset)
                if isinstance(content, (bytes, bytearray)):
                    chunk = bytes(content[offset : offset + length])
                else:
                    chunk = _read_exact(content, length)
                hasher.update(chunk)
                upload_url = part_url_by_number[part_number]
                _http_put_bytes(upload_url, chunk)
                offset += length
                part_number += 1

            digest = content_sha256 or hasher.hexdigest()
            self.commit_upload(session_id, transfer_id, sha256=digest)
            completed = self.wait_transfer(
                session_id,
                transfer_id,
                poll_interval=poll_interval,
                timeout=timeout,
            )
            if _field(completed, "path") is None and hasattr(completed, "__setitem__"):
                completed["path"] = path
            if _field(completed, "bytes_written") is None and hasattr(
                completed, "__setitem__"
            ):
                completed["bytes_written"] = size
            return completed
        except Exception:
            # Best-effort cancel if we already created a transfer.
            transfer_id = locals().get("transfer_id")
            if transfer_id:
                try:
                    self.cancel_transfer(session_id, transfer_id, reason="client_error")
                except Exception:  # noqa: BLE001
                    pass
            raise
        finally:
            if handle is not None:
                handle.close()

    def workspace_download(
        self,
        session_id: str,
        *,
        path: str,
        as_archive: bool = False,
        require_checksum: bool = False,
        poll_interval: float = _DEFAULT_POLL_INTERVAL,
        timeout: float = _DEFAULT_POLL_TIMEOUT,
    ) -> "WorkspaceDownload":
        """Download a workspace file/tar via staged transfers.

        Uses ``CreateTransfer`` (download) → poll ``GetTransfer`` → GET the
        presigned ``download_url``, verifying ``sha256`` from the JSON status.
        """
        if not path:
            raise ValueError("path is required")
        created = self.create_transfer(
            session_id,
            direction="download",
            path=path,
            as_archive=as_archive,
        )
        transfer_id = _field(created, "transfer_id")
        if not transfer_id:
            raise WorkspaceTransferError("CreateTransfer response missing transfer_id")
        try:
            completed = self.wait_transfer(
                session_id,
                transfer_id,
                poll_interval=poll_interval,
                timeout=timeout,
            )
        except Exception:
            try:
                self.cancel_transfer(session_id, transfer_id, reason="client_error")
            except Exception:  # noqa: BLE001
                pass
            raise
        download_url = _field(completed, "download_url")
        if not download_url:
            raise WorkspaceTransferError(
                "completed download transfer is missing download_url"
            )
        size_hint = _field(completed, "bytes_written")
        try:
            size_hint = int(size_hint) if size_hint is not None else None
        except (TypeError, ValueError):
            size_hint = None
        return WorkspaceDownload(
            download_url=str(download_url),
            expected_sha256=_field(completed, "sha256"),
            size_hint=size_hint,
            is_archive=as_archive,
            require_checksum=require_checksum,
            transfer_id=str(transfer_id),
        )


class WorkspaceDownload:
    """Streaming download from a completed staged transfer's ``download_url``.

    Iterating yields body chunks while computing SHA-256; integrity is verified
    against the digest from :meth:`SessionsOperations.get_transfer` once the
    body is fully consumed. Consume fully (iteration, :meth:`read`, or
    :meth:`save`) before trusting the output.
    """

    def __init__(
        self,
        *,
        download_url: str,
        expected_sha256: Optional[str] = None,
        size_hint: Optional[int] = None,
        is_archive: bool = False,
        require_checksum: bool = False,
        transfer_id: Optional[str] = None,
    ):
        self._download_url = download_url
        self._expected_sha256 = expected_sha256
        self._size_hint = size_hint
        self._is_archive = bool(is_archive)
        self._require_checksum = require_checksum
        self.transfer_id = transfer_id
        self.bytes_read = 0

    @property
    def is_archive(self) -> bool:
        """Whether the caller requested a tar archive download."""
        return self._is_archive

    @property
    def size_hint(self) -> Optional[int]:
        """``bytes_written`` from the completed transfer, when known."""
        return self._size_hint

    @property
    def expected_sha256(self) -> Optional[str]:
        """SHA-256 from the completed transfer response (verify after download)."""
        return self._expected_sha256

    def __iter__(self) -> Iterator[bytes]:
        hasher = hashlib.sha256()
        total = 0
        for chunk in _http_get_iter(self._download_url):
            hasher.update(chunk)
            total += len(chunk)
            yield chunk
        self.bytes_read = total
        _verify_transfer_sha256(
            hasher.hexdigest(),
            self._expected_sha256,
            total_bytes=total,
            size_hint=self._size_hint,
            require_checksum=self._require_checksum,
        )

    def read(self) -> bytes:
        """Consume the whole body and return the (verified) bytes."""
        return b"".join(self)

    def save(self, dest: Union[str, "os.PathLike[str]", BinaryIO]) -> int:
        """Stream the body to *dest* (a path or writable binary file).

        Returns the number of bytes written. If verification fails, a
        file opened from a path is removed before re-raising.
        """
        own = isinstance(dest, (str, os.PathLike))
        handle = open(os.fspath(dest), "wb") if own else dest  # type: ignore[arg-type]
        total = 0
        try:
            for chunk in self:
                handle.write(chunk)
                total += len(chunk)
        except WorkspaceTransferError:
            if own:
                handle.close()
                try:
                    os.remove(os.fspath(dest))  # type: ignore[arg-type]
                except OSError:
                    pass
            raise
        finally:
            if own and not handle.closed:
                handle.close()
        return total

    def close(self) -> None:
        return None

    def __enter__(self) -> "WorkspaceDownload":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


__all__ = [
    "SessionConfigUpdateError",
    "SessionsOperations",
    "HarnessEventStream",
    "HarnessStreamError",
    "HistoryPage",
    "WorkspaceDownload",
    "WorkspaceTransferError",
    "UploadData",
    "FORK_MAX_COUNT",
    "session_create_warnings",
    "emit_session_create_warnings",
]
