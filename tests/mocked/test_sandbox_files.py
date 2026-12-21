# pylint: disable=missing-function-docstring,redefined-outer-name
# pylint: disable=invalid-name,duplicate-code
"""Mocked tests for sandbox files (``pydo.sandbox``), through the real pipeline."""

import hashlib
import io
import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import pytest
import responses

from pydo.sandbox import (
    FileEntry,
    FileTransferResult,
    InvalidRequestError,
    MakeDirResult,
    NotFoundError,
    Sandbox,
    SandboxError,
    ServiceError,
    _transfers,
)

from .sandbox_transfer_fake import FakeTransfers, attach_sync

API = "https://sandbox.test"
CONN = {"token": "test-token", "api_url": API}
FILES = API + "/v2/sandboxes/sb-1/files"


def entry(**extra):
    out = {
        "name": "hello.txt",
        "type": "FILE_ENTRY_TYPE_FILE",
        "path": "/workspace/hello.txt",
        "size": "12",
        "mode": 420,
        "permissions": "-rw-r--r--",
        "owner": "user",
        "group": "user",
        "modified_time": "2026-03-25T12:00:00Z",
    }
    out.update(extra)
    return out


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DIGITALOCEAN_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)


@pytest.fixture
def rsps():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture
def sleeps(monkeypatch):
    waited = []
    monkeypatch.setattr("pydo.custom_sandbox_file_transfers.time.sleep", waited.append)
    return waited


@pytest.fixture
def sandbox(rsps):
    rsps.add(
        responses.GET,
        API + "/v2/sandboxes/sb-1",
        json={
            "sandbox": {
                "sandbox_id": "sb-1",
                "template": "coding-base",
                "state": "SANDBOX_STATE_RUNNING",
            }
        },
    )
    sb = Sandbox.get("sb-1", **CONN)
    rsps.calls.reset()
    yield sb
    sb.close()


def query(call):
    return {k: v[0] for k, v in parse_qs(urlparse(call.request.url).query).items()}


def body_of(call):
    return json.loads(call.request.body)


@pytest.fixture
def transfers(rsps, sandbox, monkeypatch):  # pylint: disable=unused-argument
    """The direct and staged transfer routes, behind ``sandbox.files``."""

    def build(direct=False, **options):
        if not direct:
            monkeypatch.setattr(_transfers, "DIRECT_MAX_BYTES", -1)
            options.setdefault("read_script", [413, 413])
        options.setdefault("upload_polls_before_final", 0)
        options.setdefault("download_polls_before_final", 0)
        options.setdefault("part_size", 1024)
        return attach_sync(rsps, FakeTransfers(**options))

    return build


def test_small_files_use_the_same_facade_with_direct_routes(transfers, sandbox):
    fake = transfers(direct=True, payload=b"copy")
    uploaded = sandbox.files.upload("/workspace/a", b"hello")
    buffer = io.BytesIO()
    downloaded = sandbox.files.download("/workspace/a", buffer)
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


def test_upload_bytes(transfers, sandbox):
    fake = transfers()
    result = sandbox.files.upload("/workspace/hello.txt", "héllo".encode("utf-8"))
    digest = hashlib.sha256("héllo".encode("utf-8")).hexdigest()
    assert result == FileTransferResult("up-1", 6, digest)
    assert fake.uploaded() == "héllo".encode("utf-8")
    start = json.loads(fake.calls("POST", "/upload")[0].body)
    assert start == {"path": "/workspace/hello.txt", "sha256": digest, "size_bytes": 6}
    assert not fake.calls("POST", "/cancel")


def test_upload_a_local_file(transfers, sandbox, tmp_path):
    fake = transfers(part_size=3)
    source = tmp_path / "data.bin"
    source.write_bytes(b"0123456789")
    result = sandbox.files.upload("/workspace/data.bin", str(source))
    assert result.bytes_written == 10
    assert fake.uploaded() == b"0123456789"
    assert sorted(len(p) for p in fake.parts.values()) == [1, 3, 3, 3]


def test_a_str_source_is_a_path_not_the_content(transfers, sandbox):
    fake = transfers()
    with pytest.raises(FileNotFoundError):
        sandbox.files.upload("/workspace/hello.txt", "Hello")
    assert not fake.requests


def test_upload_archive(transfers, sandbox):
    fake = transfers()
    sandbox.files.upload("/workspace/out", b"tar", is_archive=True)
    assert json.loads(fake.calls("POST", "/upload")[0].body)["is_archive"] is True


def test_upload_reports_progress(transfers, sandbox):
    transfers(part_size=4)
    seen = []
    sandbox.files.upload(
        "/workspace/a", b"0123456789", on_progress=lambda s, t: seen.append((s, t))
    )
    assert seen[-1] == (10, 10)


def test_upload_an_empty_file(transfers, sandbox):
    fake = transfers()
    assert sandbox.files.upload("/workspace/empty", b"").bytes_written == 0
    assert fake.parts == {1: b""}


def test_download_into_memory(transfers, sandbox):
    fake = transfers(payload=b"hello\n")
    buffer = io.BytesIO()
    result = sandbox.files.download("/workspace/hello.txt", buffer)
    assert buffer.getvalue() == b"hello\n"
    assert result.bytes_written == 6
    assert json.loads(fake.calls("POST", "/download")[0].body) == {
        "path": "/workspace/hello.txt"
    }


def test_download_to_a_path(transfers, sandbox, tmp_path):
    transfers(payload=b"file bytes")
    sandbox.files.download("/workspace/a.bin", str(tmp_path / "a.bin"))
    assert (tmp_path / "a.bin").read_bytes() == b"file bytes"
    assert [p.name for p in tmp_path.iterdir()] == ["a.bin"]


def test_download_archive_asks_for_a_tar(transfers, sandbox):
    fake = transfers(direct=True, payload=b"tar-bytes")
    buffer = io.BytesIO()
    sandbox.files.download("/workspace/dir", buffer, as_archive=True)
    assert buffer.getvalue() == b"tar-bytes"
    assert not fake.calls("GET", "/read")
    assert json.loads(fake.calls("POST", "/download")[0].body) == {
        "path": "/workspace/dir",
        "as_archive": True,
    }


def test_download_rejects_a_bad_checksum(transfers, sandbox):
    transfers(payload=b"hello", final_download={"sha256": "0" * 64})
    with pytest.raises(SandboxError, match="integrity check"):
        sandbox.files.download("/workspace/hello.txt", io.BytesIO())


def test_download_of_a_missing_file_is_not_found(transfers, sandbox):
    transfers(final_download={"status": "failed", "error_message": "file not found"})
    with pytest.raises(NotFoundError, match="file not found"):
        sandbox.files.download("/workspace/missing", io.BytesIO())


def test_a_busy_sandbox_is_retried_then_raised(transfers, sandbox, sleeps):
    fake = transfers(start_script=[503, 503, 503, 503])
    with pytest.raises(ServiceError):
        sandbox.files.upload("/workspace/a.txt", b"x")
    assert sleeps == [0.5, 1.0, 2.0]
    assert len(fake.calls("POST", "/upload")) == 4


def test_a_download_start_answered_503_is_retried(transfers, sandbox, sleeps):
    fake = transfers(download_start_script=[503], payload=b"x")
    buffer = io.BytesIO()
    sandbox.files.download("/workspace/a.txt", buffer)
    assert buffer.getvalue() == b"x"
    assert sleeps == [0.5]
    assert len(fake.calls("POST", "/download")) == 2


def test_other_errors_are_not_retried(transfers, sandbox, sleeps):
    fake = transfers(start_script=[(400, "bad path")])
    with pytest.raises(InvalidRequestError, match="bad path"):
        sandbox.files.upload("/workspace/a.txt", b"x")
    assert sleeps == []
    assert len(fake.calls("POST", "/upload")) == 1


def test_the_old_read_and_write_helpers_are_gone(sandbox):
    for name in ("write", "write_archive", "read", "read_text", "read_archive"):
        assert not hasattr(sandbox.files, name)


def test_list_parses_entries(rsps, sandbox):
    rsps.add(
        responses.GET,
        FILES + "/list",
        json={
            "entries": [
                entry(),
                entry(
                    name="link",
                    path="/workspace/link",
                    type="FILE_ENTRY_TYPE_SYMLINK",
                    symlink_target="/workspace/hello.txt",
                    size="0",
                ),
                entry(name="d", path="/workspace/d", type="FILE_ENTRY_TYPE_DIRECTORY"),
                {"path": "/workspace/odd", "type": "FILE_ENTRY_TYPE_UNSPECIFIED"},
            ]
        },
    )
    entries = sandbox.files.list("/workspace", depth=2)
    assert query(rsps.calls[0]) == {"path": "/workspace", "depth": "2"}
    assert entries[0] == FileEntry(
        name="hello.txt",
        type="file",
        path="/workspace/hello.txt",
        size=12,
        mode=420,
        permissions="-rw-r--r--",
        owner="user",
        group="user",
        modified_time=datetime(2026, 3, 25, 12, tzinfo=timezone.utc),
        symlink_target=None,
    )
    assert (entries[1].type, entries[1].symlink_target) == (
        "symlink",
        "/workspace/hello.txt",
    )
    assert entries[2].type == "directory"
    assert (entries[3].type, entries[3].size, entries[3].modified_time) == (
        "unspecified",
        0,
        None,
    )
    sandbox.files.list("/workspace")
    assert query(rsps.calls[1]) == {"path": "/workspace"}


def test_list_of_an_empty_directory(rsps, sandbox):
    rsps.add(responses.GET, FILES + "/list", json={})
    assert sandbox.files.list("/workspace") == []


def test_get_info_and_not_found(rsps, sandbox):
    rsps.add(responses.GET, FILES + "/info", json={"entry": entry(size="1048576")})
    info = sandbox.files.get_info("/workspace/hello.txt")
    assert (info.path, info.size) == ("/workspace/hello.txt", 1048576)
    assert query(rsps.calls[0]) == {"path": "/workspace/hello.txt"}
    rsps.replace(
        responses.GET,
        FILES + "/info",
        json={"id": "not_found", "message": "file not found"},
        status=404,
    )
    with pytest.raises(NotFoundError, match="file not found"):
        sandbox.files.get_info("/workspace/missing")


def test_exists_reads_an_omitted_false(rsps, sandbox):
    rsps.add(responses.GET, FILES + "/exists", json={"exists": True})
    assert sandbox.files.exists("/workspace/hello.txt") is True
    rsps.replace(responses.GET, FILES + "/exists", json={})
    assert sandbox.files.exists("/workspace/missing") is False
    assert query(rsps.calls[1]) == {"path": "/workspace/missing"}


def test_make_dir_reads_an_omitted_created(rsps, sandbox):
    directory = entry(
        name="out", path="/workspace/out", type="FILE_ENTRY_TYPE_DIRECTORY"
    )
    rsps.add(
        responses.POST,
        FILES + "/make-directory",
        json={"created": True, "entry": directory},
    )
    result = sandbox.files.make_dir("/workspace/out")
    assert isinstance(result, MakeDirResult)
    assert (result.created, result.entry.type) == (True, "directory")
    assert body_of(rsps.calls[0]) == {"path": "/workspace/out"}
    rsps.replace(responses.POST, FILES + "/make-directory", json={"entry": directory})
    assert sandbox.files.make_dir("/workspace/out").created is False


def test_move_and_remove(rsps, sandbox):
    rsps.add(
        responses.POST,
        FILES + "/move",
        json={"entry": entry(name="new.txt", path="/workspace/new.txt")},
    )
    rsps.add(responses.POST, FILES + "/remove", json={})
    moved = sandbox.files.move("/workspace/old.txt", "/workspace/new.txt")
    assert moved.path == "/workspace/new.txt"
    assert body_of(rsps.calls[0]) == {
        "source": "/workspace/old.txt",
        "destination": "/workspace/new.txt",
    }
    assert sandbox.files.remove("/workspace/new.txt") is None
    assert body_of(rsps.calls[1]) == {"path": "/workspace/new.txt"}


def test_json_errors_are_typed(rsps, sandbox):
    rsps.add(
        responses.POST,
        FILES + "/move",
        json={"id": "bad_request", "message": "outside the workspace"},
        status=400,
    )
    with pytest.raises(InvalidRequestError, match="outside the workspace"):
        sandbox.files.move("/etc/passwd", "/workspace/x")


def test_paths_are_validated_before_sending(rsps, sandbox):
    files = sandbox.files
    calls = [
        lambda: files.upload("", b"x"),
        lambda: files.upload(" ", b"tar", is_archive=True),
        lambda: files.download("", io.BytesIO()),
        lambda: files.download(" ", io.BytesIO(), as_archive=True),
        lambda: files.list(""),
        lambda: files.get_info(""),
        lambda: files.exists(""),
        lambda: files.make_dir(""),
        lambda: files.remove(""),
        lambda: files.move("", "/b"),
        lambda: files.move("/a", ""),
        lambda: files.list("/a", depth=-1),
        lambda: files.upload("/a", 12),
    ]
    for call in calls:
        with pytest.raises(SandboxError):
            call()
    with pytest.raises(SandboxError, match="destination"):
        files.move("/a", "")
    assert len(rsps.calls) == 0
