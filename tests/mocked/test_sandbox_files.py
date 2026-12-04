# pylint: disable=missing-function-docstring,redefined-outer-name
# pylint: disable=invalid-name,duplicate-code
"""Mocked tests for sandbox files (``pydo.sandbox``), through the real pipeline."""

import hashlib
import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import pytest
import responses

from pydo.sandbox import (
    FileEntry,
    InvalidRequestError,
    MakeDirResult,
    NotFoundError,
    Sandbox,
    SandboxError,
    ServiceError,
    WriteInfo,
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
def transfers(rsps, sandbox):
    """The staged transfer routes and Spaces, behind ``sandbox.files``."""

    def build(**options):
        options.setdefault("upload_polls_before_final", 0)
        options.setdefault("download_polls_before_final", 0)
        options.setdefault("part_size", 1024)
        return attach_sync(rsps, FakeTransfers(**options))

    return build


def test_write_text_goes_through_the_staged_upload(transfers, sandbox):
    fake = transfers()
    info = sandbox.files.write("/workspace/hello.txt", "héllo")
    assert info == WriteInfo(path="/workspace/hello.txt", bytes_written=6)
    assert fake.uploaded() == "héllo".encode("utf-8")
    start = json.loads(fake.calls("POST", "/upload")[0].body)
    assert start == {
        "path": "/workspace/hello.txt",
        "sha256": hashlib.sha256("héllo".encode("utf-8")).hexdigest(),
        "size_bytes": 6,
    }
    assert not fake.calls("POST", "/cancel")


def test_write_bytes_and_archive(transfers, sandbox):
    fake = transfers()
    sandbox.files.write("/workspace/a.bin", b"\x00\xff\x10")
    assert fake.uploaded() == b"\x00\xff\x10"
    info = sandbox.files.write_archive("/workspace/out", b"tar")
    assert info == WriteInfo(path="/workspace/out", bytes_written=3)
    starts = [json.loads(r.body) for r in fake.calls("POST", "/upload")]
    assert "is_archive" not in starts[0]
    assert starts[1]["is_archive"] is True


def test_write_an_empty_file(transfers, sandbox):
    fake = transfers()
    assert sandbox.files.write("/workspace/empty", "").bytes_written == 0
    assert fake.parts == {1: b""}


def test_write_splits_the_body_into_parts(transfers, sandbox):
    fake = transfers(part_size=3)
    sandbox.files.write("/workspace/a.bin", b"0123456789")
    assert sorted(len(p) for p in fake.parts.values()) == [1, 3, 3, 3]


def test_read_returns_the_file(transfers, sandbox):
    fake = transfers(payload=b"hello\n")
    assert sandbox.files.read("/workspace/hello.txt") == b"hello\n"
    assert json.loads(fake.calls("POST", "/download")[0].body) == {
        "path": "/workspace/hello.txt"
    }
    assert sandbox.files.read_text("/workspace/hello.txt") == "hello\n"


def test_read_an_empty_file(transfers, sandbox):
    transfers(payload=b"")
    assert sandbox.files.read("/workspace/empty") == b""


def test_read_archive_asks_for_a_tar(transfers, sandbox):
    fake = transfers(payload=b"tar-bytes")
    assert sandbox.files.read_archive("/workspace/dir") == b"tar-bytes"
    assert json.loads(fake.calls("POST", "/download")[0].body) == {
        "path": "/workspace/dir",
        "as_archive": True,
    }


def test_read_rejects_a_download_that_fails_its_checksum(transfers, sandbox):
    transfers(payload=b"hello", final_download={"sha256": "0" * 64})
    with pytest.raises(SandboxError, match="integrity check"):
        sandbox.files.read("/workspace/hello.txt")


def test_read_of_a_missing_file_is_not_found(transfers, sandbox):
    transfers(final_download={"status": "failed", "error_message": "file not found"})
    with pytest.raises(NotFoundError, match="file not found"):
        sandbox.files.read("/workspace/missing")


def test_a_busy_sandbox_is_retried_then_raised(transfers, sandbox, sleeps):
    fake = transfers(start_script=[503, 503, 503, 503])
    with pytest.raises(ServiceError):
        sandbox.files.write("/workspace/a.txt", "x")
    assert sleeps == [0.5, 1.0, 2.0]
    assert len(fake.calls("POST", "/upload")) == 4


def test_a_download_start_answered_503_is_retried(transfers, sandbox, sleeps):
    fake = transfers(download_start_script=[503], payload=b"x")
    assert sandbox.files.read("/workspace/a.txt") == b"x"
    assert sleeps == [0.5]
    assert len(fake.calls("POST", "/download")) == 2


def test_other_errors_are_not_retried(transfers, sandbox, sleeps):
    fake = transfers(start_script=[(400, "bad path")])
    with pytest.raises(InvalidRequestError, match="bad path"):
        sandbox.files.write("/workspace/a.txt", "x")
    assert sleeps == []
    assert len(fake.calls("POST", "/upload")) == 1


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
        lambda: files.write("", "x"),
        lambda: files.write_archive(" ", b"tar"),
        lambda: files.read(""),
        lambda: files.read_text(""),
        lambda: files.read_archive(""),
        lambda: files.list(""),
        lambda: files.get_info(""),
        lambda: files.exists(""),
        lambda: files.make_dir(""),
        lambda: files.remove(""),
        lambda: files.move("", "/b"),
        lambda: files.move("/a", ""),
        lambda: files.list("/a", depth=-1),
        lambda: files.write("/a", 12),
    ]
    for call in calls:
        with pytest.raises(SandboxError):
            call()
    with pytest.raises(SandboxError, match="destination"):
        files.move("/a", "")
    assert len(rsps.calls) == 0
