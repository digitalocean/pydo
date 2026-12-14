# pylint: disable=missing-function-docstring,redefined-outer-name,invalid-name
"""Mocked tests for sandbox ingress ports and preview URLs (``pydo.sandbox``).

Through the real pipeline.
"""

import json

import pytest
import responses
from responses import matchers

from pydo.sandbox import (
    DEFAULT_PREVIEW_PORTS,
    Sandbox,
    SandboxError,
    SandboxTimeoutError,
)

API = "https://sandbox.test"
CONN = {"token": "test-token", "api_url": API}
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


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DIGITALOCEAN_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)


@pytest.fixture
def rsps():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


def add_ingress(mock, port, body, status=200):
    mock.add(
        responses.GET,
        API + "/v2/sandboxes/sb-1/ingress",
        json=body,
        status=status,
        match=[matchers.query_param_matcher({"port": str(port)})],
    )


def test_create_sends_ingress_ports(rsps):
    rsps.add(responses.POST, API + "/v2/sandboxes", json={"sandbox": SBX}, status=201)
    Sandbox.create(ingress_ports=[3000, 5173], **CONN)
    assert json.loads(rsps.calls[0].request.body)["ingress_ports"] == [3000, 5173]


def test_create_leaves_ingress_ports_out_by_default(rsps):
    rsps.add(responses.POST, API + "/v2/sandboxes", json={"sandbox": SBX}, status=201)
    Sandbox.create(**CONN)
    assert "ingress_ports" not in json.loads(rsps.calls[0].request.body)
    assert DEFAULT_PREVIEW_PORTS == (8642, 8080, 9090, 8000, 9000)


@pytest.mark.parametrize(
    "ports",
    [
        [80],
        [1023],
        [65536],
        [3000.5],
        [True],
        [3000, 3000],
        [3000, 3001, 3002, 3003, 3004, 3005],
        [8443],
    ],
)
def test_create_refuses_bad_ports_before_any_request(rsps, ports):
    with pytest.raises(SandboxError):
        Sandbox.create(ingress_ports=ports, **CONN)
    assert len(rsps.calls) == 0


def make_sandbox(rsps):
    rsps.add(responses.POST, API + "/v2/sandboxes", json={"sandbox": SBX}, status=201)
    return Sandbox.create(**CONN)


def test_expose_returns_the_url_once_it_is_ready(rsps):
    sandbox = make_sandbox(rsps)
    add_ingress(rsps, 3000, ingress("INGRESS_URL_STATE_PENDING"))
    add_ingress(rsps, 3000, ingress())
    site = sandbox.expose(3000, poll_interval=0.001)
    assert site.url == "https://iu-1.ric1.sandbox.example.com"
    assert (site.port, site.sandbox_id, site.ready) == (3000, "sb-1", True)
    assert site.info.created_at is not None


def test_expose_without_wait_returns_a_pending_url(rsps):
    sandbox = make_sandbox(rsps)
    add_ingress(rsps, 8080, ingress("INGRESS_URL_STATE_PENDING", 8080))
    add_ingress(rsps, 8080, ingress("INGRESS_URL_STATE_READY", 8080))
    site = sandbox.expose(8080, wait=False)
    assert site.ready is False
    assert site.state == "INGRESS_URL_STATE_PENDING"
    site.wait_until_ready(poll_interval=0.001)
    assert site.ready is True


def test_expose_times_out_when_the_url_never_becomes_ready(rsps):
    sandbox = make_sandbox(rsps)
    add_ingress(rsps, 3000, ingress("INGRESS_URL_STATE_PENDING"))
    with pytest.raises(SandboxTimeoutError):
        sandbox.expose(3000, timeout=0.05, poll_interval=0.01)


def test_expose_refuses_a_bad_port_and_reports_api_errors(rsps):
    sandbox = make_sandbox(rsps)
    with pytest.raises(SandboxError):
        sandbox.expose(80)
    add_ingress(
        rsps,
        4000,
        {
            "id": "bad_request",
            "message": "port 4000 is not one of the sandbox's ingress_ports",
        },
        status=400,
    )
    with pytest.raises(SandboxError, match="ingress_ports"):
        sandbox.expose(4000)
