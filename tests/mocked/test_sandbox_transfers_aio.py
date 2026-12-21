# pylint: disable=missing-function-docstring,redefined-outer-name
# pylint: disable=invalid-name,duplicate-code
"""Mocked tests for the async ``upload_file`` and ``download_file``.

The async twin of ``test_sandbox_transfers.py``, against the same
``FakeTransfers`` through ``aioresponses``.
"""

import asyncio
import hashlib
import io
import json
import os
from functools import partial
from urllib.parse import unquote

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest_asyncio
from aioresponses import aioresponses

from pydo.aio import Client
from pydo.sandbox import (
    ConflictError,
    FileTransferResult,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    SandboxError,
    ServiceError,
    TooLargeError,
    _transfers,
)

from .sandbox_transfer_fake import API, FakeTransfers, attach_async

pytestmark = pytest.mark.asyncio

SANDBOX = "sb-1"
DATA = b"0123456789"
DIGEST = hashlib.sha256(DATA).hexdigest()
PAYLOAD = b"hello, sandbox\n"


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DIGITALOCEAN_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)


@pytest.fixture
def mock():
    with aioresponses() as m:
        yield m


@pytest.fixture(autouse=True)
def sleeps(monkeypatch):
    """Records every wait instead of sleeping."""
    waited = []
    real_sleep = asyncio.sleep

    async def fake_sleep(seconds, *_args, **_kwargs):
        if seconds:  # other libraries yield with sleep(0)
            waited.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(
        "pydo.aio.custom_sandbox_file_transfers.asyncio.sleep", fake_sleep
    )
    return waited


@pytest_asyncio.fixture
async def client():
    c = Client("test-token", endpoint=API)
    yield c
    await c.close()


@pytest.fixture
def make(mock, monkeypatch):
    def build(direct=False, **options):
        if not direct:
            monkeypatch.setattr(_transfers, "DIRECT_MAX_BYTES", -1)
            options.setdefault("read_script", [413])
        options.setdefault("upload_polls_before_final", 0)
        options.setdefault("download_polls_before_final", 0)
        return attach_async(mock, FakeTransfers(**options))

    return build


def header(req, name):
    for key, value in req.headers.items():
        if key.lower() == name.lower():
            return value
    return None


def bodies(reqs):
    return [json.loads(r.body) for r in reqs]


def query(req):
    # aioresponses records percent-escapes a second time.
    return {key: unquote(value) for key, value in req.query.items()}


async def upload(client, source=DATA, path="/workspace/a.bin", **options):
    return await client.sandboxes.upload_file(SANDBOX, path, source, **options)


async def download(client, dest, path="/workspace/a.bin", **options):
    return await client.sandboxes.download_file(SANDBOX, path, dest, **options)


# -- upload ----------------------------------------------------------------


@pytest.mark.parametrize("kind", ["bytes", "path", "bytesio"])
async def test_upload_sends_every_part_and_commits(client, make, tmp_path, kind):
    fake = make()
    source = {
        "bytes": DATA,
        "path": str(tmp_path / "src.bin"),
        "bytesio": io.BytesIO(DATA),
    }[kind]
    if kind == "path":
        (tmp_path / "src.bin").write_bytes(DATA)
    progress = []

    async def on_progress(sent, total):
        progress.append((sent, total))

    result = await upload(client, source, on_progress=on_progress)

    assert result == FileTransferResult("up-1", 10, DIGEST)
    assert fake.uploaded() == DATA
    assert bodies(fake.calls("POST", "/upload"))[0] == {
        "path": "/workspace/a.bin",
        "sha256": DIGEST,
        "size_bytes": 10,
    }
    assert bodies(fake.calls("POST", "/commit")) == [{"sha256": DIGEST}]
    assert progress[-1] == (10, 10) and len(progress) == 3
    assert not fake.calls("POST", "/cancel")


async def test_upload_never_sends_the_token_to_storage(client, make):
    fake = make()
    await upload(client)
    assert len(fake.storage_requests()) == 3
    for req in fake.storage_requests():
        assert header(req, "Authorization") is None
    for req in fake.api_requests():
        assert header(req, "Authorization") == "Bearer test-token"


async def test_upload_an_empty_file(client, make):
    fake = make()
    result = await upload(client, b"")
    assert fake.parts == {1: b""} and result.bytes_written == 0


async def test_a_large_file_asks_for_part_urls_in_batches(client, make, monkeypatch):
    monkeypatch.setattr(_transfers, "PART_URL_BATCH", 4)
    fake = make(part_size=1, inline_limit=4)
    await upload(client)
    assert fake.uploaded() == DATA
    asked = [r["part_numbers"] for r in bodies(fake.calls("POST", "/part-upload-urls"))]
    assert asked == [[1, 2, 3, 4], [5, 6, 7, 8], [9, 10]]


async def test_a_refused_url_is_replaced_for_that_part_only(client, make):
    fake = make(put_script={2: [403]})
    await upload(client)
    assert fake.uploaded() == DATA
    asked = [r["part_numbers"] for r in bodies(fake.calls("POST", "/part-upload-urls"))]
    assert asked == [[2]]


async def test_a_part_that_fails_once_is_retried(client, make, sleeps):
    fake = make(put_script={2: [500]})
    await upload(client)
    assert fake.uploaded() == DATA
    assert sleeps == [0.5]


async def test_a_part_that_keeps_failing_cancels_the_upload(client, make, sleeps):
    fake = make(put_script={1: [503, 503, 503, 503]})
    with pytest.raises(SandboxError, match="storage refused a part") as caught:
        await upload(client)
    assert caught.value.transfer_id == "up-1"
    assert sleeps == [0.5, 1.0, 2.0]
    assert len(fake.calls("POST", "/cancel")) == 1
    assert not fake.calls("POST", "/commit")


async def test_a_failed_import_reports_the_error_message(client, make):
    fake = make(
        final_upload={"status": "failed", "error_message": "no space left on device"}
    )
    with pytest.raises(SandboxError) as caught:
        await upload(client)
    assert caught.value.message == "no space left on device"
    assert len(fake.calls("POST", "/cancel")) == 1


async def test_a_hash_mismatch_from_the_sandbox_is_an_error(client, make):
    fake = make(final_upload={"sha256": "0" * 64})
    with pytest.raises(SandboxError, match="integrity check"):
        await upload(client)
    assert len(fake.calls("POST", "/cancel")) == 1


async def test_canceling_the_task_cancels_the_upload(client, make):
    fake = make()

    def abort(_sent, _total):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await upload(client, on_progress=abort)
    assert len(fake.calls("POST", "/cancel")) == 1
    assert not fake.calls("POST", "/commit")


async def test_start_errors_are_typed_and_not_retried(client, make, sleeps):
    fake = make(start_script=[(413, "too large")])
    with pytest.raises(TooLargeError) as caught:
        await upload(client)
    assert caught.value.status == 413
    assert sleeps == [] and len(fake.calls("POST", "/upload")) == 1
    assert not fake.calls("POST", "/cancel")


async def test_a_busy_sandbox_is_retried_with_backoff(client, make, sleeps):
    fake = make(start_script=[429, 503])
    assert (await upload(client)).transfer_id == "up-1"
    assert sleeps == [0.5, 1.0]
    assert len(fake.calls("POST", "/upload")) == 3


async def test_bad_arguments_fail_before_any_request(client, make):
    fake = make()
    with pytest.raises(SandboxError, match="concurrency"):
        await upload(client, concurrency=0)
    with pytest.raises(SandboxError, match="`source` must be"):
        await upload(client, 123)
    assert not fake.requests


# -- download --------------------------------------------------------------


async def test_download_writes_the_file_and_verifies_it(client, make, tmp_path, sleeps):
    fake = make(payload=PAYLOAD, download_polls_before_final=1)
    dest = tmp_path / "out.bin"
    progress = []
    result = await download(
        client, str(dest), on_progress=lambda r, t: progress.append((r, t))
    )
    assert result == FileTransferResult("dl-1", len(PAYLOAD), sha(PAYLOAD))
    assert dest.read_bytes() == PAYLOAD
    assert os.listdir(tmp_path) == ["out.bin"]
    assert progress[-1] == (len(PAYLOAD), len(PAYLOAD))
    assert sleeps == [1.0]
    assert not fake.calls("POST", "/cancel")


async def test_download_never_sends_the_token_to_storage(client, make, tmp_path):
    fake = make(payload=PAYLOAD)
    await download(client, tmp_path / "out.bin")
    assert len(fake.storage_requests()) == 1
    assert header(fake.storage_requests()[0], "Authorization") is None


async def test_download_into_a_file_object(client, make):
    make(payload=PAYLOAD)
    sink = io.BytesIO()
    await download(client, sink)
    assert sink.getvalue() == PAYLOAD and not sink.closed


async def test_a_bad_download_leaves_nothing_and_keeps_the_old_file(
    client, make, tmp_path
):
    fake = make(payload=PAYLOAD, final_download={"sha256": "0" * 64})
    dest = tmp_path / "out.bin"
    dest.write_bytes(b"old")
    with pytest.raises(SandboxError, match="integrity check") as caught:
        await download(client, dest)
    assert caught.value.transfer_id == "dl-1"
    assert dest.read_bytes() == b"old" and os.listdir(tmp_path) == ["out.bin"]
    assert len(fake.calls("POST", "/cancel")) == 1


async def test_a_missing_remote_file_is_not_found(client, make, tmp_path):
    fake = make(final_download={"status": "failed", "error_message": "file not found"})
    with pytest.raises(NotFoundError, match="file not found"):
        await download(client, tmp_path / "out.bin")
    assert os.listdir(tmp_path) == []
    assert len(fake.calls("POST", "/cancel")) == 1


async def test_an_expired_download_url_is_replaced(client, make, tmp_path):
    fake = make(payload=PAYLOAD, get_script=[403])
    await download(client, tmp_path / "out.bin")
    assert (tmp_path / "out.bin").read_bytes() == PAYLOAD
    gets = fake.storage_requests()
    assert len(gets) == 2 and gets[0].version != gets[1].version


@pytest.mark.parametrize(
    "script",
    [[500], [aiohttp.ClientConnectionError("reset")], [429, 503]],
    ids=["500", "connection", "429_then_503"],
)
async def test_a_flaky_fetch_starts_over(client, make, tmp_path, sleeps, script):
    make(payload=PAYLOAD, get_script=list(script))
    await download(client, tmp_path / "out.bin")
    assert (tmp_path / "out.bin").read_bytes() == PAYLOAD
    assert sleeps == [0.5, 1.0][: len(script)]


async def test_a_fetch_that_keeps_failing_gives_up(client, make, tmp_path, sleeps):
    fake = make(payload=PAYLOAD, get_script=[500] * 4)
    with pytest.raises(SandboxError, match="HTTP 500"):
        await download(client, tmp_path / "out.bin")
    assert sleeps == [0.5, 1.0, 2.0] and os.listdir(tmp_path) == []
    assert len(fake.calls("POST", "/cancel")) == 1


async def test_a_bad_destination_fails_before_any_request(client, make, tmp_path):
    fake = make(payload=PAYLOAD)
    with pytest.raises(FileNotFoundError):
        await download(client, tmp_path / "missing-dir" / "out.bin")
    with pytest.raises(SandboxError, match="`dest` must be"):
        await download(client, 123)
    assert not fake.requests


# -- direct small-file routes ---------------------------------------------


@pytest.mark.parametrize(
    "size", [0, len(DATA), _transfers.DIRECT_MAX_BYTES], ids=["empty", "below", "exact"]
)
async def test_direct_upload_boundaries(client, make, size):
    fake = make(direct=True)
    payload = DATA if size == len(DATA) else b"x" * size
    progress = []

    async def on_progress(done, total):
        progress.append((done, total))

    result = await upload(client, payload, on_progress=on_progress)

    assert fake.direct_upload == payload
    assert result == FileTransferResult(None, size, sha(payload))
    assert progress == [(size, size)]
    [request] = fake.calls("POST", "/write")
    assert header(request, "Authorization") == "Bearer test-token"
    assert header(request, "X-Content-Sha256") == sha(payload)
    assert header(request, "Content-Type") == "application/octet-stream"
    assert header(request, "Content-Length") == str(size)
    assert not fake.calls("POST", "/upload")
    assert not fake.storage_requests()


async def test_direct_upload_encodes_path_archive_and_current_position(client, make):
    fake = make(direct=True)
    path = "/workspace/a b/#?&%.bin"
    source = io.BytesIO(b"prefix" + DATA)
    source.seek(6)
    await upload(client, source, path=path, is_archive=True)
    [request] = fake.calls("POST", "/write")
    assert query(request) == {"path": path, "is_archive": "true"}
    assert fake.direct_upload == DATA


async def test_direct_upload_body_works_with_real_aiohttp(monkeypatch):
    """aioresponses bypasses aiohttp's payload construction; a local server does not."""

    async def receive(request):
        body = await request.read()
        assert body == DATA
        assert request.query["path"] == "/workspace/a dir/#?&%"
        assert request.headers["X-Content-Sha256"] == DIGEST
        assert request.headers["Content-Type"] == "application/octet-stream"
        assert request.headers["Content-Length"] == str(len(DATA))
        assert request.headers["Authorization"] == "Bearer test-token"
        return web.json_response(
            {"path": request.query["path"], "bytes_written": str(len(body))}
        )

    app = web.Application()
    app.router.add_post("/v2/sandboxes/sb-1/files/write", receive)
    source = io.BytesIO(b"skip:" + DATA)
    source.seek(5)
    async with TestServer(app) as server:
        client = Client("test-token", endpoint=str(server.make_url("/")))
        # This test alone permits HTTP to its local server through request context.
        # pylint: disable-next=protected-access
        pipeline = client.sandboxes._client._pipeline
        # The loopback HTTP server still exercises the real request body/auth pipeline.
        monkeypatch.setattr(pipeline, "run", partial(pipeline.run, enforce_https=False))
        try:
            result = await upload(client, source, path="/workspace/a dir/#?&%")
        finally:
            await client.close()

    assert result == FileTransferResult(None, len(DATA), DIGEST)
    assert not source.closed


async def test_direct_upload_retries_a_busy_sandbox(client, make, sleeps):
    fake = make(direct=True, write_script=[503])
    assert (await upload(client)).transfer_id is None
    assert len(fake.calls("POST", "/write")) == 2
    assert sleeps == [0.5]


async def test_direct_upload_retries_a_network_failure_from_the_start(client, make):
    fake = make(direct=True, write_script=[aiohttp.ClientConnectionError("reset")])
    assert (await upload(client)).transfer_id is None
    assert fake.direct_upload == DATA
    assert len(fake.calls("POST", "/write")) == 2


async def test_upload_above_the_cutoff_still_stages(client, make, monkeypatch):
    fake = make(direct=True)
    monkeypatch.setattr(_transfers, "DIRECT_MAX_BYTES", len(DATA))
    result = await upload(client, DATA + b"x")
    assert result == FileTransferResult("up-1", len(DATA) + 1, sha(DATA + b"x"))
    assert fake.uploaded() == DATA + b"x"
    assert len(fake.calls("POST", "/upload")) == 1
    assert fake.storage_requests()
    assert not fake.calls("POST", "/write")


async def test_direct_download_is_one_verified_atomic_transfer(client, make, tmp_path):
    payload = PAYLOAD + b"\x00DOWSSHA1-not-the-footer"
    fake = make(direct=True, payload=payload)
    dest = tmp_path / "out.bin"
    dest.write_bytes(b"old")

    result = await download(client, dest)

    assert result == FileTransferResult(None, len(payload), sha(payload))
    assert dest.read_bytes() == payload
    assert os.listdir(tmp_path) == ["out.bin"]
    [request] = fake.calls("GET", "/read")
    assert query(request) == {"path": "/workspace/a.bin", "as_archive": "false"}
    assert header(request, "Authorization") == "Bearer test-token"
    assert len(fake.api_requests()) == 1
    assert not fake.calls("POST", "/download")
    assert not fake.storage_requests()


async def test_direct_download_of_an_empty_file_uses_only_its_footer(client, make):
    fake = make(direct=True, payload=b"")
    sink = io.BytesIO()
    assert await download(client, sink) == FileTransferResult(None, 0, sha(b""))
    assert sink.getvalue() == b""
    assert len(fake.calls("GET", "/read")) == 1


async def test_archive_download_always_uses_staged_with_direct_enabled(client, make):
    fake = make(direct=True, payload=b"tar")
    path = "/workspace/a dir/#?&%"
    sink = io.BytesIO()
    result = await download(client, sink, path=path, as_archive=True)
    assert sink.getvalue() == b"tar"
    assert not sink.closed
    assert result == FileTransferResult("dl-1", 3, sha(b"tar"))
    assert not fake.calls("GET", "/read")
    assert [json.loads(r.body) for r in fake.calls("POST", "/download")] == [
        {"path": path, "as_archive": True}
    ]


@pytest.mark.parametrize(
    "body, message",
    [
        (b"", "footer"),
        (PAYLOAD + b"DOWSSHA1" + sha(PAYLOAD).encode()[:-1], "footer"),
        (PAYLOAD + b"NOTSHA1!" + sha(PAYLOAD).encode() + b"\n", "footer"),
        (PAYLOAD + b"DOWSSHA1" + sha(PAYLOAD).upper().encode() + b"\n", "footer"),
        (PAYLOAD + b"DOWSSHA1" + b"0" * 64 + b"\n", "integrity check"),
    ],
    ids=["missing", "truncated", "magic", "uppercase", "mismatch"],
)
async def test_invalid_direct_download_never_falls_back(client, make, body, message):
    fake = make(direct=True, direct_read_body=body)
    sink = io.BytesIO()
    with pytest.raises(SandboxError, match=message):
        await download(client, sink)
    assert sink.getvalue() == b""
    assert len(fake.calls("GET", "/read")) == 1
    assert not fake.calls("POST", "/download")
    assert not fake.storage_requests()


async def test_direct_download_only_a_413_falls_back_to_staged(client, make, tmp_path):
    fake = make(direct=True, payload=PAYLOAD, read_script=[(413, "too large")])
    dest = tmp_path / "out.bin"
    result = await download(client, dest)
    assert result == FileTransferResult("dl-1", len(PAYLOAD), sha(PAYLOAD))
    assert dest.read_bytes() == PAYLOAD
    assert len(fake.calls("GET", "/read")) == 1
    assert len(fake.calls("POST", "/download")) == 1
    assert len(fake.storage_requests()) == 1


@pytest.mark.parametrize(
    "status, kind",
    [
        (403, PermissionDeniedError),
        (404, NotFoundError),
        (409, ConflictError),
        (429, RateLimitError),
        (500, ServiceError),
        (503, ServiceError),
    ],
)
async def test_direct_download_other_errors_never_fall_back(
    client, make, tmp_path, sleeps, status, kind
):  # pylint: disable=too-many-arguments
    attempts = 4 if status in (429, 503) else 1
    fake = make(direct=True, payload=PAYLOAD, read_script=[status] * attempts)
    dest = tmp_path / "out.bin"
    with pytest.raises(kind):
        await download(client, dest)
    assert len(fake.calls("GET", "/read")) == attempts
    assert sleeps == ([0.5, 1.0, 2.0] if attempts == 4 else [])
    assert not fake.calls("POST", "/download")
    assert not fake.storage_requests()
    assert os.listdir(tmp_path) == []


async def test_direct_download_network_retry_does_not_duplicate_a_sink(client, make):
    class Pipe:  # pylint: disable=too-few-public-methods
        """A write-only destination that cannot be rewound."""

        def __init__(self):
            self.data = b""

        def write(self, data):
            self.data += data

    fake = make(
        direct=True,
        payload=PAYLOAD,
        read_script=[aiohttp.ClientConnectionError("reset")],
    )
    sink = Pipe()
    assert (await download(client, sink)).transfer_id is None
    assert sink.data == PAYLOAD
    assert len(fake.calls("GET", "/read")) == 2
