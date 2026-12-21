# pylint: disable=missing-function-docstring,redefined-outer-name
# pylint: disable=invalid-name,duplicate-code,protected-access
"""Mocked tests for ``client.sandboxes.upload_file`` and ``download_file``.

The staged file transfer: eight routes on the sandbox API, with the bytes going
to Spaces through presigned URLs. Everything runs through the real HTTP
pipeline, against ``FakeTransfers``.
"""

import hashlib
import io
import os
import pathlib

import pytest
import requests
import responses

from pydo import Client
from pydo.sandbox import (
    ConflictError,
    FileTransferResult,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    SandboxError,
    ServiceError,
    TooLargeError,
    _transfers,
)

from .sandbox_transfer_fake import (
    API,
    LONG_AGO,
    FakeTransfers,
    attach_sync,
)

SANDBOX = "sb-1"
DATA = b"0123456789"
DIGEST = hashlib.sha256(DATA).hexdigest()


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DIGITALOCEAN_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)


@pytest.fixture
def rsps():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture(autouse=True)
def sleeps(monkeypatch):
    """Records every wait instead of sleeping."""
    waited = []
    monkeypatch.setattr("pydo.custom_sandbox_file_transfers.time.sleep", waited.append)
    return waited


@pytest.fixture
def client():
    return Client("test-token", endpoint=API)


@pytest.fixture
def make(rsps, monkeypatch):
    def build(direct=False, **options):
        if not direct:
            monkeypatch.setattr(_transfers, "DIRECT_MAX_BYTES", -1)
            options.setdefault("read_script", [413])
        options.setdefault("upload_polls_before_final", 0)
        options.setdefault("download_polls_before_final", 0)
        return attach_sync(rsps, FakeTransfers(**options))

    return build


def header(req, name):
    for key, value in req.headers.items():
        if key.lower() == name.lower():
            return value
    return None


def bodies(reqs):
    import json  # pylint: disable=import-outside-toplevel

    return [json.loads(r.body) for r in reqs]


def upload(client, source=DATA, path="/workspace/a.bin", **options):
    return client.sandboxes.upload_file(SANDBOX, path, source, **options)


def download(client, dest, path="/workspace/a.bin", **options):
    return client.sandboxes.download_file(SANDBOX, path, dest, **options)


# -- upload ----------------------------------------------------------------


def source_bytes(_tmp):
    return DATA


def source_path(tmp):
    path = tmp / "src.bin"
    path.write_bytes(DATA)
    return str(path)


def source_pathlike(tmp):
    path = tmp / "src.bin"
    path.write_bytes(DATA)
    return pathlib.Path(path)


def source_file(tmp):
    path = tmp / "src.bin"
    path.write_bytes(DATA)
    return open(path, "rb")  # pylint: disable=consider-using-with


def source_bytesio(_tmp):
    return io.BytesIO(DATA)


@pytest.mark.parametrize(
    "factory",
    [source_bytes, source_path, source_pathlike, source_file, source_bytesio],
    ids=["bytes", "path", "pathlike", "file", "bytesio"],
)
def test_upload_sends_every_part_and_commits(client, make, tmp_path, factory):
    fake = make()
    source = factory(tmp_path)
    progress = []
    result = upload(client, source, on_progress=lambda s, t: progress.append((s, t)))
    if hasattr(source, "close"):
        assert not source.closed  # the caller's file is left open
        source.close()

    assert result == FileTransferResult("up-1", 10, DIGEST)
    assert fake.uploaded() == DATA
    assert [len(fake.parts[n]) for n in sorted(fake.parts)] == [4, 4, 2]
    start = bodies(fake.calls("POST", "/upload"))[0]
    assert start == {"path": "/workspace/a.bin", "sha256": DIGEST, "size_bytes": 10}
    assert bodies(fake.calls("POST", "/commit")) == [{"sha256": DIGEST}]
    assert progress[-1] == (10, 10)
    assert [s for s, _ in progress] == sorted(s for s, _ in progress)
    assert len(progress) == 3
    assert not fake.calls("POST", "/cancel")


def test_upload_never_sends_the_token_to_storage(client, make):
    fake = make()
    upload(client)
    assert len(fake.storage_requests()) == 3
    for req in fake.storage_requests():
        assert header(req, "Authorization") is None
    for req in fake.api_requests():
        assert header(req, "Authorization") == "Bearer test-token"


def test_upload_an_empty_file_is_one_empty_part(client, make):
    fake = make()
    result = upload(client, b"")
    assert fake.parts == {1: b""}
    assert result.bytes_written == 0
    assert "size_bytes" not in bodies(fake.calls("POST", "/upload"))[0]


def test_upload_archive_flag_is_passed_through(client, make):
    fake = make()
    upload(client, is_archive=True)
    assert bodies(fake.calls("POST", "/upload"))[0]["is_archive"] is True


def test_upload_file_object_reads_from_its_current_position(client, make):
    fake = make()
    handle = io.BytesIO(b"xxxx" + DATA)
    handle.seek(4)
    upload(client, handle)
    assert fake.uploaded() == DATA


@pytest.mark.parametrize("workers", [1, 2, 8])
def test_upload_works_at_any_concurrency(client, make, workers):
    fake = make(part_size=1)
    upload(client, concurrency=workers)
    assert fake.uploaded() == DATA


def test_upload_polls_with_backoff(client, make, sleeps):
    make(upload_polls_before_final=3)
    upload(client)
    assert sleeps == [1.0, 1.5, 2.25]


def test_a_large_file_asks_for_part_urls_in_batches(client, make, monkeypatch):
    monkeypatch.setattr(_transfers, "PART_URL_BATCH", 3)
    fake = make(part_size=1, inline_limit=3)
    upload(client)
    assert fake.uploaded() == DATA
    asked = [r["part_numbers"] for r in bodies(fake.calls("POST", "/part-upload-urls"))]
    assert asked == [[1, 2, 3], [4, 5, 6], [7, 8, 9], [10]]


def test_urls_close_to_expiry_are_replaced_before_use(client, make):
    fake = make(expires_at=LONG_AGO)
    upload(client)
    asked = [r["part_numbers"] for r in bodies(fake.calls("POST", "/part-upload-urls"))]
    assert asked == [[1, 2, 3]]
    assert fake.uploaded() == DATA


def test_a_refused_url_is_replaced_for_that_part_only(client, make):
    fake = make(put_script={2: [403]})
    upload(client)
    assert fake.uploaded() == DATA
    asked = [r["part_numbers"] for r in bodies(fake.calls("POST", "/part-upload-urls"))]
    assert asked == [[2]]
    puts = [r for r in fake.storage_requests() if r.path == "/up/2"]
    assert len(puts) == 2 and puts[0].version != puts[1].version


def test_a_part_that_fails_once_is_retried(client, make, sleeps):
    fake = make(put_script={2: [500]})
    upload(client)
    assert fake.uploaded() == DATA
    assert sleeps == [0.5]
    assert len([r for r in fake.storage_requests() if r.path == "/up/2"]) == 2


def test_a_dropped_connection_is_retried(client, make, sleeps):
    fake = make(put_script={1: [requests.ConnectionError("reset")]})
    upload(client)
    assert fake.uploaded() == DATA
    assert sleeps == [0.5]


def test_a_part_that_keeps_failing_cancels_the_upload(client, make, sleeps):
    fake = make(put_script={1: [503, 503, 503, 503]})
    with pytest.raises(SandboxError, match="storage refused a part") as caught:
        upload(client)
    assert caught.value.transfer_id == "up-1"
    assert sleeps == [0.5, 1.0, 2.0]
    assert len(fake.calls("POST", "/cancel")) == 1
    assert not fake.calls("POST", "/commit")


def test_a_part_storage_rejects_outright_is_not_retried(client, make, sleeps):
    fake = make(put_script={1: [400]})
    with pytest.raises(SandboxError, match="HTTP 400"):
        upload(client)
    assert sleeps == []
    assert len(fake.calls("POST", "/cancel")) == 1


def test_urls_that_are_always_refused_give_up(client, make):
    fake = make(part_size=10, put_script={1: [403] * 10})
    with pytest.raises(SandboxError, match="keeps refusing"):
        upload(client)
    assert len(fake.calls("POST", "/cancel")) == 1


def test_a_hash_mismatch_from_the_sandbox_is_an_error(client, make):
    fake = make(final_upload={"sha256": "0" * 64})
    with pytest.raises(SandboxError, match="integrity check") as caught:
        upload(client)
    assert caught.value.transfer_id == "up-1"
    assert len(fake.calls("POST", "/cancel")) == 1


@pytest.mark.parametrize(
    "final, message, kind",
    [
        (
            {"status": "failed", "error_message": "no space left on device"},
            "no space left on device",
            SandboxError,
        ),
        ({"status": "failed"}, "the upload failed", SandboxError),
        ({"status": "aborted"}, "the upload was canceled", SandboxError),
    ],
    ids=["error_message", "no_message", "aborted"],
)
def test_a_failed_import_reports_the_error_message(client, make, final, message, kind):
    fake = make(final_upload=final)
    with pytest.raises(kind) as caught:
        upload(client)
    assert caught.value.message == message
    assert caught.value.transfer_id == "up-1"
    assert len(fake.calls("POST", "/cancel")) == 1


def test_the_caller_aborting_cancels_the_upload(client, make):
    fake = make()

    def abort(_sent, _total):
        raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        upload(client, on_progress=abort)
    assert len(fake.calls("POST", "/cancel")) == 1
    assert not fake.calls("POST", "/commit")


@pytest.mark.parametrize(
    "status, kind",
    [
        (400, InvalidRequestError),
        (403, PermissionDeniedError),
        (404, NotFoundError),
        (409, ConflictError),
        (413, TooLargeError),
        (500, ServiceError),
    ],
)
def test_start_errors_are_typed_and_not_retried(client, make, sleeps, status, kind):
    fake = make(start_script=[(status, "refused")])
    with pytest.raises(kind) as caught:
        upload(client)
    assert caught.value.status == status
    assert caught.value.request_id == "req-1"
    assert sleeps == []
    assert len(fake.calls("POST", "/upload")) == 1
    assert not fake.calls("POST", "/cancel")  # nothing was created to cancel


def test_a_busy_sandbox_is_retried_with_backoff(client, make, sleeps):
    fake = make(start_script=[429, 503])
    assert upload(client).transfer_id == "up-1"
    assert sleeps == [0.5, 1.0]
    assert len(fake.calls("POST", "/upload")) == 3


def test_a_sandbox_that_stays_busy_gives_up(client, make, sleeps):
    fake = make(start_script=[429, 429, 429, 429])
    with pytest.raises(RateLimitError):
        upload(client)
    assert sleeps == [0.5, 1.0, 2.0]
    assert len(fake.calls("POST", "/upload")) == 4


def test_a_commit_answered_503_is_committed_again(client, make, sleeps):
    fake = make(commit_script=[503])
    upload(client)
    assert len(fake.calls("POST", "/commit")) == 2
    assert sleeps == [0.5]


@pytest.mark.parametrize(
    "args, kwargs, message",
    [
        (("", DATA), {}, "remote_path"),
        (("/w/a", 123), {}, "`source` must be"),
        (("/w/a", DATA), {"concurrency": 0}, "concurrency"),
        (("/w/a", DATA), {"concurrency": True}, "concurrency"),
        (("/w/a", DATA), {"concurrency": "4"}, "concurrency"),
    ],
)
def test_bad_arguments_fail_before_any_request(client, make, args, kwargs, message):
    fake = make()
    with pytest.raises(SandboxError, match=message):
        client.sandboxes.upload_file(SANDBOX, *args, **kwargs)
    assert not fake.requests


def test_a_missing_local_file_fails_before_any_request(client, make, tmp_path):
    fake = make()
    with pytest.raises(FileNotFoundError):
        upload(client, str(tmp_path / "nope.bin"))
    assert not fake.requests


def test_a_file_that_shrinks_mid_upload_is_an_error(client, make):
    fake = make()
    handle = io.BytesIO(DATA)
    real_read = handle.read

    def short_read(count=-1):
        return real_read(count)[:-1]  # every read comes back one byte short

    handle.read = short_read
    with pytest.raises(SandboxError, match="file changed"):
        upload(client, handle)
    assert not fake.calls("POST", "/commit")


# -- download --------------------------------------------------------------

PAYLOAD = b"hello, sandbox\n"


def test_download_writes_the_file_and_verifies_it(client, make, tmp_path, sleeps):
    fake = make(payload=PAYLOAD, download_polls_before_final=1)
    dest = tmp_path / "out.bin"
    progress = []
    result = download(
        client, str(dest), on_progress=lambda r, t: progress.append((r, t))
    )

    assert result == FileTransferResult("dl-1", len(PAYLOAD), sha(PAYLOAD))
    assert dest.read_bytes() == PAYLOAD
    assert os.listdir(tmp_path) == ["out.bin"]  # the .part file is gone
    assert bodies(fake.calls("POST", "/download")) == [{"path": "/workspace/a.bin"}]
    assert progress[-1] == (len(PAYLOAD), len(PAYLOAD))
    assert sleeps == [1.0]
    assert not fake.calls("POST", "/cancel")


def test_download_never_sends_the_token_to_storage(client, make, tmp_path):
    fake = make(payload=PAYLOAD)
    download(client, tmp_path / "out.bin")
    assert len(fake.storage_requests()) == 1
    assert header(fake.storage_requests()[0], "Authorization") is None
    for req in fake.api_requests():
        assert header(req, "Authorization") == "Bearer test-token"


def test_download_into_a_file_object(client, make):
    make(payload=PAYLOAD)
    sink = io.BytesIO()
    download(client, sink)
    assert sink.getvalue() == PAYLOAD
    assert not sink.closed


def test_download_an_empty_file(client, make, tmp_path):
    make(payload=b"")
    result = download(client, tmp_path / "empty")
    assert (tmp_path / "empty").read_bytes() == b""
    assert result.bytes_written == 0


def test_download_as_archive_passes_the_flag(client, make):
    fake = make(payload=b"tar")
    download(client, io.BytesIO(), "/workspace/dir", as_archive=True)
    assert bodies(fake.calls("POST", "/download")) == [
        {"path": "/workspace/dir", "as_archive": True}
    ]


@pytest.mark.parametrize(
    "final, message",
    [
        ({"sha256": "0" * 64}, "integrity check"),
        ({"bytes_written": "99"}, "incomplete"),
    ],
    ids=["hash", "size"],
)
def test_a_bad_download_leaves_nothing_and_keeps_the_old_file(
    client, make, tmp_path, final, message
):
    fake = make(payload=PAYLOAD, final_download=final)
    dest = tmp_path / "out.bin"
    dest.write_bytes(b"old")
    with pytest.raises(SandboxError, match=message) as caught:
        download(client, dest)
    assert caught.value.transfer_id == "dl-1"
    assert dest.read_bytes() == b"old"
    assert os.listdir(tmp_path) == ["out.bin"]
    assert len(fake.calls("POST", "/cancel")) == 1


def test_a_missing_remote_file_is_not_found(client, make, tmp_path):
    fake = make(final_download={"status": "failed", "error_message": "file not found"})
    with pytest.raises(NotFoundError, match="file not found") as caught:
        download(client, tmp_path / "out.bin")
    assert caught.value.status == 404
    assert os.listdir(tmp_path) == []
    assert len(fake.calls("POST", "/cancel")) == 1


def test_a_failed_download_reports_the_error_message(client, make, tmp_path):
    make(final_download={"status": "failed", "error_message": "export timed out"})
    with pytest.raises(SandboxError) as caught:
        download(client, tmp_path / "out.bin")
    assert caught.value.message == "export timed out"
    assert type(caught.value) is SandboxError  # pylint: disable=unidiomatic-typecheck


def test_an_expired_download_url_is_replaced(client, make, tmp_path):
    fake = make(payload=PAYLOAD, get_script=[403])
    download(client, tmp_path / "out.bin")
    assert (tmp_path / "out.bin").read_bytes() == PAYLOAD
    gets = fake.storage_requests()
    assert len(gets) == 2 and gets[0].version != gets[1].version


@pytest.mark.parametrize(
    "script",
    [[500], [requests.ConnectionError("reset")], [429, 503]],
    ids=["500", "connection", "429_then_503"],
)
def test_a_flaky_fetch_starts_over(client, make, tmp_path, sleeps, script):
    make(payload=PAYLOAD, get_script=list(script))
    download(client, tmp_path / "out.bin")
    assert (tmp_path / "out.bin").read_bytes() == PAYLOAD
    assert sleeps == [0.5, 1.0][: len(script)]


def test_a_fetch_that_keeps_failing_gives_up(client, make, tmp_path, sleeps):
    fake = make(payload=PAYLOAD, get_script=[500] * 4)
    with pytest.raises(SandboxError, match="HTTP 500"):
        download(client, tmp_path / "out.bin")
    assert sleeps == [0.5, 1.0, 2.0]
    assert os.listdir(tmp_path) == []
    assert len(fake.calls("POST", "/cancel")) == 1


def test_storage_rejecting_the_fetch_is_not_retried(client, make, tmp_path, sleeps):
    make(payload=PAYLOAD, get_script=[404])
    with pytest.raises(SandboxError, match="HTTP 404"):
        download(client, tmp_path / "out.bin")
    assert sleeps == []


def test_a_restart_into_a_stream_that_cannot_rewind_is_an_error(client, make):
    class Pipe:  # pylint: disable=too-few-public-methods
        """A write-only stream: no seek, no truncate."""

        def __init__(self):
            self.data = b""

        def write(self, data):
            self.data += data

    make(payload=PAYLOAD, get_script=[500])
    with pytest.raises(SandboxError, match="cannot be rewound"):
        download(client, Pipe())


@pytest.mark.parametrize(
    "status, kind",
    [(404, NotFoundError), (413, TooLargeError), (409, ConflictError)],
)
def test_download_start_errors_are_typed(client, make, tmp_path, status, kind):
    fake = make(download_start_script=[(status, "refused")])
    with pytest.raises(kind):
        download(client, tmp_path / "out.bin")
    assert os.listdir(tmp_path) == []
    assert not fake.calls("POST", "/cancel")


def test_download_start_retries_a_busy_sandbox(client, make, tmp_path, sleeps):
    make(payload=PAYLOAD, download_start_script=[429])
    download(client, tmp_path / "out.bin")
    assert sleeps == [0.5]


def test_a_bad_destination_fails_before_any_request(client, make, tmp_path):
    fake = make(payload=PAYLOAD)
    with pytest.raises(FileNotFoundError):
        download(client, tmp_path / "missing-dir" / "out.bin")
    with pytest.raises(SandboxError, match="`dest` must be"):
        download(client, 123)
    with pytest.raises(SandboxError, match="remote_path"):
        download(client, io.BytesIO(), "")
    assert not fake.requests


# -- direct small-file routes ---------------------------------------------


@pytest.mark.parametrize(
    "size", [0, len(DATA), _transfers.DIRECT_MAX_BYTES], ids=["empty", "below", "exact"]
)
def test_direct_upload_boundaries(client, make, size):
    fake = make(direct=True)
    payload = DATA if size == len(DATA) else b"x" * size
    progress = []

    result = upload(
        client, payload, on_progress=lambda done, total: progress.append((done, total))
    )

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


def test_direct_upload_encodes_path_and_archive_flag(client, make):
    fake = make(direct=True)
    path = "/workspace/a b/#?&%.bin"
    upload(client, path=path, is_archive=True)
    [request] = fake.calls("POST", "/write")
    assert request.query == {"path": path, "is_archive": "true"}


def test_direct_upload_reads_from_the_current_position(client, make):
    fake = make(direct=True)
    source = io.BytesIO(b"prefix" + DATA)
    source.seek(6)
    upload(client, source)
    assert fake.direct_upload == DATA


def test_direct_upload_retries_a_busy_sandbox(client, make, sleeps):
    fake = make(direct=True, write_script=[503])
    assert upload(client).transfer_id is None
    assert len(fake.calls("POST", "/write")) == 2
    assert sleeps == [0.5]


def test_direct_upload_retries_a_network_failure_from_the_start(client, make):
    fake = make(direct=True, write_script=[requests.ConnectionError("reset")])
    assert upload(client).transfer_id is None
    assert fake.direct_upload == DATA
    assert len(fake.calls("POST", "/write")) == 2


def test_upload_above_the_cutoff_still_stages(client, make, monkeypatch):
    fake = make(direct=True)
    monkeypatch.setattr(_transfers, "DIRECT_MAX_BYTES", len(DATA))
    result = upload(client, DATA + b"x")
    assert result == FileTransferResult("up-1", len(DATA) + 1, sha(DATA + b"x"))
    assert fake.uploaded() == DATA + b"x"
    assert len(fake.calls("POST", "/upload")) == 1
    assert fake.storage_requests()
    assert not fake.calls("POST", "/write")


def test_direct_download_is_one_verified_atomic_transfer(client, make, tmp_path):
    payload = PAYLOAD + b"\x00DOWSSHA1-not-the-footer"
    fake = make(direct=True, payload=payload)
    dest = tmp_path / "out.bin"
    dest.write_bytes(b"old")
    progress = []

    result = download(
        client, dest, on_progress=lambda done, total: progress.append((done, total))
    )

    assert result == FileTransferResult(None, len(payload), sha(payload))
    assert dest.read_bytes() == payload
    assert os.listdir(tmp_path) == ["out.bin"]
    [request] = fake.calls("GET", "/read")
    assert request.query == {"path": "/workspace/a.bin", "as_archive": "false"}
    assert header(request, "Authorization") == "Bearer test-token"
    assert len(fake.api_requests()) == 1
    assert not fake.calls("POST", "/download")
    assert not fake.storage_requests()
    assert progress == [(len(payload), len(payload))]


def test_direct_download_of_an_empty_file_uses_only_its_footer(client, make):
    fake = make(direct=True, payload=b"")
    sink = io.BytesIO()
    assert download(client, sink) == FileTransferResult(None, 0, sha(b""))
    assert sink.getvalue() == b""
    assert len(fake.calls("GET", "/read")) == 1


def test_archive_download_always_uses_staged_with_direct_enabled(client, make):
    fake = make(direct=True, payload=b"tar")
    path = "/workspace/a dir/#?&%"
    sink = io.BytesIO()
    result = download(client, sink, path=path, as_archive=True)
    assert sink.getvalue() == b"tar"
    assert result == FileTransferResult("dl-1", 3, sha(b"tar"))
    assert not fake.calls("GET", "/read")
    assert bodies(fake.calls("POST", "/download")) == [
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
def test_invalid_direct_download_never_falls_back_or_replaces_the_destination(
    client, make, tmp_path, body, message
):
    fake = make(direct=True, direct_read_body=body)
    dest = tmp_path / "out.bin"
    dest.write_bytes(b"old")
    with pytest.raises(SandboxError, match=message):
        download(client, dest)
    assert dest.read_bytes() == b"old"
    assert os.listdir(tmp_path) == ["out.bin"]
    assert len(fake.calls("GET", "/read")) == 1
    assert not fake.calls("POST", "/download")
    assert not fake.storage_requests()


def test_direct_download_only_a_413_falls_back_to_staged(client, make, tmp_path):
    fake = make(direct=True, payload=PAYLOAD, read_script=[(413, "too large")])
    dest = tmp_path / "out.bin"
    result = download(client, dest)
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
def test_direct_download_other_errors_never_fall_back(
    client, make, tmp_path, sleeps, status, kind
):  # pylint: disable=too-many-arguments
    attempts = 4 if status in (429, 503) else 1
    fake = make(direct=True, payload=PAYLOAD, read_script=[status] * attempts)
    dest = tmp_path / "out.bin"
    with pytest.raises(kind):
        download(client, dest)
    assert len(fake.calls("GET", "/read")) == attempts
    assert sleeps == ([0.5, 1.0, 2.0] if attempts == 4 else [])
    assert not fake.calls("POST", "/download")
    assert not fake.storage_requests()
    assert os.listdir(tmp_path) == []


def test_direct_download_network_retry_does_not_duplicate_a_sink(client, make):
    class Pipe:  # pylint: disable=too-few-public-methods
        """A write-only destination that cannot be rewound."""

        def __init__(self):
            self.data = b""

        def write(self, data):
            self.data += data

    fake = make(
        direct=True,
        payload=PAYLOAD,
        read_script=[requests.ConnectionError("reset")],
    )
    sink = Pipe()
    assert download(client, sink).transfer_id is None
    assert sink.data == PAYLOAD
    assert len(fake.calls("GET", "/read")) == 2


# -- the pure pieces -------------------------------------------------------


@pytest.mark.parametrize(
    "size, part_size, count",
    [
        (0, 16, 1),
        (1, 16, 1),
        (16, 16, 1),
        (17, 16, 2),
        (50 * 1024**3, 16 * 1024**2, 3200),
    ],
)
def test_part_count(size, part_size, count):
    assert _transfers.part_count(size, part_size) == count


@pytest.mark.parametrize(
    "number, expected",
    [(1, (0, 4)), (2, (4, 4)), (3, (8, 2))],
)
def test_part_range(number, expected):
    assert _transfers.part_range(number, 10, 4) == expected


@pytest.mark.parametrize(
    "raw, size, ok",
    [
        ("4", 10, True),
        (4, 10, True),
        ("0", 10, False),
        (None, 10, False),
        (1, 10001, False),
    ],
)
def test_check_part_size(raw, size, ok):
    if ok:
        assert _transfers.check_part_size(raw, size) == int(raw)
    else:
        with pytest.raises(SandboxError):
            _transfers.check_part_size(raw, size)


@pytest.mark.parametrize(
    "status, retry_after, attempt, expected",
    [
        (429, None, 0, 0.5),
        (503, None, 2, 2.0),
        (503, 7, 0, 7.0),
        (503, None, 3, None),
        (500, None, 0, None),
        (404, None, 0, None),
    ],
)
def test_transfer_retry_delay(status, retry_after, attempt, expected):
    err = SandboxError("x", status=status, retry_after=retry_after)
    assert _transfers.transfer_retry_delay(attempt, err) == expected


@pytest.mark.parametrize(
    "attempt, expected",
    [(0, 1.0), (1, 1.5), (2, 2.25), (6, 5.0), (50, 5.0)],
)
def test_poll_delay_backs_off_to_a_ceiling(attempt, expected):
    assert _transfers.poll_delay(attempt) == pytest.approx(expected)
