# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""``upload_file`` and ``download_file`` for ``client.sandboxes``.

Hand-written; preserved across ``make generate``. Uploads of at most 50 MiB use
one direct write and larger uploads use the eight staged file transfer routes
of ``/v2/sandboxes/{id}/files``. Downloads try the direct read route first and
use the staged routes only for a clean 413 response. Staged bytes go to and come
from DigitalOcean Spaces through presigned URLs, and the API token is never
sent to Spaces.

.. code-block:: python

    client.sandboxes.upload_file(sandbox_id, "/workspace/data.bin", "data.bin")
    client.sandboxes.download_file(sandbox_id, "/workspace/data.bin", "copy.bin")

The eight routes stay available one by one on the same object
(``post_files_upload``, ``post_files_upload_commit``, ``get_files_download``
and so on) for callers that want their own retry or resume.
"""

import hashlib
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Event
from typing import Any, Callable, Optional

import requests
import urllib3
from requests.adapters import HTTPAdapter
from requests.auth import AuthBase

_LOG = logging.getLogger(__name__)

#: Seconds to connect to Spaces, and to wait for it between bytes.
_STORAGE_TIMEOUT = (10, 120)

#: The most times a request to Spaces is repeated with a fresh URL.
_MAX_URL_REFRESHES = 3

_STORAGE_ERRORS = (requests.RequestException, urllib3.exceptions.HTTPError)


class _NoAuth(AuthBase):  # pylint: disable=too-few-public-methods
    """Sends no credentials, and stops ``requests`` from reading ``~/.netrc``.

    Presigned URLs carry their own signature. Anything else in ``Authorization``
    would leak the API token, or be rejected.
    """

    def __call__(self, r):
        return r


_NO_AUTH = _NoAuth()


class _Stopped(Exception):
    """A part was skipped because the upload is already failing."""


class _Expired(Exception):
    """Spaces refused a presigned URL, usually because it expired."""


class _Retry(Exception):
    """A request to Spaces failed in a way worth repeating."""

    def __init__(self, error: Any) -> None:
        super().__init__(str(error))
        self.error = error


def _lazy():
    """Imports the sandbox helpers on first use.

    ``pydo.sandbox`` imports ``pydo``, and this module is imported while
    ``pydo`` is still loading, so the import cannot be at the top.
    """
    # pylint: disable=import-outside-toplevel
    from pydo.sandbox import _transfers, _transport, errors

    return _transfers, _transport, errors


def _api(
    operation: Callable[..., Any], *args: Any, retry: bool = True, **options: Any
) -> Any:
    """Calls one route. A ``429`` or ``503`` is retried with backoff.

    The HTTP pipeline also retries a ``POST`` answered 500, 502, 503 or 504. That
    would run on top of this retry and could create a second transfer after a 500
    the server had already acted on, so the ``POST`` routes pass
    ``retry_status=0`` and this function is the only retry.
    """
    transfer, transport, errors = _lazy()
    attempt = 0
    while True:
        try:
            return transport.call(operation, *args, **options) or {}
        except errors.SandboxError as err:
            delay = transfer.transfer_retry_delay(attempt, err) if retry else None
            if delay is None:
                raise
            attempt += 1
            time.sleep(delay)


def _direct(
    operation: Callable[..., Any], *args: Any, retry_network: bool = False
) -> Any:
    """Calls a direct binary route with bounded status and write retries."""
    transfer, _, errors = _lazy()
    attempt = 0
    while True:
        try:
            return operation(*args)
        except errors.SandboxError as err:
            delay = transfer.transfer_retry_delay(attempt, err)
            if (
                delay is None
                and retry_network
                and err.status == 0
                and attempt < len(transfer.RETRY_DELAYS)
            ):
                delay = transfer.part_delay(attempt)
            if delay is None:
                raise
            attempt += 1
            time.sleep(delay)


def _cancel(operation: Callable[..., Any], sandbox_id: str, transfer_id: str) -> None:
    """Cancels a transfer once, best effort. Canceling a finished one is harmless."""
    try:
        _api(operation, sandbox_id, transfer_id, {}, retry=False, retry_total=0)
    except Exception as err:  # pylint: disable=broad-except
        _LOG.debug("could not cancel file transfer %s: %s", transfer_id, err)


def _wait(
    operation: Callable[..., Any], sandbox_id: str, transfer_id: str, kind: str
) -> Any:
    """Polls a transfer until it completes, and raises if it failed or was canceled."""
    transfer, _, _ = _lazy()
    attempt = 0
    while True:
        doc = _api(operation, sandbox_id, transfer_id)
        if transfer.is_completed(doc, kind):
            return doc
        time.sleep(transfer.poll_delay(attempt))
        attempt += 1


def _storage_session(workers: int) -> requests.Session:
    """A session for Spaces with a connection pool as wide as the upload."""
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=workers, pool_maxsize=workers, max_retries=0)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _put_part(
    session: requests.Session,
    url: str,
    src: Any,
    offset: int,
    length: int,
    stop: Event,
) -> Optional[str]:
    """Sends one part to its presigned URL.

    Returns ``None`` when it was stored, or ``"expired"`` when Spaces refused the
    URL and a fresh one is needed. Retries what is worth retrying.
    """
    transfer, _, errors = _lazy()
    data = src.read_at(offset, length)
    attempt = 0
    while True:
        if stop.is_set():
            raise _Stopped()
        failure = None
        try:
            response = session.put(
                url, data=data, timeout=_STORAGE_TIMEOUT, auth=_NO_AUTH
            )
        except _STORAGE_ERRORS as err:
            failure = errors.SandboxError(
                "could not send a part to storage: " + " ".join(str(err).split())[:200]
            )
        else:
            status = response.status_code
            response.close()
            if 200 <= status < 300:
                return None
            if status == 403:
                return "expired"
            failure = errors.SandboxError(
                "storage refused a part (HTTP %d)" % status, status=status
            )
            if status not in transfer.RETRYABLE_STORAGE_STATUSES:
                raise failure
        if attempt >= transfer.PART_RETRIES:
            raise failure
        time.sleep(transfer.part_delay(attempt))
        attempt += 1


def _send_parts(
    ops: Any,
    sandbox_id: str,
    transfer_id: str,
    started: Any,
    src: Any,
    workers: int,
    on_progress: Optional[Callable[[int, int], Any]],
) -> None:
    """Sends every part, ``workers`` at a time, in windows of at most 1000 parts.

    Part URLs come inline from the start call for up to 1000 parts and from
    ``part-upload-urls`` after that. A part whose URL storage refuses (it
    expired) goes back for a fresh one.
    """
    transfer, _, errors = _lazy()
    part_size = transfer.check_part_size(started.get("part_size"), src.size)
    urls = transfer.PartUrls()
    urls.add(started)
    pending = list(range(1, transfer.part_count(src.size, part_size) + 1))
    sent = 0
    stalled = 0
    stop = Event()
    with _storage_session(workers) as session, ThreadPoolExecutor(
        max_workers=workers
    ) as pool:
        while pending:
            window = pending[: transfer.PART_URL_BATCH]
            missing = urls.missing(window, time.time())
            if missing:
                urls.add(
                    _api(
                        ops.post_files_upload_part_upload_urls,
                        sandbox_id,
                        transfer_id,
                        {"part_numbers": missing},
                        retry_status=0,
                    )
                )
            futures = {}
            expired = []
            try:
                for number in window:
                    url = urls.get(number, time.time())
                    if url is None:
                        raise errors.SandboxError(
                            "the API did not return an upload URL for part %d" % number
                        )
                    offset, length = transfer.part_range(number, src.size, part_size)
                    futures[
                        pool.submit(_put_part, session, url, src, offset, length, stop)
                    ] = (number, length)
                for future in as_completed(futures):
                    number, length = futures[future]
                    if future.result() == "expired":
                        urls.drop(number)
                        expired.append(number)
                        continue
                    sent += length
                    transfer.report(on_progress, sent, src.size)
            except BaseException:
                stop.set()
                for future in futures:
                    future.cancel()
                raise
            stalled = stalled + 1 if len(expired) == len(window) else 0
            if stalled >= _MAX_URL_REFRESHES:
                raise errors.SandboxError(
                    "storage keeps refusing the upload URLs; try the upload again"
                )
            pending = sorted(expired) + pending[len(window) :]


def _get_once(
    session: requests.Session, url: str, sink: Any, total: int, on_progress: Any
):
    """Fetches the file once, hashing as it writes. Returns ``(sha256, bytes)``."""
    transfer, _, errors = _lazy()
    try:
        response = session.get(
            url, stream=True, timeout=_STORAGE_TIMEOUT, auth=_NO_AUTH
        )
    except _STORAGE_ERRORS as err:
        raise _Retry(
            errors.SandboxError(
                "could not fetch the file from storage: "
                + " ".join(str(err).split())[:200]
            )
        ) from err
    try:
        status = response.status_code
        if status == 403:
            raise _Expired()
        if status >= 400:
            error = errors.SandboxError(
                "storage refused the download (HTTP %d)" % status, status=status
            )
            if status in transfer.RETRYABLE_STORAGE_STATUSES:
                raise _Retry(error)
            raise error
        digest = hashlib.sha256()
        received = 0
        try:
            # decode_content=False: the bytes are the file as stored, whatever
            # transfer encoding Spaces applied.
            for chunk in response.raw.stream(transfer.CHUNK, decode_content=False):
                digest.update(chunk)
                sink.write(chunk)
                received += len(chunk)
                transfer.report(on_progress, received, total)
        except _STORAGE_ERRORS as err:
            raise _Retry(
                errors.SandboxError(
                    "the download from storage broke off: "
                    + " ".join(str(err).split())[:200]
                )
            ) from err
        return digest.hexdigest(), received
    finally:
        response.close()


def _fetch(
    ops: Any,
    sandbox_id: str,
    transfer_id: str,
    doc: Any,
    sink: Any,
    on_progress: Optional[Callable[[int, int], Any]],
) -> Any:
    """Streams the download URL into ``sink`` and checks the result.

    A URL that expired gets a fresh one from route 7. A broken connection starts
    the fetch over.
    """
    transfer, _, errors = _lazy()
    total = transfer.download_total(doc)
    retries = 0
    refreshes = 0
    with _storage_session(1) as session:
        while True:
            url = doc.get("download_url")
            if not url:
                raise errors.SandboxError(
                    "the API response did not include a download URL"
                )
            try:
                digest, received = _get_once(session, url, sink, total, on_progress)
                break
            except _Expired:
                if refreshes >= _MAX_URL_REFRESHES:
                    raise errors.SandboxError(
                        "storage keeps refusing the download URL; try the download again"
                    ) from None
                refreshes += 1
                sink.reset()
                doc = _wait(ops.get_files_download, sandbox_id, transfer_id, "download")
            except _Retry as err:
                if retries >= transfer.PART_RETRIES:
                    raise err.error from None
                time.sleep(transfer.part_delay(retries))
                retries += 1
                sink.reset()
    return transfer.download_result(doc, transfer_id, received, digest)


class SandboxFileTransfersMixin:  # pylint: disable=too-few-public-methods
    """Adds ``upload_file`` and ``download_file`` to ``SandboxesOperations``."""

    def upload_file(
        self,
        sandbox_id: str,
        remote_path: str,
        source: Any,
        *,
        is_archive: bool = False,
        concurrency: int = 4,
        on_progress: Optional[Callable[[int, int], Any]] = None,
    ):  # pylint: disable=too-many-locals
        """Uploads a file of up to 50 GiB into a sandbox.

        A source with at most 50 MiB remaining is streamed to the direct write
        route in one request. A larger source is sent to Spaces in parts on the
        staged route, committed, and polled until the sandbox has the file. A
        failed staged transfer is canceled so it holds no storage.

        :param sandbox_id: The sandbox to upload into.
        :param remote_path: Where to write the file in the sandbox. With
            ``is_archive`` it is the directory to extract the archive into.
        :param source: A local path (``str`` or ``os.PathLike``), bytes, or a
            binary file object that can seek. A file object is read from its
            current position to its end and is left open.
        :keyword is_archive: ``source`` is a tar archive to extract at
            ``remote_path``. It is passed through, not built here.
        :keyword concurrency: How many parts are sent at once on the staged
            route. Default 4. At the default part size each one holds up to
            16 MiB in memory.
        :keyword on_progress: Called as ``on_progress(sent_bytes, total_bytes)``
            from the calling thread after a direct write, or each time a staged
            part is stored.
        :return: A :class:`~pydo.sandbox.FileTransferResult`. Its ``transfer_id``
            is ``None`` for a direct write.
        :raises ~pydo.sandbox.SandboxError: The transfer failed. A staged
            error's ``transfer_id`` names it for support. A failed import reports
            the API's own ``error_message``.
        """
        transfer, transport, _ = _lazy()
        path = transfer.require_remote_path(remote_path)
        workers = transfer.require_concurrency(concurrency)
        with transfer.open_source(source) as src:
            digest = src.sha256()
            if src.size <= transfer.DIRECT_MAX_BYTES:
                _direct(
                    transport.write_direct,
                    self._client,  # pylint: disable=protected-access
                    sandbox_id,
                    path,
                    src,
                    digest,
                    is_archive,
                    retry_network=True,
                )
                transfer.report(on_progress, src.size, src.size)
                return transfer.FileTransferResult(
                    transfer_id=None, bytes_written=src.size, sha256=digest
                )
            started = _api(
                self.post_files_upload,  # type: ignore[attr-defined]
                sandbox_id,
                transfer.upload_start_body(path, src.size, digest, is_archive),
                retry_status=0,
            )
            transfer_id = transfer.require_transfer_id(started)
            try:
                _send_parts(
                    self, sandbox_id, transfer_id, started, src, workers, on_progress
                )
                _api(
                    self.post_files_upload_commit,  # type: ignore[attr-defined]
                    sandbox_id,
                    transfer_id,
                    {"sha256": digest},
                    retry_status=0,
                )
                doc = _wait(
                    self.get_files_upload,  # type: ignore[attr-defined]
                    sandbox_id,
                    transfer_id,
                    "upload",
                )
                return transfer.upload_result(doc, transfer_id, src.size, digest)
            except BaseException as err:
                _cancel(
                    self.post_files_upload_cancel,  # type: ignore[attr-defined]
                    sandbox_id,
                    transfer_id,
                )
                transfer.stamp(err, transfer_id)
                raise

    def download_file(
        self,
        sandbox_id: str,
        remote_path: str,
        dest: Any,
        *,
        as_archive: bool = False,
        on_progress: Optional[Callable[[int, int], Any]] = None,
    ):  # pylint: disable=too-many-locals
        """Downloads a file of up to 50 GiB from a sandbox.

        For a regular file, tries the direct read route first, without a
        preliminary stat. Only a clean 413 response falls back to the staged
        route. Archive downloads always use the staged route because their
        final size is not known before streaming. A direct response is buffered
        (at most 50 MiB), its fixed footer is removed, and its SHA-256 is
        checked before any payload is written. The staged route streams the
        larger file from Spaces while checking its SHA-256. A failed download
        leaves no partial file behind.

        :param sandbox_id: The sandbox to download from.
        :param remote_path: The file or directory in the sandbox.
        :param dest: A local path (``str`` or ``os.PathLike``), or a binary file
            object. A path is written to a temporary file next to it and renamed
            into place when the download is complete and checked. A file object
            is left open.
        :keyword as_archive: Download ``remote_path`` as a tar archive. Required
            for a directory. Uses the staged route; the archive is written as
            is, not unpacked.
        :keyword on_progress: Called as ``on_progress(received_bytes,
            total_bytes)`` from the calling thread as the bytes arrive.
        :return: A :class:`~pydo.sandbox.FileTransferResult`. Its ``transfer_id``
            is ``None`` for a direct read.
        :raises ~pydo.sandbox.NotFoundError: ``remote_path`` does not exist.
        :raises ~pydo.sandbox.SandboxError: The transfer failed, or the bytes did
            not match their SHA-256.
        """
        transfer, transport, errors = _lazy()
        path = transfer.require_remote_path(remote_path)
        sink = transfer.open_sink(dest)
        transfer_id = None
        try:
            if not as_archive:
                try:
                    body = _direct(
                        transport.read_direct,
                        self._client,  # pylint: disable=protected-access
                        sandbox_id,
                        path,
                        as_archive,
                    )
                except errors.TooLargeError:
                    pass  # Only a clean oversized response selects the staged route.
                else:
                    payload, digest = transfer.direct_download_payload(body)
                    if payload:
                        for offset in range(0, len(payload), transfer.CHUNK):
                            chunk = payload[offset : offset + transfer.CHUNK]
                            sink.write(chunk)
                            transfer.report(
                                on_progress, offset + len(chunk), len(payload)
                            )
                    else:
                        transfer.report(on_progress, 0, 0)
                    sink.commit()
                    return transfer.FileTransferResult(
                        transfer_id=None, bytes_written=len(payload), sha256=digest
                    )
            started = _api(
                self.post_files_download,  # type: ignore[attr-defined]
                sandbox_id,
                transfer.download_start_body(path, as_archive),
                retry_status=0,
            )
            transfer_id = transfer.require_transfer_id(started)
            doc = _wait(
                self.get_files_download,  # type: ignore[attr-defined]
                sandbox_id,
                transfer_id,
                "download",
            )
            result = _fetch(self, sandbox_id, transfer_id, doc, sink, on_progress)
            sink.commit()
            return result
        except BaseException as err:
            sink.discard()
            if transfer_id is not None:
                _cancel(
                    self.post_files_download_cancel,  # type: ignore[attr-defined]
                    sandbox_id,
                    transfer_id,
                )
                transfer.stamp(err, transfer_id)
            raise
