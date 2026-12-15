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

import aiohttp
import pytest
import pytest_asyncio
from aioresponses import aioresponses

from pydo.aio import Client
from pydo.sandbox import (
    FileTransferResult,
    NotFoundError,
    PermissionDeniedError,
    SandboxError,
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
def make(mock):
    def build(**options):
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


@pytest.mark.parametrize("direction", ["upload", "download"])
async def test_a_path_outside_the_workspace_is_permission_denied(
    client, make, tmp_path, direction
):
    final = {"status": "failed", "error_message": "path is outside the workspace"}
    fake = make(**{"final_" + direction: final})
    with pytest.raises(PermissionDeniedError, match="outside the workspace") as caught:
        if direction == "upload":
            await upload(client, path="/etc/blocked")
        else:
            await download(client, tmp_path / "out.bin", path="/etc/hostname")
    assert caught.value.status == 403
    assert caught.value.code == "forbidden"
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
