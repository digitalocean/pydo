# pylint: disable=missing-function-docstring,redefined-outer-name,invalid-name
# pylint: disable=import-outside-toplevel
# Calls such as Sandbox.kill(id, token=...) go through a by-id descriptor that
# pylint reads as the instance method.
# pylint: disable=unexpected-keyword-arg
"""Mocked tests for the Sandbox SDK (``pydo.sandbox``)."""

import json

import pytest
import responses

from pydo.sandbox import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    RateLimitError,
    Sandbox,
    SandboxClient,
    SandboxError,
)

API = "https://sandbox.test"
CONN = {"token": "test-token", "api_url": API}


def raw(sandbox_id, state="SANDBOX_STATE_RUNNING"):
    return {
        "sandbox_id": sandbox_id,
        "template": "coding-base",
        "state": state,
        "size_slug": "mars-2vcpu-4gb",
        "created_at": "2026-11-20T12:00:00Z",
    }


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DIGITALOCEAN_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)


@responses.activate
def test_create_sends_body_and_returns_sandbox():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    sb = Sandbox.create(
        template="coding-base",
        size="s-1vcpu-2gb",
        allow_internet_access=False,
        env_vars={"A": "1"},
        **CONN,
    )
    assert json.loads(responses.calls[0].request.body) == {
        "template": "coding-base",
        "size_slug": "s-1vcpu-2gb",
        "allow_internet_access": False,
        "env_vars": {"A": "1"},
    }
    assert responses.calls[0].request.headers["Authorization"] == "Bearer test-token"
    assert sb.sandbox_id == "sb-1"
    assert sb.state == "SANDBOX_STATE_RUNNING"
    assert sb.info.created_at.year == 2026


@responses.activate
def test_create_defaults_size():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    Sandbox.create(template="coding-base", **CONN)
    assert json.loads(responses.calls[0].request.body) == {
        "template": "coding-base",
        "size_slug": "mars-2vcpu-4gb",
    }


@responses.activate
def test_create_sends_restore_id_and_network_with_the_defaults():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    Sandbox.create(
        restore_from_snapshot_id="snap-1",
        network={"allow_hosts": ["api.github.com"], "allow_ips": ["203.0.113.10"]},
        **CONN,
    )
    assert json.loads(responses.calls[0].request.body) == {
        "template": "coding-base",
        "size_slug": "mars-2vcpu-4gb",
        "restore_from_snapshot_id": "snap-1",
        "network": {"allow_hosts": ["api.github.com"], "allow_ips": ["203.0.113.10"]},
    }


@responses.activate
def test_create_restore_sends_an_explicit_size():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    Sandbox.create(restore_from_snapshot_id="snap-1", size="mars-4vcpu-8gb", **CONN)
    assert json.loads(responses.calls[0].request.body) == {
        "template": "coding-base",
        "restore_from_snapshot_id": "snap-1",
        "size_slug": "mars-4vcpu-8gb",
    }


@responses.activate
def test_create_rejects_bad_restore_and_network_before_sending():
    for kwargs, match in [
        ({"restore_from_snapshot_id": " "}, "restore_from_snapshot_id"),
        ({"restore_from_snapshot_id": "s", "env_vars": {"A": "1"}}, "env_vars"),
        ({"network": {}}, "allow_hosts, allow_ips or vpc_uuid"),
        ({"network": {"allow_host": ["a.com"]}}, "unsupported"),
        (
            {"network": {"allow_hosts": ["a.com"]}, "allow_internet_access": False},
            "allow_internet_access",
        ),
    ]:
        with pytest.raises(SandboxError, match=match):
            Sandbox.create(**kwargs, **CONN)
    assert len(responses.calls) == 0


MOUNT = {
    "path": "/workspace/data",
    "bucket": "my-bucket",
    "prefix": "data/2026",
    "endpoint": "https://nyc3.digitaloceanspaces.com",
    "access_key": "AK",
    "secret_key": "SK",
    "read_only": True,
}


@responses.activate
def test_create_sends_mounts():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    Sandbox.create(mounts=[MOUNT], **CONN)
    assert json.loads(responses.calls[0].request.body)["mounts"] == [MOUNT]


@responses.activate
def test_create_rejects_bad_mounts_before_sending():
    ok = {k: v for k, v in MOUNT.items() if k != "read_only"}
    for mounts, kwargs in [
        ([{**ok, "path": "/data"}], {}),
        ([{**ok, "path": "/workspace"}], {}),
        ([{**ok, "bucket": "b/p"}], {}),
        ([{**ok, "endpoint": "http://x"}], {}),
        ([{**ok, "secret_key": ""}], {}),
        ([{**ok, "color": "red"}], {}),
        ([ok], {"restore_from_snapshot_id": "snap-1"}),
        ([ok] * 9, {}),
    ]:
        with pytest.raises(SandboxError):
            Sandbox.create(mounts=mounts, **kwargs, **CONN)
    assert len(responses.calls) == 0


@responses.activate
def test_rollback_sends_the_snapshot_id_and_updates_info():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    responses.add(
        responses.POST,
        API + "/v2/sandboxes/sb-1/rollback",
        json={"sandbox": {**raw("sb-1"), "restored_from_snapshot_id": "snap-1"}},
        status=200,
    )
    sb = Sandbox.create(**CONN)
    info = sb.rollback("snap-1")
    assert json.loads(responses.calls[1].request.body) == {"snapshot_id": "snap-1"}
    assert info.restored_from_snapshot_id == "snap-1"
    assert sb.info.restored_from_snapshot_id == "snap-1"
    with pytest.raises(SandboxError):
        sb.rollback(" ")


@responses.activate
def test_fork_returns_each_result_in_order():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    responses.add(
        responses.POST,
        API + "/v2/sandboxes/sb-1/fork",
        json={
            "forks": [
                {
                    "sandbox": {
                        "sandbox_id": "sb-2",
                        "state": "SANDBOX_STATE_RUNNING",
                        "size_slug": "mars-2vcpu-4gb",
                        "created_at": "2026-11-20T12:00:00Z",
                        "snapshot_id": "snap-9",
                    }
                },
                {
                    "error": {
                        "id": "too_many_requests",
                        "message": "The team is at its sandbox limit.",
                    }
                },
            ]
        },
        status=201,
    )
    sb = Sandbox.create(**CONN)
    forks = sb.fork(2)
    assert json.loads(responses.calls[1].request.body) == {"count": 2}
    assert [f.sandbox is not None for f in forks] == [True, False]
    assert forks[0].sandbox.sandbox_id == "sb-2"
    assert forks[0].sandbox.template == "coding-base"
    assert forks[0].snapshot_id == "snap-9"
    assert forks[1].error.id == "too_many_requests"
    for bad in (0, 5, True, 1.5):
        with pytest.raises(SandboxError):
            sb.fork(bad)


@responses.activate
def test_create_defaults_the_template():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    Sandbox.create(**CONN)
    assert json.loads(responses.calls[0].request.body) == {
        "template": "coding-base",
        "size_slug": "mars-2vcpu-4gb",
    }


def test_create_validates_before_sending():
    with pytest.raises(SandboxError, match="template"):
        Sandbox.create(template="", **CONN)
    with pytest.raises(TypeError):
        Sandbox.create(
            template="coding-base", timeout=5, **CONN
        )  # pylint: disable=unexpected-keyword-arg
    with pytest.raises(AuthenticationError, match="DIGITALOCEAN_ACCESS_TOKEN"):
        Sandbox.create(template="coding-base")


@responses.activate
def test_token_and_url_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("DIGITALOCEAN_ACCESS_TOKEN", "test-token")
    monkeypatch.setenv("DIGITALOCEAN_API_URL", API)
    responses.add(
        responses.GET, API + "/v2/sandboxes/sb-1", json={"sandbox": raw("sb-1")}
    )
    Sandbox.get("sb-1")
    assert responses.calls[0].request.headers["Authorization"] == "Bearer test-token"


@responses.activate
def test_pause_resume_kill():
    responses.add(
        responses.GET, API + "/v2/sandboxes/sb-1", json={"sandbox": raw("sb-1")}
    )
    sb = Sandbox.get("sb-1", **CONN)
    responses.add(
        responses.POST,
        API + "/v2/sandboxes/sb-1/pause",
        json={"sandbox": raw("sb-1", "SANDBOX_STATE_PAUSED")},
    )
    assert sb.pause().state == "SANDBOX_STATE_PAUSED"
    responses.add(
        responses.POST, API + "/v2/sandboxes/sb-1/resume", json={"sandbox": raw("sb-1")}
    )
    sb.resume()
    assert sb.state == "SANDBOX_STATE_RUNNING"
    responses.add(responses.DELETE, API + "/v2/sandboxes/sb-1", status=204)
    assert sb.kill() is True


@responses.activate
def test_by_id_kill_and_pause_on_the_class():
    responses.add(responses.DELETE, API + "/v2/sandboxes/sb-1", status=204)
    assert Sandbox.kill("sb-1", **CONN) is True
    responses.add(
        responses.POST,
        API + "/v2/sandboxes/sb-2/pause",
        json={"sandbox": raw("sb-2", "SANDBOX_STATE_PAUSED")},
    )
    assert Sandbox.pause("sb-2", **CONN).state == "SANDBOX_STATE_PAUSED"


@responses.activate
def test_kill_returns_false_when_gone():
    responses.add(
        responses.DELETE,
        API + "/v2/sandboxes/gone",
        json={"id": "not_found", "message": "Sandbox not found for your team."},
        status=404,
    )
    assert Sandbox.kill("gone", **CONN) is False


@responses.activate
def test_connect_resumes_a_paused_sandbox():
    responses.add(
        responses.GET,
        API + "/v2/sandboxes/sb-1",
        json={"sandbox": raw("sb-1", "SANDBOX_STATE_PAUSED")},
    )
    responses.add(
        responses.POST, API + "/v2/sandboxes/sb-1/resume", json={"sandbox": raw("sb-1")}
    )
    assert Sandbox.connect("sb-1", **CONN).state == "SANDBOX_STATE_RUNNING"


@responses.activate
def test_list_walks_every_page_and_passes_filters():
    responses.add(
        responses.GET,
        API + "/v2/sandboxes",
        json={"sandboxes": [raw("a")], "next_page_token": "t2"},
    )
    responses.add(responses.GET, API + "/v2/sandboxes", json={"sandboxes": [raw("b")]})
    ids = [
        s.sandbox_id
        for s in Sandbox.list(state="SANDBOX_STATE_RUNNING", limit=1, **CONN)
    ]
    assert ids == ["a", "b"]
    first, second = (c.request.url for c in responses.calls)
    assert "page_size=1" in first and "state=SANDBOX_STATE_RUNNING" in first
    assert "page_token=t2" in second


@responses.activate
def test_list_one_page_at_a_time():
    responses.add(
        responses.GET,
        API + "/v2/sandboxes",
        json={"sandboxes": [raw("a")], "next_page_token": "t2"},
    )
    pages = Sandbox.list(**CONN)
    assert pages.has_next
    assert [s.sandbox_id for s in pages.next_items()] == ["a"]
    assert pages.next_token == "t2"


@responses.activate
def test_with_on_each_listed_sandbox_deletes_every_one():
    responses.add(
        responses.GET,
        API + "/v2/sandboxes",
        json={"sandboxes": [raw("a"), raw("b"), raw("c")]},
    )
    for sandbox_id in "abc":
        responses.add(responses.DELETE, API + "/v2/sandboxes/" + sandbox_id, status=204)
    for sb in Sandbox.list(**CONN):
        with sb:
            pass
    deleted = [c.request.url for c in responses.calls if c.request.method == "DELETE"]
    assert deleted == [API + "/v2/sandboxes/" + s for s in "abc"]


@responses.activate
def test_errors_are_typed():
    body = {"id": "not_found", "message": "Template not found.", "request_id": "req-1"}
    responses.add(responses.POST, API + "/v2/sandboxes", json=body, status=404)
    with pytest.raises(NotFoundError) as info:
        Sandbox.create(template="nope", **CONN)
    assert info.value.status == 404
    assert info.value.code == "not_found"
    assert info.value.request_id == "req-1"
    assert "Template not found" in str(info.value)

    responses.replace(
        responses.POST,
        API + "/v2/sandboxes",
        json={"id": "x", "message": "m"},
        status=409,
    )
    with pytest.raises(ConflictError):
        Sandbox.create(template="b", **CONN)
    responses.replace(
        responses.POST,
        API + "/v2/sandboxes",
        json={"id": "x", "message": "m"},
        status=401,
    )
    with pytest.raises(AuthenticationError):
        Sandbox.create(template="b", **CONN)
    responses.replace(
        responses.POST,
        API + "/v2/sandboxes",
        json={"id": "x", "message": "slow down"},
        status=429,
        headers={"Retry-After": "1"},
    )
    with pytest.raises(RateLimitError) as limited:
        Sandbox.create(template="b", **CONN)
    assert limited.value.retry_after == 1
    responses.add(
        responses.POST,
        API + "/v2/sandboxes/sb-1/pause",
        json={"id": "bad_request", "message": "cannot be paused"},
        status=400,
    )
    with pytest.raises(InvalidRequestError):
        Sandbox.pause("sb-1", **CONN)
    assert issubclass(NotFoundError, SandboxError)


@responses.activate
def test_sandbox_client_binds_options():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    sb = SandboxClient(**CONN).Sandbox.create(template="coding-base")
    assert sb.sandbox_id == "sb-1"


@responses.activate
def test_context_manager_kills_the_sandbox():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    responses.add(responses.DELETE, API + "/v2/sandboxes/sb-1", status=204)
    with Sandbox.create(template="coding-base", **CONN):
        pass
    assert responses.calls[-1].request.method == "DELETE"


GATEWAY_PAGE = {
    "body": "<html>503 Service Unavailable</html>",
    "content_type": "text/html",
}


@responses.activate
def test_kill_retries_a_gateway_html_503():
    responses.add(
        responses.DELETE, API + "/v2/sandboxes/sb-1", status=503, **GATEWAY_PAGE
    )
    responses.add(responses.DELETE, API + "/v2/sandboxes/sb-1", status=204)
    assert Sandbox.kill("sb-1", **CONN) is True
    assert len(responses.calls) == 2


@responses.activate
def test_get_retries_a_gateway_html_502():
    responses.add(responses.GET, API + "/v2/sandboxes/sb-1", status=502, **GATEWAY_PAGE)
    responses.add(
        responses.GET, API + "/v2/sandboxes/sb-1", json={"sandbox": raw("sb-1")}
    )
    assert Sandbox.get("sb-1", **CONN).sandbox_id == "sb-1"
    assert len(responses.calls) == 2


@responses.activate
def test_create_does_not_retry_a_gateway_html_503():
    # A retried create can start a second, untracked sandbox.
    responses.add(responses.POST, API + "/v2/sandboxes", status=503, **GATEWAY_PAGE)
    with pytest.raises(SandboxError) as failed:
        Sandbox.create(template="coding-base", **CONN)
    assert failed.value.status == 503
    assert "text/html" in str(failed.value)
    assert len(responses.calls) == 1


@responses.activate
def test_kill_does_not_retry_a_gateway_html_403():
    responses.add(
        responses.DELETE, API + "/v2/sandboxes/sb-1", status=403, **GATEWAY_PAGE
    )
    with pytest.raises(SandboxError) as failed:
        Sandbox.kill("sb-1", **CONN)
    assert failed.value.status == 403
    assert len(responses.calls) == 1


@responses.activate
def test_context_manager_keeps_the_body_error_when_kill_fails():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    responses.add(
        responses.DELETE,
        API + "/v2/sandboxes/sb-1",
        json={"id": "forbidden", "message": "denied"},
        status=403,
    )
    with pytest.raises(ValueError, match="the test failed"):
        with Sandbox.create(template="coding-base", **CONN):
            raise ValueError("the test failed")


@responses.activate
def test_context_manager_raises_the_kill_error_when_the_body_passed():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    responses.add(
        responses.DELETE,
        API + "/v2/sandboxes/sb-1",
        json={"id": "forbidden", "message": "denied"},
        status=403,
    )
    with pytest.raises(SandboxError) as failed:
        with Sandbox.create(template="coding-base", **CONN):
            pass
    assert failed.value.status == 403


@responses.activate
def test_wait_until_running_polls_a_creating_sandbox():
    responses.add(
        responses.GET,
        API + "/v2/sandboxes/sb-1",
        json={"sandbox": raw("sb-1", "SANDBOX_STATE_CREATING")},
    )
    sb = Sandbox.get("sb-1", **CONN)
    responses.replace(
        responses.GET, API + "/v2/sandboxes/sb-1", json={"sandbox": raw("sb-1")}
    )
    sb.wait_until_running(poll_interval=0.01)
    assert sb.state == "SANDBOX_STATE_RUNNING"


def test_import_pydo_does_not_load_the_sandbox_package():
    import subprocess
    import sys

    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, pydo; print('pydo.sandbox' in sys.modules)",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == "False"


def test_sandbox_is_importable_from_the_package_root_and_loads_lazily():
    import subprocess
    import sys

    code = (
        "import sys, pydo, pydo.aio\n"
        "assert 'pydo.sandbox' not in sys.modules\n"
        "assert 'pydo.aio.sandbox' not in sys.modules\n"
        "from pydo import Sandbox, SandboxClient\n"
        "from pydo.aio import Sandbox as AioSandbox\n"
        "import pydo.sandbox, pydo.aio.sandbox\n"
        "assert Sandbox is pydo.sandbox.Sandbox\n"
        "assert AioSandbox is pydo.aio.sandbox.Sandbox\n"
        "assert Sandbox is not AioSandbox\n"
        "try:\n"
        "    pydo.NoSuchThing\n"
        "except AttributeError:\n"
        "    print('ok')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "ok"


def test_a_missing_sandbox_package_only_breaks_sandbox():
    import subprocess
    import sys

    code = (
        "import sys\n"
        # makes `import pydo.sandbox` raise ImportError
        "sys.modules['pydo.sandbox'] = None\n"
        "import pydo\n"
        "pydo.Client('t')\n"
        "try:\n"
        "    pydo.Sandbox\n"
        "except AttributeError as e:\n"
        "    print('could not be imported' in str(e))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "True"


@responses.activate
def test_fork_defaults_to_one_copy():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    responses.add(
        responses.POST,
        API + "/v2/sandboxes/sb-1/fork",
        json={
            "forks": [
                {
                    "sandbox": {
                        "sandbox_id": "sb-2",
                        "state": "SANDBOX_STATE_RUNNING",
                        "snapshot_id": "snap-9",
                    }
                }
            ]
        },
        status=201,
    )
    sb = Sandbox.create(**CONN)
    assert len(sb.fork()) == 1
    assert json.loads(responses.calls[1].request.body) == {"count": 1}


def preview_body(port=8080, state="INGRESS_URL_STATE_READY"):
    return {
        "ingress_url": {
            "ingress_url_id": "iu-1",
            "sandbox_id": "sb-1",
            "port": port,
            "url": "https://sb-1.nyc3.sandbox.ondigitalocean.com",
            "state": state,
            "created_at": "2026-12-07T12:00:00Z",
        }
    }


@responses.activate
def test_create_sends_ingress_ports():
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw("sb-1")}, status=201
    )
    Sandbox.create(ingress_ports=[8080, 3000], **CONN)
    assert json.loads(responses.calls[0].request.body)["ingress_ports"] == [8080, 3000]


@responses.activate
def test_create_rejects_bad_ingress_ports_before_sending():
    for kwargs, match in [
        ({"ingress_ports": [8080, 8080]}, "duplicate"),
        ({"ingress_ports": [80]}, "between"),
        ({"ingress_ports": [4317]}, "reserved"),
        ({"ingress_ports": list(range(3000, 3006))}, "at most"),
    ]:
        with pytest.raises(SandboxError, match=match):
            Sandbox.create(**kwargs, **CONN)
    assert len(responses.calls) == 0


@responses.activate
def test_get_preview_url_waits_until_ready():
    responses.add(
        responses.GET, API + "/v2/sandboxes/sb-1", json={"sandbox": raw("sb-1")}
    )
    responses.add(
        responses.GET,
        API + "/v2/sandboxes/sb-1/ingress",
        json=preview_body(state="INGRESS_URL_STATE_PENDING"),
    )
    responses.add(
        responses.GET,
        API + "/v2/sandboxes/sb-1/ingress",
        json=preview_body(state="INGRESS_URL_STATE_READY"),
    )
    sb = Sandbox.get("sb-1", **CONN)
    preview = sb.get_preview_url(8080, poll_interval=0.001)
    assert preview.ready is True
    assert preview.url.startswith("https://")
    assert preview.port == 8080
    assert responses.calls[1].request.params["port"] == "8080"
    assert responses.calls[2].request.params["port"] == "8080"


@responses.activate
def test_get_preview_url_without_wait_and_by_id():
    responses.add(
        responses.GET,
        API + "/v2/sandboxes/sb-1/ingress",
        json=preview_body(state="INGRESS_URL_STATE_PENDING"),
    )
    preview = Sandbox.get_preview_url("sb-1", 8080, wait=False, **CONN)
    assert preview.ready is False
    assert preview.state == "INGRESS_URL_STATE_PENDING"


@responses.activate
def test_get_preview_url_maps_http_errors():
    responses.add(
        responses.GET,
        API + "/v2/sandboxes/sb-1/ingress",
        json={
            "id": "invalid_argument",
            "message": "port 3001 is not one of the sandbox's ingress_ports",
        },
        status=400,
    )
    with pytest.raises(InvalidRequestError, match="3001"):
        Sandbox.get_preview_url("sb-1", 3001, wait=False, **CONN)
