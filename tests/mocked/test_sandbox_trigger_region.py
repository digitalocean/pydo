# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Sandbox triggers use the mem1 Harness host by default; sandbox calls keep the API host."""
import inspect

import pytest
import responses

from pydo.aio.sandbox import sandbox as aio_sandbox_module
from pydo.aio.sandbox.trigger import Trigger as AioTrigger
from pydo.sandbox import Agent, Sandbox, Trigger
from pydo.sandbox import sandbox as sandbox_module

DEFAULT = "https://api.digitalocean.com"
MEM1 = "https://api-mem1.digitalocean.com"
SANDBOX = {
    "sandbox_id": "sb-1",
    "template": "coding-opencode",
    "state": "SANDBOX_STATE_RUNNING",
    "size_slug": "mars-2vcpu-4gb",
}
TRIGGER = {"trigger": {"trigger_id": "t-1", "name": "a", "status": "active"}}
AGENT = Agent("opencode", model="anthropic-claude-sonnet-5.5")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.setenv("DIGITALOCEAN_ACCESS_TOKEN", "tok")
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)


@pytest.fixture
def rsps():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


def test_default_url_sends_triggers_to_mem1_and_sandboxes_to_the_api_host(rsps):
    rsps.add(
        responses.POST, DEFAULT + "/v2/sandboxes", json={"sandbox": SANDBOX}, status=201
    )
    rsps.add(responses.POST, MEM1 + "/v2/agents/triggers", json=TRIGGER, status=201)
    rsps.add(responses.GET, MEM1 + "/v2/agents/triggers/t-1", json=TRIGGER)
    Sandbox.create()
    Trigger.create(name="a", prompt="p", cron="* * * * *", agent=AGENT)
    Trigger.get_by_id("t-1")
    urls = [c.request.url for c in rsps.calls]
    assert urls == [
        DEFAULT + "/v2/sandboxes",
        MEM1 + "/v2/agents/triggers",
        MEM1 + "/v2/agents/triggers/t-1",
    ]


def test_a_custom_url_from_the_argument_or_the_environment_is_kept(rsps, monkeypatch):
    host = "https://sandbox.test"
    rsps.add(responses.POST, host + "/v2/agents/triggers", json=TRIGGER, status=201)
    Trigger.create(name="a", prompt="p", cron="* * * * *", agent=AGENT, api_url=host)
    monkeypatch.setenv("DIGITALOCEAN_API_URL", host + "/")
    Trigger.create(name="a", prompt="p", cron="* * * * *", agent=AGENT)
    assert [c.request.url for c in rsps.calls] == [host + "/v2/agents/triggers"] * 2


@pytest.mark.parametrize("module", [sandbox_module, aio_sandbox_module])
def test_make_client_splits_the_hosts(module):
    client = module._make_client("tok", None)
    assert client.agents.base_url == MEM1
    assert client._sandbox_conn == ("tok", DEFAULT)
    custom = module._make_client("tok", "https://x.test/")
    assert custom.agents.base_url == "https://x.test"


@pytest.mark.parametrize("cls", [Trigger, AioTrigger])
def test_no_region_option_on_the_trigger_surface(cls):
    for name in ("create", "cron", "for_sandbox", "get_by_id"):
        assert "region" not in inspect.signature(getattr(cls, name)).parameters
    with pytest.raises(TypeError):
        Trigger.create(name="a", prompt="p", cron="* * * * *", region="nyc3")
    for module in (sandbox_module, aio_sandbox_module):
        assert "region" not in inspect.signature(module._make_client).parameters
