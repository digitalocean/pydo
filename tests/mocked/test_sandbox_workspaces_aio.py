# pylint: disable=missing-function-docstring,redefined-outer-name,invalid-name
# pylint: disable=missing-class-docstring,too-few-public-methods,unused-argument
"""Mocked tests for async sandbox workspaces (``pydo.aio.sandbox``).

Fakes the generated operations (honouring ``cls``), like the other async tests.
"""

from types import SimpleNamespace

import pytest

from pydo.aio.sandbox import (
    ConflictError,
    Sandbox,
    SandboxError,
    SandboxTimeoutError,
    Workspace,
)
from pydo.aio.sandbox import sandbox as sandbox_module
from pydo.aio.sandbox import workspaces as workspaces_module

pytestmark = pytest.mark.asyncio


def ws(state="WORKSPACE_STATE_AVAILABLE", workspace_id="w-1", **extra):
    out = {
        "workspace_id": workspace_id,
        "name": "my-ws",
        "size_limit_gib": 1,
        "state": state,
        "created_at": "2026-11-20T12:00:00Z",
    }
    out.update(extra)
    return out


class FakeOperations:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __getattr__(self, name):
        async def run(*args, cls=None, **kwargs):
            self.calls.append((name, args, kwargs))
            queue = self.routes[name]
            status, body = queue.pop(0) if len(queue) > 1 else queue[0]
            response = SimpleNamespace(status_code=status, headers={})
            return cls(SimpleNamespace(http_response=response), body, {})

        return run


class FakeClient:
    def __init__(self, routes):
        self.sandboxes = FakeOperations(routes)
        self.closed = False

    async def close(self):
        self.closed = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()


@pytest.fixture
def install(monkeypatch):
    clients = []

    def make(**routes):
        def factory(token, api_url, region=None):
            client = FakeClient(routes)
            clients.append(client)
            return client

        monkeypatch.setattr(workspaces_module, "_make_client", factory)
        monkeypatch.setattr(sandbox_module, "_make_client", factory)
        return clients

    return make


async def test_create_get_delete(install):
    clients = install(
        create_workspace=[(201, {"workspace": ws("WORKSPACE_STATE_CREATING")})],
        get_workspace=[(200, {"workspace": ws()})],
        delete_workspace=[(204, None)],
    )
    workspace = await Workspace.create(3, name="my-ws")
    assert clients[0].sandboxes.calls[0][:2] == (
        "create_workspace",
        ({"size_limit_gib": 3, "name": "my-ws"},),
    )
    assert workspace.state == "WORKSPACE_STATE_CREATING"
    assert (await Workspace.get("w-1")).size_limit_gib == 1
    assert await workspace.delete() is True
    await workspace.close()
    assert clients[0].closed


async def test_validation_and_typed_errors(install):
    install(delete_workspace=[(409, {"id": "conflict", "message": "attached"})])
    for bad in (0, 101, "1", True):
        with pytest.raises(SandboxError, match="size_limit_gib"):
            await Workspace.create(bad)
    with pytest.raises(SandboxError, match="workspace_id"):
        await Workspace.get("")
    with pytest.raises(ConflictError, match="attached"):
        await Workspace.delete("w-1")


async def test_by_id_delete_returns_false_when_gone_and_closes(install):
    clients = install(delete_workspace=[(404, {"id": "not_found", "message": "gone"})])
    assert await Workspace.delete("gone") is False
    assert clients[0].closed


async def test_list_filters_pages_and_async_for(install):
    clients = install(
        list_workspaces=[
            (200, {"workspaces": [ws(workspace_id="a")], "next_page_token": "t2"}),
            (200, {"workspaces": [ws(workspace_id="b")]}),
        ]
    )
    pages = Workspace.list(state="WORKSPACE_STATE_AVAILABLE", limit=1)
    assert [w.workspace_id async for w in pages] == ["a", "b"]
    assert not pages.has_next
    first, second = clients[0].sandboxes.calls
    assert (first[2]["state"], first[2]["page_size"], first[2]["page_token"]) == (
        "WORKSPACE_STATE_AVAILABLE",
        1,
        None,
    )
    assert second[2]["page_token"] == "t2"
    await pages.close()
    assert clients[0].closed


async def test_wait_until_available_polls_fails_and_times_out(install):
    install(
        get_workspace=[
            (200, {"workspace": ws("WORKSPACE_STATE_RELEASING")}),
            (200, {"workspace": ws()}),
        ]
    )
    workspace = await Workspace.get("w-1")
    # first get already consumed RELEASING; refresh reads AVAILABLE
    await workspace.wait_until_available(poll_interval=0.01)
    assert workspace.state == "WORKSPACE_STATE_AVAILABLE"

    install(get_workspace=[(200, {"workspace": ws("WORKSPACE_STATE_FAILED")})])
    with pytest.raises(SandboxError, match="failed"):
        await (await Workspace.get("w-1")).wait_until_available()

    install(get_workspace=[(200, {"workspace": ws("WORKSPACE_STATE_RELEASING")})])
    with pytest.raises(SandboxTimeoutError, match="RELEASING"):
        await (await Workspace.get("w-1")).wait_until_available(
            timeout=0.05, poll_interval=0.01
        )


async def test_sandbox_create_sends_workspace_id_and_validates(install):
    clients = install(
        create=[
            (
                201,
                {
                    "sandbox": {
                        "sandbox_id": "sb-1",
                        "template": "coding-base",
                        "state": "SANDBOX_STATE_RUNNING",
                        "workspace_id": "w-1",
                    }
                },
            )
        ]
    )
    sandbox = await Sandbox.create(workspace_id="w-1")
    assert clients[0].sandboxes.calls[0][1][0]["workspace_id"] == "w-1"
    assert sandbox.info.workspace_id == "w-1"
    with pytest.raises(SandboxError, match="workspace_id"):
        await Sandbox.create(workspace_id="w-1", restore_from_snapshot_id="s-1")
    with pytest.raises(SandboxError, match="workspace_id"):
        await Sandbox.create(
            workspace_id="w-1",
            mounts=[
                {
                    "path": "/workspace/d",
                    "bucket": "b",
                    "endpoint": "https://x.test",
                    "access_key": "a",
                    "secret_key": "s",
                }
            ],
        )
    assert len(clients) == 1
