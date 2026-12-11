# pylint: disable=missing-function-docstring,redefined-outer-name,invalid-name
# pylint: disable=missing-class-docstring,too-few-public-methods,unused-argument
"""Mocked tests for async sandbox ingress ports and preview URLs (``pydo.aio.sandbox``).

Fakes the generated operations (honouring ``cls``), like the other async tests.
"""

from types import SimpleNamespace

import pytest

from pydo.aio.sandbox import Sandbox, SandboxError, SandboxTimeoutError
from pydo.aio.sandbox import sandbox as sandbox_module

pytestmark = pytest.mark.asyncio

SBX = {
    "sandbox_id": "sb-1",
    "template": "coding-base",
    "state": "SANDBOX_STATE_RUNNING",
}


def ingress(state="INGRESS_URL_STATE_READY", port=3000):
    return {
        "ingress_url": {
            "ingress_url_id": "iu-1",
            "sandbox_id": "sb-1",
            "port": port,
            "url": "https://iu-1.ric1.sandbox.example.com",
            "state": state,
            "created_at": "2026-12-08T08:52:38Z",
        }
    }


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

    async def close(self):
        pass


@pytest.fixture
def install(monkeypatch):
    clients = []

    def make(**routes):
        def factory(token, api_url, region=None):
            client = FakeClient(routes)
            clients.append(client)
            return client

        monkeypatch.setattr(sandbox_module, "_make_client", factory)
        return clients

    return make


async def test_create_sends_ingress_ports(install):
    clients = install(create=[(201, {"sandbox": SBX})])
    await Sandbox.create(ingress_ports=[3000, 5173])
    assert clients[0].sandboxes.calls[0][1][0]["ingress_ports"] == [3000, 5173]


async def test_create_refuses_bad_ports_before_any_request(install):
    clients = install(create=[(201, {"sandbox": SBX})])
    for ports in ([80], [3000, 3000], [8443], [3000, 3001, 3002, 3003, 3004, 3005]):
        with pytest.raises(SandboxError):
            await Sandbox.create(ingress_ports=ports)
    assert not clients or not clients[0].sandboxes.calls


async def test_expose_waits_until_ready(install):
    clients = install(
        create=[(201, {"sandbox": SBX})],
        get_ingress=[(200, ingress("INGRESS_URL_STATE_PENDING")), (200, ingress())],
    )
    sandbox = await Sandbox.create()
    site = await sandbox.expose(3000, poll_interval=0.001)
    assert site.ready and site.url == "https://iu-1.ric1.sandbox.example.com"
    calls = [c for c in clients[0].sandboxes.calls if c[0] == "get_ingress"]
    assert calls[0][1] == ("sb-1",) and calls[0][2]["port"] == 3000


async def test_expose_without_wait_then_wait_until_ready(install):
    install(
        create=[(201, {"sandbox": SBX})],
        get_ingress=[
            (200, ingress("INGRESS_URL_STATE_PENDING", 8080)),
            (200, ingress("INGRESS_URL_STATE_READY", 8080)),
        ],
    )
    sandbox = await Sandbox.create()
    site = await sandbox.expose(8080, wait=False)
    assert not site.ready
    await site.wait_until_ready(poll_interval=0.001)
    assert site.ready


async def test_expose_times_out_and_refuses_bad_ports(install):
    install(
        create=[(201, {"sandbox": SBX})],
        get_ingress=[(200, ingress("INGRESS_URL_STATE_PENDING"))],
    )
    sandbox = await Sandbox.create()
    with pytest.raises(SandboxError):
        await sandbox.expose(80)
    with pytest.raises(SandboxTimeoutError):
        await sandbox.expose(3000, timeout=0.05, poll_interval=0.01)
