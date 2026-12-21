# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""``upload_file`` and ``download_file`` for the async ``client.sandboxes``.

Hand-written; preserved across ``make generate``. The async twin of
:mod:`pydo.custom_sandbox_file_transfers`, which documents the flow. Parts go to
Spaces with ``aiohttp``, so this needs the ``aio`` extra, as the async client
does. File reads and writes run in the default executor so they do not block
the event loop.

.. code-block:: python

    await client.sandboxes.upload_file(sandbox_id, "/workspace/data.bin", "data.bin")
    await client.sandboxes.download_file(sandbox_id, "/workspace/data.bin", "copy.bin")
"""

import asyncio
import hashlib
import inspect
import logging
import time
from typing import Any, Callable, Optional

from pydo.custom_sandbox_file_transfers import (
    _MAX_URL_REFRESHES,
    _Expired,
    _lazy,
    _Retry,
    _Stopped,
)

_LOG = logging.getLogger(__name__)


def _aio():
    """The async transport and ``aiohttp``, imported on first use."""
    # pylint: disable=import-outside-toplevel
    import aiohttp
    from pydo.aio.sandbox import _transport

    return aiohttp, _transport


async def _run(function: Callable[..., Any], *args: Any) -> Any:
    """Runs blocking file I/O off the event loop."""
    return await asyncio.get_running_loop().run_in_executor(None, function, *args)


async def _report(on_progress: Any, done: int, total: int) -> None:
    """Calls the progress callback, which may be a coroutine function."""
    transfer, _, _ = _lazy()
    result = transfer.report(on_progress, done, total)
    if inspect.isawaitable(result):
        await result


async def _api(
    operation: Callable[..., Any], *args: Any, retry: bool = True, **options: Any
) -> Any:
    """Calls one route. A ``429`` or ``503`` is retried with backoff.

    The ``POST`` routes pass ``retry_status=0`` so the HTTP pipeline does not
    retry them as well; see the sync twin for why.
    """
    transfer, _, errors = _lazy()
    _, transport = _aio()
    attempt = 0
    while True:
        try:
            return await transport.call(operation, *args, **options) or {}
        except errors.SandboxError as err:
            delay = transfer.transfer_retry_delay(attempt, err) if retry else None
            if delay is None:
                raise
            attempt += 1
            await asyncio.sleep(delay)


async def _direct(
    operation: Callable[..., Any], *args: Any, retry_network: bool = False
) -> Any:
    """Calls a direct binary route with bounded status and write retries."""
    transfer, _, errors = _lazy()
    attempt = 0
    while True:
        try:
            return await operation(*args)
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
            await asyncio.sleep(delay)


async def _cancel(
    operation: Callable[..., Any], sandbox_id: str, transfer_id: str
) -> None:
    """Cancels a transfer once, best effort. Canceling a finished one is harmless."""
    try:
        await _api(operation, sandbox_id, transfer_id, {}, retry=False, retry_total=0)
    except Exception as err:  # pylint: disable=broad-except
        _LOG.debug("could not cancel file transfer %s: %s", transfer_id, err)


async def _wait(
    operation: Callable[..., Any], sandbox_id: str, transfer_id: str, kind: str
) -> Any:
    """Polls a transfer until it completes, and raises if it failed or was canceled."""
    transfer, _, _ = _lazy()
    attempt = 0
    while True:
        doc = await _api(operation, sandbox_id, transfer_id)
        if transfer.is_completed(doc, kind):
            return doc
        await asyncio.sleep(transfer.poll_delay(attempt))
        attempt += 1


def _storage_session(workers: int) -> Any:
    """A session for Spaces. It carries no credentials and does not decode bodies."""
    aiohttp, _ = _aio()
    return aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(limit=workers),
        timeout=aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=120),
        auto_decompress=False,
    )


async def _put_part(
    session: Any,
    url: str,
    src: Any,
    number: int,
    offset: int,
    length: int,
    gate: asyncio.Semaphore,
    stop: asyncio.Event,
):
    """Sends one part. Returns ``(number, length, None)`` when stored, or
    ``(number, length, "expired")`` when Spaces refused the URL."""
    aiohttp, _ = _aio()
    transfer, _, errors = _lazy()
    async with gate:
        data = await _run(src.read_at, offset, length)
        attempt = 0
        while True:
            if stop.is_set():
                raise _Stopped()
            failure = None
            try:
                async with session.put(url, data=data) as response:
                    status = response.status
            except (aiohttp.ClientError, asyncio.TimeoutError) as err:
                failure = errors.SandboxError(
                    "could not send a part to storage: "
                    + " ".join(str(err).split())[:200]
                )
            else:
                if 200 <= status < 300:
                    return number, length, None
                if status == 403:
                    return number, length, "expired"
                failure = errors.SandboxError(
                    "storage refused a part (HTTP %d)" % status, status=status
                )
                if status not in transfer.RETRYABLE_STORAGE_STATUSES:
                    raise failure
            if attempt >= transfer.PART_RETRIES:
                raise failure
            await asyncio.sleep(transfer.part_delay(attempt))
            attempt += 1


async def _send_parts(
    ops: Any,
    sandbox_id: str,
    transfer_id: str,
    started: Any,
    src: Any,
    workers: int,
    on_progress: Any,
) -> None:
    """Sends every part, ``workers`` at a time. See the sync twin for the rules."""
    # pylint: disable=too-many-locals
    transfer, _, errors = _lazy()
    part_size = transfer.check_part_size(started.get("part_size"), src.size)
    urls = transfer.PartUrls()
    urls.add(started)
    pending = list(range(1, transfer.part_count(src.size, part_size) + 1))
    gate = asyncio.Semaphore(workers)
    stop = asyncio.Event()
    sent = 0
    stalled = 0
    async with _storage_session(workers) as session:
        while pending:
            window = pending[: transfer.PART_URL_BATCH]
            missing = urls.missing(window, time.time())
            if missing:
                urls.add(
                    await _api(
                        ops.post_files_upload_part_upload_urls,
                        sandbox_id,
                        transfer_id,
                        {"part_numbers": missing},
                        retry_status=0,
                    )
                )
            tasks = []
            expired = []
            try:
                for number in window:
                    url = urls.get(number, time.time())
                    if url is None:
                        raise errors.SandboxError(
                            "the API did not return an upload URL for part %d" % number
                        )
                    offset, length = transfer.part_range(number, src.size, part_size)
                    tasks.append(
                        asyncio.ensure_future(
                            _put_part(
                                session, url, src, number, offset, length, gate, stop
                            )
                        )
                    )
                for finished in asyncio.as_completed(tasks):
                    number, length, outcome = await finished
                    if outcome == "expired":
                        urls.drop(number)
                        expired.append(number)
                        continue
                    sent += length
                    await _report(on_progress, sent, src.size)
            except BaseException:
                stop.set()
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
            stalled = stalled + 1 if len(expired) == len(window) else 0
            if stalled >= _MAX_URL_REFRESHES:
                raise errors.SandboxError(
                    "storage keeps refusing the upload URLs; try the upload again"
                )
            pending = sorted(expired) + pending[len(window) :]


async def _get_once(session: Any, url: str, sink: Any, total: int, on_progress: Any):
    """Fetches the file once, hashing as it writes. Returns ``(sha256, bytes)``."""
    aiohttp, _ = _aio()
    transfer, _, errors = _lazy()
    digest = hashlib.sha256()
    received = 0
    try:
        async with session.get(url) as response:
            status = response.status
            if status == 403:
                raise _Expired()
            if status >= 400:
                error = errors.SandboxError(
                    "storage refused the download (HTTP %d)" % status, status=status
                )
                if status in transfer.RETRYABLE_STORAGE_STATUSES:
                    raise _Retry(error)
                raise error
            async for chunk in response.content.iter_chunked(transfer.CHUNK):
                digest.update(chunk)
                await _run(sink.write, chunk)
                received += len(chunk)
                await _report(on_progress, received, total)
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise _Retry(
            errors.SandboxError(
                "the download from storage failed: " + " ".join(str(err).split())[:200]
            )
        ) from err
    return digest.hexdigest(), received


async def _fetch(
    ops: Any,
    sandbox_id: str,
    transfer_id: str,
    doc: Any,
    sink: Any,
    on_progress: Any,
) -> Any:
    """Streams the download URL into ``sink`` and checks the result."""
    transfer, _, errors = _lazy()
    total = transfer.download_total(doc)
    retries = 0
    refreshes = 0
    async with _storage_session(1) as session:
        while True:
            url = doc.get("download_url")
            if not url:
                raise errors.SandboxError(
                    "the API response did not include a download URL"
                )
            try:
                digest, received = await _get_once(
                    session, url, sink, total, on_progress
                )
                break
            except _Expired:
                if refreshes >= _MAX_URL_REFRESHES:
                    raise errors.SandboxError(
                        "storage keeps refusing the download URL; try the download again"
                    ) from None
                refreshes += 1
                sink.reset()
                doc = await _wait(
                    ops.get_files_download, sandbox_id, transfer_id, "download"
                )
            except _Retry as err:
                if retries >= transfer.PART_RETRIES:
                    raise err.error from None
                await asyncio.sleep(transfer.part_delay(retries))
                retries += 1
                sink.reset()
    return transfer.download_result(doc, transfer_id, received, digest)


class AsyncSandboxFileTransfersMixin:  # pylint: disable=too-few-public-methods
    """Adds ``upload_file`` and ``download_file`` to the async ``SandboxesOperations``."""

    async def upload_file(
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

        The async twin of the sync ``upload_file``: same arguments, same result,
        same cleanup. ``on_progress`` may be a plain function or a coroutine
        function. Canceling the task aborts the HTTP request and cancels a staged
        transfer.
        """
        transfer, _, _ = _lazy()
        _, transport = _aio()
        path = transfer.require_remote_path(remote_path)
        workers = transfer.require_concurrency(concurrency)
        src = await _run(transfer.open_source, source)
        try:
            digest = await _run(src.sha256)
            if src.size <= transfer.DIRECT_MAX_BYTES:
                await _direct(
                    transport.write_direct,
                    self._client,  # pylint: disable=protected-access
                    sandbox_id,
                    path,
                    src,
                    digest,
                    is_archive,
                    retry_network=True,
                )
                await _report(on_progress, src.size, src.size)
                return transfer.FileTransferResult(
                    transfer_id=None, bytes_written=src.size, sha256=digest
                )
            started = await _api(
                self.post_files_upload,  # type: ignore[attr-defined]
                sandbox_id,
                transfer.upload_start_body(path, src.size, digest, is_archive),
                retry_status=0,
            )
            transfer_id = transfer.require_transfer_id(started)
            try:
                await _send_parts(
                    self, sandbox_id, transfer_id, started, src, workers, on_progress
                )
                await _api(
                    self.post_files_upload_commit,  # type: ignore[attr-defined]
                    sandbox_id,
                    transfer_id,
                    {"sha256": digest},
                    retry_status=0,
                )
                doc = await _wait(
                    self.get_files_upload,  # type: ignore[attr-defined]
                    sandbox_id,
                    transfer_id,
                    "upload",
                )
                return transfer.upload_result(doc, transfer_id, src.size, digest)
            except BaseException as err:
                await _cancel(
                    self.post_files_upload_cancel,  # type: ignore[attr-defined]
                    sandbox_id,
                    transfer_id,
                )
                transfer.stamp(err, transfer_id)
                raise
        finally:
            src.close()

    async def download_file(
        self,
        sandbox_id: str,
        remote_path: str,
        dest: Any,
        *,
        as_archive: bool = False,
        on_progress: Optional[Callable[[int, int], Any]] = None,
    ):  # pylint: disable=too-many-locals
        """Downloads a file of up to 50 GiB from a sandbox.

        The async twin of the sync ``download_file``: same arguments, same
        result, same cleanup. Archive downloads always use the staged route.
        ``on_progress`` may be a plain function or a coroutine function.
        Canceling the task aborts the HTTP request and cancels a staged
        transfer.
        """
        transfer, _, errors = _lazy()
        _, transport = _aio()
        path = transfer.require_remote_path(remote_path)
        sink = await _run(transfer.open_sink, dest)
        transfer_id = None
        try:
            if not as_archive:
                try:
                    body = await _direct(
                        transport.read_direct,
                        self._client,  # pylint: disable=protected-access
                        sandbox_id,
                        path,
                        as_archive,
                    )
                except errors.TooLargeError:
                    pass  # Only a clean oversized response selects the staged route.
                else:
                    payload, digest = await _run(transfer.direct_download_payload, body)
                    if payload:
                        for offset in range(0, len(payload), transfer.CHUNK):
                            chunk = payload[offset : offset + transfer.CHUNK]
                            await _run(sink.write, chunk)
                            await _report(
                                on_progress, offset + len(chunk), len(payload)
                            )
                    else:
                        await _report(on_progress, 0, 0)
                    sink.commit()
                    return transfer.FileTransferResult(
                        transfer_id=None, bytes_written=len(payload), sha256=digest
                    )
            started = await _api(
                self.post_files_download,  # type: ignore[attr-defined]
                sandbox_id,
                transfer.download_start_body(path, as_archive),
                retry_status=0,
            )
            transfer_id = transfer.require_transfer_id(started)
            doc = await _wait(
                self.get_files_download,  # type: ignore[attr-defined]
                sandbox_id,
                transfer_id,
                "download",
            )
            result = await _fetch(self, sandbox_id, transfer_id, doc, sink, on_progress)
            sink.commit()
            return result
        except BaseException as err:
            sink.discard()
            if transfer_id is not None:
                await _cancel(
                    self.post_files_download_cancel,  # type: ignore[attr-defined]
                    sandbox_id,
                    transfer_id,
                )
                transfer.stamp(err, transfer_id)
            raise
