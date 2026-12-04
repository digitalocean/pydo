# pylint: disable=missing-function-docstring,redefined-outer-name
# pylint: disable=invalid-name,duplicate-code
"""Mocked tests for async sandbox files (``pydo.aio.sandbox``).

Runs through the real async pipeline, with aioresponses.
"""

import asyncio
import hashlib
import json
import re
from urllib.parse import parse_qs, unquote, urlparse

import pytest
import pytest_asyncio
from aioresponses import aioresponses

from pydo.aio.sandbox import (
    FileEntry,
    NotFoundError,
    Sandbox,
    SandboxError,
    ServiceError,
    WriteInfo,
)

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

    async def fake_sleep(seconds, *args, **kwargs):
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
def transfers(mock, sandbox):
    """The staged transfer routes and Spaces, behind ``sandbox.files``."""

    def build(**options):
        options.setdefault("upload_polls_before_final", 0)
        options.setdefault("download_polls_before_final", 0)
        options.setdefault("part_size", 1024)
        return attach_async(mock, FakeTransfers(**options))

    return build


async def test_write_goes_through_the_staged_upload(transfers, sandbox):
    fake = transfers()
    info = await sandbox.files.write("/workspace/a", "hello")
    assert info == WriteInfo(path="/workspace/a", bytes_written=5)
    assert fake.uploaded() == b"hello"
    start = json.loads(fake.calls("POST", "/upload")[0].body)
    assert start == {
        "path": "/workspace/a",
        "sha256": hashlib.sha256(b"hello").hexdigest(),
        "size_bytes": 5,
    }


async def test_write_archive(transfers, sandbox):
    fake = transfers()
    info = await sandbox.files.write_archive("/workspace/out", b"tar")
    assert info == WriteInfo(path="/workspace/out", bytes_written=3)
    assert json.loads(fake.calls("POST", "/upload")[0].body)["is_archive"] is True


async def test_read_returns_the_file_and_the_archive(transfers, sandbox):
    fake = transfers(payload=b"hello\n")
    assert await sandbox.files.read_text("/workspace/hello.txt") == "hello\n"
    fake.payload = b"tar"
    assert await sandbox.files.read_archive("/workspace/dir") == b"tar"
    starts = [json.loads(r.body) for r in fake.calls("POST", "/download")]
    assert {"path": "/workspace/dir", "as_archive": True} in starts


async def test_read_rejects_a_download_that_fails_its_checksum(transfers, sandbox):
    transfers(payload=b"hello", final_download={"sha256": "f" * 64})
    with pytest.raises(SandboxError, match="integrity check"):
        await sandbox.files.read("/workspace/hello.txt")


async def test_read_of_a_missing_file_is_not_found(transfers, sandbox):
    transfers(final_download={"status": "failed", "error_message": "file not found"})
    with pytest.raises(NotFoundError, match="file not found"):
        await sandbox.files.read("/workspace/missing")


async def test_a_busy_sandbox_is_retried_then_raised(transfers, sandbox, sleeps):
    fake = transfers(start_script=[503, 503, 503, 503])
    with pytest.raises(ServiceError):
        await sandbox.files.write("/a", "x")
    assert sleeps == [0.5, 1.0, 2.0]
    assert len(fake.calls("POST", "/upload")) == 4


async def test_a_download_start_answered_503_is_retried(transfers, sandbox, sleeps):
    fake = transfers(download_start_script=[503], payload=b"x")
    assert await sandbox.files.read("/a") == b"x"
    assert sleeps == [0.5]
    assert len(fake.calls("POST", "/download")) == 2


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
        files.write("", "x"),
        files.write_archive("", b""),
        files.read(""),
        files.read_text(""),
        files.read_archive(""),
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
