# pylint: disable=missing-function-docstring,redefined-outer-name,protected-access
# pylint: disable=invalid-name,unused-argument
# pylint: disable=missing-class-docstring,too-few-public-methods,duplicate-code
"""Mocked tests for async sandbox names, labels, lookup and ``get_or_create``.

Like ``test_sandbox_aio.py``, these swap the generated ``client.sandboxes``
operations for a fake that honours the ``cls`` callback.
"""

from types import SimpleNamespace

import pytest

from pydo.aio.sandbox import (
    AlreadyExistsError,
    ConflictError,
    NotFoundError,
    Sandbox,
    SandboxClient,
)
from pydo.aio.sandbox import sandbox as sandbox_module
from pydo.sandbox import types as sandbox_types

pytestmark = pytest.mark.asyncio

SB = "00000000-0000-4000-8000-000000000001"
HOLDER = "00000000-0000-4000-8000-000000000002"
NAME = "launch-7f3a"
LABELS = {"launch": "launch-7f3a", "rollout": "r-2026-12-17"}
CONFLICT = {
    "id": "name_conflict",
    "message": "A sandbox with this name already exists.",
    "sandbox_id": HOLDER,
}
GONE = {"id": "not_found", "message": "gone"}


def raw(sandbox_id, state="SANDBOX_STATE_RUNNING", **extra):
    return {
        "sandbox_id": sandbox_id,
        "template": "coding-base",
        "state": state,
        "size_slug": "mars-2vcpu-4gb",
        **extra,
    }


class FakeOperations:
    """Answers each operation from ``routes[name]``, a list of ``(status, body)``."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def _op(self, name):
        async def run(*args, cls=None, **kwargs):
            self.calls.append((name, args, kwargs))
            queue = self.routes[name]
            status, body = queue.pop(0) if len(queue) > 1 else queue[0]
            response = SimpleNamespace(status_code=status, headers={})
            return cls(SimpleNamespace(http_response=response), body, {})

        return run

    def __getattr__(self, name):
        return self._op(name)


class FakeClient:
    def __init__(self, routes):
        self.sandboxes = FakeOperations(routes)
        self.closed = False

    async def close(self):
        self.closed = True


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(sandbox_types, "HOLDER_POLL_INTERVAL", 0)
    clients = []

    def install(routes):
        def make(token, api_url):
            client = FakeClient(routes)
            clients.append(client)
            return client

        monkeypatch.setattr(sandbox_module, "_make_client", make)
        return clients

    return install


def names(client):
    return [c[0] for c in client.sandboxes.calls]


async def test_create_sends_name_and_labels(fake):
    clients = fake({"create": [(201, {"sandbox": raw(SB, name=NAME, labels=LABELS)})]})
    sb = await Sandbox.create(name=NAME, labels=LABELS)
    assert clients[0].sandboxes.calls[0][1] == (
        {
            "template": "coding-base",
            "size_slug": "mars-2vcpu-4gb",
            "name": NAME,
            "labels": LABELS,
        },
    )
    assert (sb.name, sb.labels, sb.created) == (NAME, LABELS, True)


async def test_get_with_an_id_reads_the_sandbox(fake):
    clients = fake({"get": [(200, {"sandbox": raw(SB)})]})
    assert (await Sandbox.get(SB)).sandbox_id == SB
    assert clients[0].sandboxes.calls[0][:2] == ("get", (SB,))


async def test_get_with_a_name_lists_by_name(fake):
    clients = fake({"list": [(200, {"sandboxes": [raw(SB, name=NAME)]})]})
    sb = await Sandbox.get(NAME)
    assert sb.sandbox_id == SB
    kwargs = clients[0].sandboxes.calls[0][2]
    assert kwargs["params"] == {"name": NAME}
    assert kwargs["page_size"] == 2
    assert kwargs["state"] is None


async def test_get_with_an_unknown_name_is_not_found_and_closes(fake):
    clients = fake({"list": [(200, {"sandboxes": []})]})
    with pytest.raises(NotFoundError):
        await Sandbox.get(NAME)
    assert clients[0].closed


async def test_list_sends_every_filter_on_every_page(fake):
    clients = fake(
        {
            "list": [
                (200, {"sandboxes": [raw("a")], "next_page_token": "t2"}),
                (200, {"sandboxes": [raw("b")]}),
            ]
        }
    )
    pages = Sandbox.list(labels=LABELS, name=NAME, template="t", state="paused")
    assert [s.sandbox_id async for s in pages] == ["a", "b"]
    first, second = (c[2] for c in clients[0].sandboxes.calls)
    params = {
        "label": ["launch%3Alaunch-7f3a", "rollout%3Ar-2026-12-17"],
        "name": NAME,
        "template": "t",
    }
    assert first["params"] == params and second["params"] == params
    assert first["state"] == second["state"] == "SANDBOX_STATE_PAUSED"
    assert second["page_token"] == "t2"


async def test_a_name_conflict_raises_already_exists_with_the_holder(fake):
    fake({"create": [(409, CONFLICT)]})
    with pytest.raises(AlreadyExistsError) as taken:
        await Sandbox.create(name=NAME)
    assert taken.value.sandbox_id == HOLDER
    assert isinstance(taken.value, ConflictError)


async def test_get_or_create_creates_when_the_name_is_free(fake):
    clients = fake({"create": [(201, {"sandbox": raw(SB, name=NAME)})]})
    sb = await Sandbox.get_or_create(name=NAME, labels=LABELS)
    assert sb.created is True
    assert names(clients[0]) == ["create"]


async def test_get_or_create_waits_for_the_holder_and_returns_it(fake):
    clients = fake(
        {
            "create": [(409, CONFLICT)],
            "get": [
                (200, {"sandbox": raw(HOLDER, "SANDBOX_STATE_CREATING")}),
                (200, {"sandbox": raw(HOLDER)}),
            ],
        }
    )
    sb = await Sandbox.get_or_create(name=NAME)
    assert (sb.sandbox_id, sb.created) == (HOLDER, False)
    assert names(clients[0]) == ["create", "get", "get"]
    assert not clients[0].closed


async def test_get_or_create_retries_when_the_holder_vanishes(fake):
    clients = fake(
        {
            "create": [(409, CONFLICT), (201, {"sandbox": raw(SB)})],
            "get": [(404, GONE)],
        }
    )
    sb = await Sandbox.get_or_create(name=NAME)
    assert (sb.sandbox_id, sb.created) == (SB, True)
    assert names(clients[0]) == ["create", "get", "create"]


async def test_get_or_create_gives_up_after_three_creates_and_closes(fake):
    clients = fake({"create": [(409, CONFLICT)], "get": [(404, GONE)]})
    with pytest.raises(ConflictError) as failed:
        await Sandbox.get_or_create(name=NAME)
    assert not isinstance(failed.value, AlreadyExistsError)
    assert names(clients[0]).count("create") == 3
    assert clients[0].closed


async def test_sandbox_client_binds_get_or_create(fake):
    fake({"create": [(201, {"sandbox": raw(SB)})]})
    sb = await SandboxClient(token="t").Sandbox.get_or_create(name=NAME)
    assert sb.created is True
