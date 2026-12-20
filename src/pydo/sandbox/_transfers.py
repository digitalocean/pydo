# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""The parts of ``upload_file`` and ``download_file`` that the sync and async
clients share: reading a local source, writing a destination, planning the
parts, and reading the transfer documents.

Hand-written; preserved across ``make generate``. Nothing here does network
I/O. The sync and async clients (``pydo.custom_sandbox_file_transfers`` and
``pydo.aio.custom_sandbox_file_transfers``) own the calls to the sandbox API and to
Spaces, and use this module for everything else.
"""

import hashlib
import io
import os
import threading
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from ._files import _int, require_path
from .errors import NotFoundError, SandboxError
from .types import _parse_time

#: How many parts are sent at once.
DEFAULT_CONCURRENCY = 4

#: The most part URLs one ``part-upload-urls`` call returns.
PART_URL_BATCH = 1000

#: The most parts a transfer can have.
MAX_PARTS = 10000

#: Times one part is retried before the upload gives up on it.
PART_RETRIES = 3

#: Waits before each retry of a part, a ``429`` or a ``503``.
RETRY_DELAYS = (0.5, 1.0, 2.0)

#: Polls start at ``POLL_FIRST`` seconds apart and grow by ``POLL_FACTOR`` up to
#: ``POLL_MAX``.
POLL_FIRST = 1.0
POLL_FACTOR = 1.5
POLL_MAX = 5.0

#: Bytes hashed, written or streamed at a time.
CHUNK = 1 << 20

#: A presigned URL this close to its expiry is treated as expired, so a part is
#: not started on a URL that dies mid-request.
URL_EXPIRY_MARGIN = 30.0

#: Files of this remaining size and smaller use the direct write route.
DIRECT_MAX_BYTES = 50 * 1024 * 1024

#: ``DOWSSHA1`` + 64 lowercase hex SHA-256 characters + LF.
DIRECT_FOOTER_SIZE = 8 + 64 + 1

DIRECT_FOOTER_MAGIC = b"DOWSSHA1"

#: Statuses from Spaces that are worth sending the same request again.
RETRYABLE_STORAGE_STATUSES = frozenset([408, 429, 500, 502, 503, 504])

#: Statuses of a transfer that will not change again.
FINAL_STATUSES = frozenset(["completed", "failed", "aborted"])


@dataclass(frozen=True)
class FileTransferResult:
    """The outcome of ``upload_file`` or ``download_file``."""

    #: The staged transfer's ID. ``None`` for a direct transfer.
    transfer_id: Optional[str]
    #: Bytes in the file: copied into the sandbox, or written to the destination.
    bytes_written: int
    #: Lowercase hex SHA-256 of those bytes.
    sha256: str


# -- local source ----------------------------------------------------------


class Source:
    """A local file or buffer of known size that several threads can read.

    ``read_at`` always returns exactly ``length`` bytes, or raises when the file
    got shorter than it was when the upload started.
    """

    def __init__(
        self,
        size: int,
        read_at: Callable[[int, int], bytes],
        close: Optional[Callable[[], None]] = None,
    ) -> None:
        self.size = size
        self._read_at = read_at
        self._close = close

    def read_at(self, offset: int, length: int) -> bytes:
        """Reads ``length`` bytes starting ``offset`` bytes into the source."""
        data = self._read_at(offset, length)
        if len(data) != length:
            raise SandboxError(
                "the file changed while it was being uploaded: expected %d bytes at "
                "offset %d, read %d" % (length, offset, len(data))
            )
        return data

    def body(self) -> "SourceBody":
        """A seekable, chunked HTTP request body for the remaining source."""
        return SourceBody(self)

    def sha256(self) -> str:
        """The lowercase hex SHA-256 of the whole source."""
        digest = hashlib.sha256()
        offset = 0
        while offset < self.size:
            chunk = self.read_at(offset, min(CHUNK, self.size - offset))
            digest.update(chunk)
            offset += len(chunk)
        return digest.hexdigest()

    def close(self) -> None:
        """Closes what this source opened. A file the caller passed stays open."""
        if self._close is not None:
            self._close()

    def __enter__(self) -> "Source":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()


class SourceBody(io.RawIOBase):
    """A request body that reads a :class:`Source` only as the transport asks.

    ``seek`` lets the HTTP pipeline restart a failed request without buffering
    the file, and follows the same current-position rules as ``Source``.
    """

    def __init__(self, source: Source) -> None:
        super().__init__()
        self._source = source
        self._position = 0

    def readable(self) -> bool:
        """This body is readable by requests and aiohttp."""
        return True

    def seekable(self) -> bool:
        """This body can rewind for a request retry."""
        return True

    def read(self, length: int = -1) -> bytes:
        """Reads the next chunk, or the rest when ``length`` is negative."""
        self._checkClosed()
        remaining = self._source.size - self._position
        if length is None or length < 0 or length > remaining:
            length = remaining
        if length == 0:
            return b""
        data = self._source.read_at(self._position, length)
        self._position += len(data)
        return data

    def tell(self) -> int:
        """The source-relative position, initially zero."""
        self._checkClosed()
        return self._position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        """Rewinds for an HTTP retry; also supports the usual seek modes."""
        self._checkClosed()
        if whence == io.SEEK_SET:
            target = offset
        elif whence == io.SEEK_CUR:
            target = self._position + offset
        elif whence == io.SEEK_END:
            target = self._source.size + offset
        else:
            raise ValueError("invalid whence")
        if target < 0:
            raise ValueError("negative seek position")
        self._position = min(target, self._source.size)
        return self._position


def _read_fully(read: Callable[[int], bytes], length: int) -> bytes:
    """Calls ``read`` until ``length`` bytes arrive or the data ends."""
    parts: List[bytes] = []
    remaining = length
    while remaining > 0:
        chunk = read(remaining)
        if not chunk:
            break
        if isinstance(chunk, str):
            raise SandboxError("`source` must be opened in binary mode")
        parts.append(chunk)
        remaining -= len(chunk)
    return b"".join(parts)


def open_source(source: Any) -> Source:
    """Opens the thing to upload.

    ``source`` is a path (``str`` or ``os.PathLike``), a bytes-like buffer, or a
    binary file object that can seek, read from its current position to its end.
    """
    if isinstance(source, (bytes, bytearray, memoryview)):
        view = memoryview(source).cast("B")
        return Source(
            len(view), lambda offset, length: bytes(view[offset : offset + length])
        )

    if isinstance(source, (str, os.PathLike)):
        handle = open(source, "rb")  # pylint: disable=consider-using-with
        try:
            size = os.fstat(handle.fileno()).st_size
        except BaseException:
            handle.close()
            raise
        if hasattr(os, "pread"):
            return Source(size, _pread_reader(handle.fileno()), handle.close)
        return Source(size, _locked_reader(handle, 0), handle.close)

    if hasattr(source, "read") and hasattr(source, "seek") and hasattr(source, "tell"):
        base = source.tell()
        size = source.seek(0, io.SEEK_END)
        size = (size if isinstance(size, int) else source.tell()) - base
        source.seek(base)
        return Source(size, _locked_reader(source, base))

    raise SandboxError(
        "`source` must be a path, bytes or a binary file object that can seek"
    )


def _pread_reader(fileno: int) -> Callable[[int, int], bytes]:
    """A ``read_at`` over ``os.pread``: no shared position, so parts read in parallel."""

    def read_at(offset: int, length: int) -> bytes:
        position = [offset]

        def read(count: int) -> bytes:
            chunk = os.pread(fileno, count, position[0])  # type: ignore[attr-defined]
            position[0] += len(chunk)
            return chunk

        return _read_fully(read, length)

    return read_at


def _locked_reader(handle: Any, base: int) -> Callable[[int, int], bytes]:
    """A ``read_at`` for a handle with one shared position: seek and read are one step."""
    lock = threading.Lock()

    def read_at(offset: int, length: int) -> bytes:
        with lock:
            handle.seek(base + offset)
            return _read_fully(handle.read, length)

    return read_at


# -- local destination -----------------------------------------------------


class Sink:
    """Where a download is written.

    A path is written to a sibling ``.part`` file and renamed into place by
    :meth:`commit`, so a failed download never leaves a partial file and never
    replaces an existing one. A file object the caller passed is written as is
    and left open.
    """

    def __init__(
        self,
        handle: Any,
        *,
        path: Optional[str] = None,
        temp: Optional[str] = None,
    ) -> None:
        self._handle = handle
        self._path = path
        self._temp = temp
        self._owned = temp is not None
        self._start: Optional[int] = None
        if not self._owned:
            try:
                self._start = handle.tell() if handle.seekable() else None
            except (AttributeError, OSError, ValueError):
                self._start = None

    def write(self, data: bytes) -> None:
        """Appends ``data``."""
        self._handle.write(data)

    def reset(self) -> None:
        """Throws away what was written, so a failed fetch can start over."""
        try:
            if self._owned:
                self._handle.seek(0)
                self._handle.truncate()
                return
            if self._start is None:
                raise OSError("not seekable")
            self._handle.seek(self._start)
            self._handle.truncate()
        except (AttributeError, OSError, ValueError) as err:
            raise SandboxError(
                "the download failed part way and its destination cannot be rewound "
                "to start over; pass a path or a seekable file"
            ) from err

    def commit(self) -> None:
        """Finishes a successful download."""
        if self._owned:
            self._handle.close()
            os.replace(self._temp, self._path)  # type: ignore[arg-type]
        else:
            flush = getattr(self._handle, "flush", None)
            if flush is not None:
                flush()

    def discard(self) -> None:
        """Removes what a failed download left behind. Never raises."""
        if not self._owned:
            return
        try:
            self._handle.close()
        except OSError:
            pass
        try:
            os.unlink(self._temp)  # type: ignore[arg-type]
        except OSError:
            pass


def open_sink(dest: Any) -> Sink:
    """Opens the download destination: a path, or an object with ``write``."""
    if isinstance(dest, (str, os.PathLike)):
        path = os.fspath(dest)
        temp = "%s.%s.part" % (path, uuid.uuid4().hex[:8])
        handle = open(temp, "xb")  # pylint: disable=consider-using-with
        return Sink(handle, path=path, temp=temp)
    if hasattr(dest, "write"):
        return Sink(dest)
    raise SandboxError("`dest` must be a path or a binary file object")


# -- parts -----------------------------------------------------------------


def part_count(size: int, part_size: int) -> int:
    """How many parts ``size`` bytes make. An empty file is one empty part."""
    return max(1, -(-size // part_size))


def part_range(number: int, size: int, part_size: int) -> Tuple[int, int]:
    """The ``(offset, length)`` of 1-based part ``number``."""
    offset = (number - 1) * part_size
    return offset, max(0, min(part_size, size - offset))


def check_part_size(raw: Any, size: int) -> int:
    """Reads ``part_size`` from the start response and checks it fits the file."""
    part_size = _int(raw)
    if part_size <= 0:
        raise SandboxError("the API response did not include a part size")
    if part_count(size, part_size) > MAX_PARTS:
        raise SandboxError(
            "the file needs more than %d parts at the part size of %d bytes"
            % (MAX_PARTS, part_size)
        )
    return part_size


class PartUrls:
    """The presigned part URLs received so far, with when they expire."""

    def __init__(self) -> None:
        self._urls: Dict[int, Tuple[str, Optional[float]]] = {}

    def add(self, doc: Any) -> None:
        """Takes the ``part_urls`` of a start or ``part-upload-urls`` response."""
        doc = doc if isinstance(doc, dict) else {}
        expires = expires_at(doc.get("expires_at"))
        for item in doc.get("part_urls") or []:
            number = _int(item.get("part_number"))
            url = item.get("upload_url")
            if number > 0 and url:
                self._urls[number] = (url, expires)

    def get(self, number: int, now: float) -> Optional[str]:
        """The URL for a part, or ``None`` when there is none or it is about to expire."""
        entry = self._urls.get(number)
        if entry is None:
            return None
        url, expires = entry
        if expires is not None and expires - now < URL_EXPIRY_MARGIN:
            return None
        return url

    def drop(self, number: int) -> None:
        """Forgets a URL that storage refused."""
        self._urls.pop(number, None)

    def missing(self, numbers: List[int], now: float) -> List[int]:
        """The parts among ``numbers`` that have no usable URL."""
        return [n for n in numbers if self.get(n, now) is None]


def expires_at(raw: Any) -> Optional[float]:
    """An ``expires_at`` timestamp as epoch seconds, or ``None`` when absent."""
    if not raw:
        return None
    try:
        return _parse_time(raw).timestamp()
    except (TypeError, ValueError, AttributeError):
        return None


# -- request bodies and documents ------------------------------------------


def upload_start_body(path: str, size: int, digest: str, is_archive: bool) -> dict:
    """The body of ``POST /files/upload``."""
    body: Dict[str, Any] = {"path": path, "sha256": digest}
    if size:
        body["size_bytes"] = size
    if is_archive:
        body["is_archive"] = True
    return body


def download_start_body(path: str, as_archive: bool) -> dict:
    """The body of ``POST /files/download``."""
    body: Dict[str, Any] = {"path": path}
    if as_archive:
        body["as_archive"] = True
    return body


def require_remote_path(path: Any) -> str:
    """Checks the sandbox path argument."""
    return require_path(path, "remote_path")


def download_total(doc: Any) -> int:
    """The size of a staged download in bytes, or 0 when the API has not said."""
    return _int(doc.get("bytes_written")) if isinstance(doc, dict) else 0


def require_transfer_id(doc: Any) -> str:
    """The ``transfer_id`` of a start response."""
    transfer_id = doc.get("transfer_id") if isinstance(doc, dict) else None
    if not transfer_id:
        raise SandboxError("the API response did not include a transfer ID")
    return transfer_id


def is_completed(doc: Any, kind: str) -> bool:
    """Reads a transfer's status: ``True`` when completed, ``False`` while it runs.

    Raises for a transfer that failed or was canceled, with the API's
    ``error_message`` as is. A download whose path does not exist raises
    :class:`NotFoundError`.
    """
    doc = doc if isinstance(doc, dict) else {}
    status = doc.get("status")
    if status == "completed":
        return True
    if status in ("failed", "aborted"):
        message = doc.get("error_message") or "the %s %s" % (
            kind,
            "failed" if status == "failed" else "was canceled",
        )
        if "file not found" in message.lower():
            raise NotFoundError(message, status=404)
        raise SandboxError(message)
    return False


def require_concurrency(value: Any) -> int:
    """Checks the ``concurrency`` keyword."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SandboxError("`concurrency` must be a positive integer")
    return value


def upload_result(
    doc: Any, transfer_id: str, size: int, digest: str
) -> FileTransferResult:
    """Builds the result of a completed upload and checks the hash the sandbox saw."""
    doc = doc if isinstance(doc, dict) else {}
    reported = doc.get("sha256") or ""
    if reported and reported != digest:
        raise SandboxError(
            "the upload failed its integrity check: SHA-256 %s sent, sandbox has %s"
            % (digest, reported)
        )
    return FileTransferResult(
        transfer_id=transfer_id,
        bytes_written=_int(doc.get("bytes_written")) or size,
        sha256=reported or digest,
    )


def direct_download_payload(body: bytes) -> Tuple[bytes, str]:
    """Strips a direct read's fixed footer and verifies its SHA-256."""
    footer = body[-DIRECT_FOOTER_SIZE:]
    encoded = footer[8:-1]
    if (
        len(body) < DIRECT_FOOTER_SIZE
        or not footer.startswith(DIRECT_FOOTER_MAGIC)
        or not footer.endswith(b"\n")
        or any(byte not in b"0123456789abcdef" for byte in encoded)
    ):
        raise SandboxError(
            "the direct download is truncated or does not have a valid SHA-256 footer"
        )
    payload = body[:-DIRECT_FOOTER_SIZE]
    digest = hashlib.sha256(payload).hexdigest()
    expected = encoded.decode("ascii")
    if digest != expected:
        raise SandboxError(
            f"the download failed its integrity check: SHA-256 {digest}, "
            f"expected {expected}"
        )
    return payload, digest


def download_result(
    doc: Any, transfer_id: str, received: int, digest: str
) -> FileTransferResult:
    """Checks a fetched download against what route 7 reported and builds the result."""
    doc = doc if isinstance(doc, dict) else {}
    expected_size = _int(doc.get("bytes_written"))
    if expected_size and expected_size != received:
        raise SandboxError(
            "the download is incomplete: %d bytes received, expected %d"
            % (received, expected_size)
        )
    expected = doc.get("sha256") or ""
    if expected and expected != digest:
        raise SandboxError(
            "the download failed its integrity check: SHA-256 %s, expected %s"
            % (digest, expected)
        )
    return FileTransferResult(
        transfer_id=transfer_id, bytes_written=received, sha256=digest
    )


# -- waiting ---------------------------------------------------------------


def transfer_retry_delay(attempt: int, err: SandboxError) -> Optional[float]:
    """Seconds to wait before retrying a ``429`` or ``503``, or ``None`` to give up.

    ``attempt`` counts from 0. ``Retry-After`` wins over the default backoff.
    """
    if err.status not in (429, 503) or attempt >= len(RETRY_DELAYS):
        return None
    if err.retry_after is not None:
        return float(err.retry_after)
    return RETRY_DELAYS[attempt]


def part_delay(attempt: int) -> float:
    """Seconds to wait before retry ``attempt`` (from 0) of a part."""
    return RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]


def poll_delay(attempt: int) -> float:
    """Seconds to wait after poll ``attempt`` (from 0)."""
    return min(POLL_FIRST * (POLL_FACTOR**attempt), POLL_MAX)


def stamp(err: BaseException, transfer_id: str) -> None:
    """Records the transfer on a :class:`SandboxError`, for support."""
    if isinstance(err, SandboxError) and err.transfer_id is None:
        err.transfer_id = transfer_id


def report(
    on_progress: Optional[Callable[[int, int], Any]], done: int, total: int
) -> Any:
    """Calls the progress callback. Returns what it returned, which may be awaitable."""
    if on_progress is None:
        return None
    return on_progress(done, total)
