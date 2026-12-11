# pylint: disable=missing-function-docstring,redefined-outer-name,invalid-name
# Calls such as Workspace.get(id, token=...) go through a by-id descriptor that
# pylint reads as the instance method.
# pylint: disable=unexpected-keyword-arg
"""Mocked tests for sandbox workspaces (``pydo.sandbox``), through the real pipeline."""

import json

import pytest
import responses

from pydo.sandbox import (
    ConflictError,
    Sandbox,
    SandboxClient,
    SandboxError,
    SandboxTimeoutError,
    Workspace,
)

API = "https://sandbox.test"
CONN = {"token": "test-token", "api_url": API}
BASE = API + "/v2/sandboxes/workspaces"


def ws(state="WORKSPACE_STATE_AVAILABLE", workspace_id="w-1", **extra):
    out = {
        "workspace_id": workspace_id,
        "name": "my-ws",
        "size_limit_gib": 1,
        "state": state,
        "attached_sandbox_id": "",
        "last_saved_at": "2026-11-20T12:30:00Z",
        "created_at": "2026-11-20T12:00:00Z",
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


def body_of(mock, index=-1):
    return json.loads(mock.calls[index].request.body)


def test_create_sends_size_and_name_and_parses_the_record(rsps):
    rsps.add(responses.POST, BASE, json={"workspace": ws()}, status=201)
    workspace = Workspace.create(2, name="my-ws", **CONN)
    assert body_of(rsps) == {"size_limit_gib": 2, "name": "my-ws"}
    assert (workspace.workspace_id, workspace.name, workspace.size_limit_gib) == (
        "w-1",
        "my-ws",
        1,
    )
    assert workspace.attached_sandbox_id is None
    assert workspace.info.created_at.year == 2026
    assert workspace.info.last_saved_at.minute == 30


def test_create_without_name_sends_only_the_size(rsps):
    rsps.add(responses.POST, BASE, json={"workspace": ws()}, status=201)
    Workspace.create(1, **CONN)
    assert body_of(rsps) == {"size_limit_gib": 1}


def test_create_validates_before_sending(rsps):
    for bad in (0, 101, -1, "1", 1.5, True, None):
        with pytest.raises(SandboxError, match="size_limit_gib"):
            Workspace.create(bad, **CONN)
    with pytest.raises(SandboxError, match="name"):
        Workspace.create(1, name=" ", **CONN)
    with pytest.raises(TypeError):
        Workspace.create(1, timeout=5, **CONN)  # pylint: disable=unexpected-keyword-arg
    assert len(rsps.calls) == 0


def test_get_and_refresh(rsps):
    rsps.add(
        responses.GET,
        BASE + "/w-1",
        json={"workspace": ws("WORKSPACE_STATE_ATTACHED", attached_sandbox_id="sb-1")},
    )
    workspace = Workspace.get("w-1", **CONN)
    assert workspace.state == "WORKSPACE_STATE_ATTACHED"
    assert workspace.attached_sandbox_id == "sb-1"
    rsps.add(responses.GET, BASE + "/w-1", json={"workspace": ws()})
    assert workspace.refresh().state == "WORKSPACE_STATE_AVAILABLE"
    with pytest.raises(SandboxError, match="workspace_id"):
        Workspace.get("", **CONN)


def test_delete_by_id_on_the_instance_and_conflict(rsps):
    rsps.add(responses.DELETE, BASE + "/w-1", status=204)
    assert Workspace.delete("w-1", **CONN) is True
    rsps.add(
        responses.DELETE,
        BASE + "/gone",
        json={"id": "not_found", "message": "gone"},
        status=404,
    )
    assert Workspace.delete("gone", **CONN) is False
    rsps.add(
        responses.DELETE,
        BASE + "/busy",
        json={"id": "conflict", "message": "workspace is attached"},
        status=409,
    )
    with pytest.raises(ConflictError, match="attached"):
        Workspace.delete("busy", **CONN)
    rsps.add(responses.GET, BASE + "/w-1", json={"workspace": ws()})
    assert Workspace.get("w-1", **CONN).delete() is True


def test_list_filters_by_state_and_walks_every_page(rsps):
    rsps.add(
        responses.GET,
        BASE,
        json={"workspaces": [ws(workspace_id="a")], "next_page_token": "t2"},
    )
    rsps.add(responses.GET, BASE, json={"workspaces": [ws(workspace_id="b")]})
    ids = [
        w.workspace_id
        for w in Workspace.list(state="WORKSPACE_STATE_AVAILABLE", limit=1, **CONN)
    ]
    assert ids == ["a", "b"]
    assert "state=WORKSPACE_STATE_AVAILABLE" in rsps.calls[0].request.url
    assert "page_size=1" in rsps.calls[0].request.url
    assert "page_token=t2" in rsps.calls[1].request.url


def test_list_one_page_at_a_time(rsps):
    rsps.add(responses.GET, BASE, json={"workspaces": [ws()], "next_page_token": "t2"})
    pages = Workspace.list(**CONN)
    assert pages.has_next
    assert len(pages.next_items()) == 1
    assert pages.next_token == "t2"


def test_wait_until_available_polls_until_available(rsps):
    rsps.add(
        responses.GET,
        BASE + "/w-1",
        json={"workspace": ws("WORKSPACE_STATE_RELEASING")},
    )
    rsps.add(responses.GET, BASE + "/w-1", json={"workspace": ws()})
    workspace = Workspace.get("w-1", **CONN)
    assert workspace.wait_until_available(poll_interval=0.01) is workspace
    assert workspace.state == "WORKSPACE_STATE_AVAILABLE"


def test_wait_until_available_fails_on_failed_and_times_out(rsps):
    rsps.add(
        responses.GET, BASE + "/w-1", json={"workspace": ws("WORKSPACE_STATE_FAILED")}
    )
    with pytest.raises(SandboxError, match="failed"):
        Workspace.get("w-1", **CONN).wait_until_available()
    rsps.add(
        responses.GET,
        BASE + "/w-2",
        json={"workspace": ws("WORKSPACE_STATE_RELEASING", workspace_id="w-2")},
    )
    with pytest.raises(SandboxTimeoutError, match="RELEASING"):
        Workspace.get("w-2", **CONN).wait_until_available(
            timeout=0.05, poll_interval=0.01
        )


def test_sandbox_create_sends_workspace_id(rsps):
    rsps.add(
        responses.POST,
        API + "/v2/sandboxes",
        json={
            "sandbox": {
                "sandbox_id": "sb-1",
                "template": "coding-base",
                "state": "SANDBOX_STATE_RUNNING",
                "workspace_id": "w-1",
            }
        },
        status=201,
    )
    sandbox = Sandbox.create(workspace_id="w-1", **CONN)
    assert body_of(rsps)["workspace_id"] == "w-1"
    assert sandbox.info.workspace_id == "w-1"


def test_sandbox_create_rejects_bad_workspace_combinations(rsps):
    for kwargs in (
        {"workspace_id": " "},
        {"workspace_id": "w-1", "restore_from_snapshot_id": "snap-1"},
        {
            "workspace_id": "w-1",
            "mounts": [
                {
                    "path": "/workspace/d",
                    "bucket": "b",
                    "endpoint": "https://x.test",
                    "access_key": "a",
                    "secret_key": "s",
                }
            ],
        },
    ):
        with pytest.raises(SandboxError, match="workspace_id"):
            Sandbox.create(**kwargs, **CONN)
    assert len(rsps.calls) == 0


def test_client_binds_the_connection(rsps):
    rsps.add(responses.POST, BASE, json={"workspace": ws()}, status=201)
    client = SandboxClient(**CONN)
    workspace = client.Workspace.create(1)
    assert workspace.workspace_id == "w-1"
    assert rsps.calls[0].request.headers["Authorization"] == "Bearer test-token"
    rsps.add(responses.DELETE, BASE + "/w-1", status=204)
    assert client.Workspace.delete("w-1") is True


@responses.activate
def test_create_sends_an_idempotency_key_by_default_and_honors_yours():
    import re

    responses.add(responses.POST, BASE, json={"workspace": ws()}, status=201)
    Workspace.create(1, **CONN)
    Workspace.create(1, idempotency_key="mine", **CONN)
    first, second = (c.request.headers.get("Idempotency-Key") for c in responses.calls)
    assert re.match(r"^[0-9a-f-]{36}$", first)
    assert second == "mine"
