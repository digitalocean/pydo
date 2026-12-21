# pylint: disable=missing-function-docstring,redefined-outer-name
# pylint: disable=invalid-name,duplicate-code
"""Mocked tests for async sandbox files (``pydo.aio.sandbox``).

Runs through the real async pipeline, with aioresponses.
"""

import asyncio
import hashlib
import io
import json
import re
from urllib.parse import parse_qs, unquote, urlparse

import pytest
import pytest_asyncio
from aioresponses import aioresponses

from pydo.aio.sandbox import (
    FileEntry,
    FileTransferResult,
    NotFoundError,
    Sandbox,
    SandboxError,
    ServiceError,
)
from pydo.sandbox import _transfers

from .sandbox_transfer_fake import FakeTransfers, attach_async

pytestmark = pytest.mark.asyncio

API = "https://sandbox.test"
CONN = {"token": "test-token", "api_url": API}


def route(name):
    return re.compile(rf"^{re.escape(API)}/v2/sandboxes/sb-1/files/{name}(\?.*)?$")


def entry(**extra):
    out = {
        "name": "hello.txt",
        "type": "FILE_ENTRY_TYPE_FILE",
        "path": "/workspace/hello.txt",
        "size": "12",
        "mode": 420,
        "modified_time": "2026-03-25T12:00:00Z",
    }
    out.update(extra)
    return out


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DIGITALOCEAN_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)


@pytest.fixture
def sleeps(monkeypatch):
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


@pytest.fixture
def mock():
    with aioresponses() as m:
        yield m


@pytest_asyncio.fixture
async def sandbox(mock):
    mock.get(
        API + "/v2/sandboxes/sb-1",
        payload={
            "sandbox": {
                "sandbox_id": "sb-1",
                "template": "coding-base",
                "state": "SANDBOX_STATE_RUNNING",
            }
        },
    )
    sb = await Sandbox.get("sb-1", **CONN)
    mock.requests.clear()
    yield sb
    await sb.close()


def sent(mock, name):
    """Every request sent to one files route, in order: (query, kwargs)."""
    out = []
    for (_method, url), calls in mock.requests.items():
        if urlparse(str(url)).path.endswith("/files/" + name):
            # aioresponses encodes the query a second time (%2F becomes %252F)
            # when it records a request, so decode it once more here.
            query = {
                k: unquote(v[0]) for k, v in parse_qs(urlparse(str(url)).query).items()
            }
            out.extend((query, call.kwargs) for call in calls)
    return out


def body(kwargs):
    return kwargs.get("data")


@pytest.fixture
def transfers(mock, sandbox, monkeypatch):  # pylint: disable=unused-argument
    """The direct and staged transfer routes, behind ``sandbox.files``."""

    def build(direct=False, **options):
        if not direct:
            monkeypatch.setattr(_transfers, "DIRECT_MAX_BYTES", -1)
            options.setdefault("read_script", [413, 413])
        options.setdefault("upload_polls_before_final", 0)
        options.setdefault("download_polls_before_final", 0)
        options.setdefault("part_size", 1024)
        return attach_async(mock, FakeTransfers(**options))

    return build


async def test_small_files_use_the_same_facade_with_direct_routes(transfers, sandbox):
    fake = transfers(direct=True, payload=b"copy")
    uploaded = await sandbox.files.upload("/workspace/a", b"hello")
    buffer = io.BytesIO()
    downloaded = await sandbox.files.download("/workspace/a", buffer)
    assert uploaded == FileTransferResult(None, 5, hashlib.sha256(b"hello").hexdigest())
    assert downloaded == FileTransferResult(
        None, 4, hashlib.sha256(b"copy").hexdigest()
    )
    assert fake.direct_upload == b"hello"
    assert buffer.getvalue() == b"copy"
    assert len(fake.calls("POST", "/write")) == 1
    assert len(fake.calls("GET", "/read")) == 1
    assert not fake.calls("POST", "/upload")
    assert not fake.calls("POST", "/download")
    assert not fake.storage_requests()


async def test_upload_bytes(transfers, sandbox):
    fake = transfers()
    result = await sandbox.files.upload("/workspace/a", b"hello")
    digest = hashlib.sha256(b"hello").hexdigest()
    assert result == FileTransferResult("up-1", 5, digest)
    assert fake.uploaded() == b"hello"
    start = json.loads(fake.calls("POST", "/upload")[0].body)
    assert start == {"path": "/workspace/a", "sha256": digest, "size_bytes": 5}


async def test_upload_a_local_file_with_a_coroutine_progress(
    transfers, sandbox, tmp_path
):
    fake = transfers(part_size=3)
    source = tmp_path / "data.bin"
    source.write_bytes(b"0123456789")
    seen = []

    async def progress(sent, total):
        seen.append((sent, total))

    await sandbox.files.upload("/workspace/data.bin", str(source), on_progress=progress)
    assert fake.uploaded() == b"0123456789"
    assert seen[-1] == (10, 10)


async def test_upload_archive(transfers, sandbox):
    fake = transfers()
    await sandbox.files.upload("/workspace/out", b"tar", is_archive=True)
    assert json.loads(fake.calls("POST", "/upload")[0].body)["is_archive"] is True


async def test_download_into_memory_and_as_an_archive(transfers, sandbox):
    fake = transfers(direct=True, payload=b"hello\n")
    buffer = io.BytesIO()
    await sandbox.files.download("/workspace/hello.txt", buffer)
    assert buffer.getvalue() == b"hello\n"
    fake.payload = b"tar"
    archive = io.BytesIO()
    await sandbox.files.download("/workspace/dir", archive, as_archive=True)
    assert archive.getvalue() == b"tar"
    assert len(fake.calls("GET", "/read")) == 1
    starts = [json.loads(r.body) for r in fake.calls("POST", "/download")]
    assert {"path": "/workspace/dir", "as_archive": True} in starts


async def test_download_to_a_path(transfers, sandbox, tmp_path):
    transfers(payload=b"file bytes")
    await sandbox.files.download("/workspace/a.bin", str(tmp_path / "a.bin"))
    assert (tmp_path / "a.bin").read_bytes() == b"file bytes"


async def test_download_rejects_a_bad_checksum(transfers, sandbox):
    transfers(payload=b"hello", final_download={"sha256": "f" * 64})
    with pytest.raises(SandboxError, match="integrity check"):
        await sandbox.files.download("/workspace/hello.txt", io.BytesIO())


async def test_download_of_a_missing_file_is_not_found(transfers, sandbox):
    transfers(final_download={"status": "failed", "error_message": "file not found"})
    with pytest.raises(NotFoundError, match="file not found"):
        await sandbox.files.download("/workspace/missing", io.BytesIO())


async def test_a_busy_sandbox_is_retried_then_raised(transfers, sandbox, sleeps):
    fake = transfers(start_script=[503, 503, 503, 503])
    with pytest.raises(ServiceError):
        await sandbox.files.upload("/a", b"x")
    assert sleeps == [0.5, 1.0, 2.0]
    assert len(fake.calls("POST", "/upload")) == 4


async def test_the_old_read_and_write_helpers_are_gone(sandbox):
    for name in ("write", "write_archive", "read", "read_text", "read_archive"):
        assert not hasattr(sandbox.files, name)


async def test_metadata_calls(mock, sandbox):
    mock.get(route("list"), payload={"entries": [entry()]})
    mock.get(route("info"), payload={"entry": entry()})
    mock.get(route("exists"), payload={})
    mock.post(
        route("make-directory"),
        payload={"entry": entry(type="FILE_ENTRY_TYPE_DIRECTORY", path="/w/d")},
    )
    mock.post(route("move"), payload={"entry": entry(path="/w/new.txt")})
    mock.post(route("remove"), payload={})

    [listed] = await sandbox.files.list("/workspace", depth=1)
    assert isinstance(listed, FileEntry)
    assert (listed.type, listed.size, listed.mode) == ("file", 12, 420)
    assert sent(mock, "list")[0][0] == {"path": "/workspace", "depth": "1"}
    assert (await sandbox.files.get_info("/workspace/hello.txt")).name == "hello.txt"
    assert await sandbox.files.exists("/workspace/missing") is False
    made = await sandbox.files.make_dir("/w/d")
    assert (made.created, made.entry.type) == (False, "directory")
    assert json.loads(body(sent(mock, "make-directory")[0][1])) == {"path": "/w/d"}
    assert (await sandbox.files.move("/w/old.txt", "/w/new.txt")).path == "/w/new.txt"
    assert json.loads(body(sent(mock, "move")[0][1])) == {
        "source": "/w/old.txt",
        "destination": "/w/new.txt",
    }
    assert await sandbox.files.remove("/w/new.txt") is None
    assert json.loads(body(sent(mock, "remove")[0][1])) == {"path": "/w/new.txt"}


async def test_get_info_not_found(mock, sandbox):
    mock.get(route("info"), status=404, payload={"id": "not_found", "message": "gone"})
    with pytest.raises(NotFoundError, match="gone"):
        await sandbox.files.get_info("/w/missing")


async def test_paths_are_validated_before_sending(mock, sandbox):
    files = sandbox.files
    for call in (
        files.upload("", b"x"),
        files.upload("", b"", is_archive=True),
        files.download("", io.BytesIO()),
        files.download("", io.BytesIO(), as_archive=True),
        files.list(""),
        files.get_info(""),
        files.exists(""),
        files.make_dir(""),
        files.remove(""),
        files.move("", "/b"),
        files.move("/a", " "),
    ):
        with pytest.raises(SandboxError, match="required"):
            await call
    assert not mock.requests
