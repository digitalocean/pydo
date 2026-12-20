# pylint: disable=missing-function-docstring,too-many-instance-attributes
# pylint: disable=too-many-return-statements,too-few-public-methods
"""A fake of the sandbox staged file transfer routes and the Spaces URLs.

One transport-agnostic class, :class:`FakeTransfers`, answers every request;
``attach_sync`` wires it into ``responses`` and ``attach_async`` into
``aioresponses``. Tests set the ``*_script`` knobs to make a call fail a
given number of times, then read ``requests`` to see what was sent.
"""

import hashlib
import json
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

API = "https://sandbox.test"
SPACES = "https://spaces.test"

FAR_FUTURE = "2099-01-01T00:00:00Z"
LONG_AGO = "2001-01-01T00:00:00Z"


@dataclass
class Req:
    """One request the fake received."""

    method: str
    url: str
    headers: Dict[str, str]
    body: Any = None

    @property
    def path(self) -> str:
        return urlparse(self.url).path

    @property
    def host(self) -> str:
        parsed = urlparse(self.url)
        return f"{parsed.scheme}://{parsed.netloc}"

    @property
    def version(self) -> Optional[str]:
        return (parse_qs(urlparse(self.url).query).get("v") or [None])[0]

    @property
    def query(self) -> Dict[str, str]:
        return {
            key: values[0] for key, values in parse_qs(urlparse(self.url).query).items()
        }


def _body_bytes(body: Any) -> bytes:
    if body is None:
        return b""
    if isinstance(body, bytes):
        return body
    if isinstance(body, str):
        return body.encode()
    if hasattr(body, "read"):
        return body.read()
    return b"".join(body)


def _json(status: int, doc: Any, headers: Optional[Dict[str, str]] = None):
    out = {"Content-Type": "application/json"}
    out.update(headers or {})
    return status, out, json.dumps(doc).encode("utf-8")


def api_error(status: int, message: str, headers: Optional[Dict[str, str]] = None):
    reason = {
        400: "invalid_argument",
        404: "not_found",
        413: "too_large",
        429: "rate_limited",
        503: "service_unavailable",
    }.get(status, "internal")
    return _json(
        status, {"id": reason, "message": message, "request_id": "req-1"}, headers
    )


@dataclass
class FakeTransfers:
    """The eight routes of ``/v2/sandboxes/{id}/files`` for one sandbox."""

    sandbox_id: str = "sb-1"
    upload_id: str = "up-1"
    download_id: str = "dl-1"
    #: Bytes per part the start response asks for.
    part_size: int = 4
    #: Start returns part URLs inline only for files of at most this many parts.
    inline_limit: int = 1000
    expires_at: str = FAR_FUTURE
    #: What a download serves.
    payload: bytes = b""

    #: Statuses (or exceptions) to answer with, first one first, before the
    #: normal answer. A value is a status int, an ``(int, message)`` pair, or an
    #: exception to raise.
    start_script: List[Any] = field(default_factory=list)
    commit_script: List[Any] = field(default_factory=list)
    put_script: Dict[int, List[Any]] = field(default_factory=dict)
    download_start_script: List[Any] = field(default_factory=list)
    get_script: List[Any] = field(default_factory=list)
    write_script: List[Any] = field(default_factory=list)
    read_script: List[Any] = field(default_factory=list)

    #: Direct upload bytes and an optional unmodified direct read body.
    direct_upload: bytes = b""
    direct_read_body: Optional[bytes] = None

    #: Polls answered ``in_progress`` before the final answer.
    upload_polls_before_final: int = 1
    download_polls_before_final: int = 1
    #: Merged over the final poll answer, e.g. a ``failed`` status.
    final_upload: Dict[str, Any] = field(default_factory=dict)
    final_download: Dict[str, Any] = field(default_factory=dict)

    requests: List[Req] = field(default_factory=list)
    parts: Dict[int, bytes] = field(default_factory=dict)
    url_version: int = 0

    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self._upload_polls = 0
        self._download_polls = 0

    # -- what a test reads ----------------------------------------------

    @property
    def base(self) -> str:
        return f"{API}/v2/sandboxes/{self.sandbox_id}/files"

    def api_requests(self) -> List[Req]:
        return [r for r in self.requests if r.host == API]

    def storage_requests(self) -> List[Req]:
        return [r for r in self.requests if r.host == SPACES]

    def calls(self, method: str, suffix: str) -> List[Req]:
        return [
            r
            for r in self.api_requests()
            if r.method == method and r.path.endswith(suffix)
        ]

    def uploaded(self) -> bytes:
        return b"".join(self.parts[n] for n in sorted(self.parts))

    # -- the fake itself ------------------------------------------------

    def dispatch(self, method: str, url: str, body: Any, headers: Any):
        """Answers one request. Returns ``(status, headers, body_bytes)``."""
        req = Req(method, url, dict(headers or {}), body)
        with self._lock:
            self.requests.append(req)
            if req.host == SPACES:
                return self._storage(req)
            return self._api(req)

    def _scripted(self, script: List[Any]):
        if not script:
            return None
        step = script.pop(0)
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, tuple):
            return api_error(step[0], step[1])
        return api_error(step, "scripted failure") if step != 200 else None

    def _urls(self, numbers: List[int]) -> List[Dict[str, Any]]:
        self.url_version += 1
        return [
            {
                "part_number": n,
                "upload_url": f"{SPACES}/up/{n}?v={self.url_version}",
            }
            for n in numbers
        ]

    def _api(self, req: Req):  # pylint: disable=too-many-branches
        prefix = f"/v2/sandboxes/{self.sandbox_id}/files/"
        if not req.path.startswith(prefix):
            return api_error(404, "sandbox not found")
        route = req.path[len(prefix) :]

        if route == "write" and req.method == "POST":
            failed = self._scripted(self.write_script)
            if failed:
                return failed
            self.direct_upload = _body_bytes(req.body)
            return 200, {"Content-Type": "application/octet-stream"}, b""

        if route == "read" and req.method == "GET":
            failed = self._scripted(self.read_script)
            if failed:
                return failed
            body = self.direct_read_body
            if body is None:
                footer = b"DOWSSHA1" + hashlib.sha256(self.payload).hexdigest().encode()
                body = self.payload + footer + b"\n"
            return 200, {"Content-Type": "application/octet-stream"}, body

        doc = json.loads(req.body) if req.body else {}

        if route == "upload" and req.method == "POST":
            failed = self._scripted(self.start_script)
            if failed:
                return failed
            size = int(doc.get("size_bytes") or 0)
            count = max(1, -(-size // self.part_size))
            out = {
                "transfer_id": self.upload_id,
                "status": "pending",
                "part_size": str(self.part_size),
                "expires_at": self.expires_at,
            }
            if count <= self.inline_limit:
                out["part_urls"] = self._urls(list(range(1, count + 1)))
            return _json(201, out)

        upload = f"upload/{self.upload_id}"
        if route == upload + "/part-upload-urls" and req.method == "POST":
            return _json(
                200,
                {
                    "transfer_id": self.upload_id,
                    "part_urls": self._urls(doc["part_numbers"]),
                    "expires_at": FAR_FUTURE,
                },
            )
        if route == upload + "/commit" and req.method == "POST":
            failed = self._scripted(self.commit_script)
            if failed:
                return failed
            return _json(202, {"transfer_id": self.upload_id, "status": "in_progress"})
        if route == upload and req.method == "GET":
            self._upload_polls += 1
            if self._upload_polls <= self.upload_polls_before_final:
                return _json(
                    200, {"transfer_id": self.upload_id, "status": "in_progress"}
                )
            out = {
                "transfer_id": self.upload_id,
                "status": "completed",
                "bytes_written": str(len(self.uploaded())),
                "sha256": hashlib.sha256(self.uploaded()).hexdigest(),
            }
            out.update(self.final_upload)
            return _json(200, out)
        if route == upload + "/cancel" and req.method == "POST":
            return _json(
                200,
                {"transfer_id": self.upload_id, "aborted": True, "status": "aborted"},
            )

        if route == "download" and req.method == "POST":
            failed = self._scripted(self.download_start_script)
            if failed:
                return failed
            return _json(202, {"transfer_id": self.download_id, "status": "pending"})
        down = f"download/{self.download_id}"
        if route == down and req.method == "GET":
            self._download_polls += 1
            if self._download_polls <= self.download_polls_before_final:
                return _json(
                    200, {"transfer_id": self.download_id, "status": "in_progress"}
                )
            self.url_version += 1
            out = {
                "transfer_id": self.download_id,
                "status": "completed",
                "bytes_written": str(len(self.payload)),
                "sha256": hashlib.sha256(self.payload).hexdigest(),
                "download_url": f"{SPACES}/dl/file?v={self.url_version}",
                "expires_at": self.expires_at,
            }
            out.update(self.final_download)
            return _json(200, out)
        if route == down + "/cancel" and req.method == "POST":
            return _json(
                200,
                {
                    "transfer_id": self.download_id,
                    "aborted": True,
                    "status": "aborted",
                },
            )
        return api_error(404, f"no such route: {req.method} {route}")

    def _storage(self, req: Req):
        if req.method == "PUT":
            number = int(re.match(r"^/up/(\d+)$", req.path).group(1))
            step = (self.put_script.get(number) or [200]).pop(0)
            if isinstance(step, BaseException):
                raise step
            if step != 200:
                return step, {}, b"<Error>refused</Error>"
            self.parts[number] = bytes(req.body or b"")
            return 200, {"ETag": '"etag"'}, b""
        if req.method == "GET":
            step = self.get_script.pop(0) if self.get_script else 200
            if isinstance(step, BaseException):
                raise step
            if step != 200:
                return step, {}, b"<Error>refused</Error>"
            return 200, {"Content-Type": "application/octet-stream"}, self.payload
        return 405, {}, b""


def attach_sync(rsps, fake: FakeTransfers) -> FakeTransfers:
    """Routes every sandbox API and Spaces request of ``responses`` to ``fake``."""

    def callback(request):
        return fake.dispatch(request.method, request.url, request.body, request.headers)

    for method in ("GET", "POST", "PUT"):
        rsps.add_callback(
            method, re.compile(r"^https://(sandbox|spaces)\.test/"), callback=callback
        )
    return fake


def attach_async(mock, fake: FakeTransfers) -> FakeTransfers:
    """Routes every sandbox API and Spaces request of ``aioresponses`` to ``fake``."""
    # pylint: disable=import-outside-toplevel
    from aioresponses import CallbackResult

    def handler(method):
        def callback(url, **kwargs):
            body = kwargs.get("data")
            if body is None and kwargs.get("json") is not None:
                body = json.dumps(kwargs["json"])
            status, headers, content = fake.dispatch(
                method, str(url), body, kwargs.get("headers")
            )
            return CallbackResult(
                status=status,
                body=content,
                headers=headers,
                content_type=headers.get("Content-Type", "application/octet-stream"),
            )

        return callback

    pattern = re.compile(r"^https://(sandbox|spaces)\.test/")
    for method in ("GET", "POST", "PUT"):
        mock.add(pattern, method=method, callback=handler(method), repeat=True)
    return fake
