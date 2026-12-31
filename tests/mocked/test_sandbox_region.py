# pylint: disable=missing-function-docstring,protected-access
"""Region and API origin resolution for the Sandbox SDK."""

import pytest

from pydo.sandbox import SandboxClient, SandboxError
from pydo.sandbox._connection import resolve, triggers_url


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_REGION", raising=False)


def test_client_binds_the_regional_host():
    client = SandboxClient(token="t", region="ric1")
    assert client.region == "ric1"
    for bound in (client.Sandbox, client.Template, client.Snapshot, client.Workspace):
        assert bound._conn["api_url"] == "https://api-ric1.digitalocean.com"


def test_region_and_api_url_conflict():
    with pytest.raises(SandboxError):
        SandboxClient(token="t", region="ric1", api_url="https://example.test")


@pytest.mark.parametrize("slug", ["", "RIC1", "ric1.evil.test/", "ric1\n"])
def test_bad_slug_is_refused(slug):
    with pytest.raises(SandboxError):
        SandboxClient(token="t", region=slug)


def test_env_region_and_its_precedence(monkeypatch):
    monkeypatch.setenv("DIGITALOCEAN_REGION", "ric1")
    assert resolve("t", None)[1] == "https://api-ric1.digitalocean.com"
    assert triggers_url(resolve("t", None)[1]) == "https://api-ric1.digitalocean.com"
    assert resolve("t", "https://a.test")[1] == "https://a.test"


def test_env_variables_that_disagree_are_refused(monkeypatch):
    monkeypatch.setenv("DIGITALOCEAN_REGION", "ric1")
    monkeypatch.setenv("DIGITALOCEAN_API_URL", "https://b.test")
    with pytest.raises(SandboxError, match="disagree"):
        resolve("t", None)
    assert resolve("t", "https://a.test")[1] == "https://a.test"
    assert SandboxClient(token="t", region="mem1").region == "mem1"
    monkeypatch.setenv("DIGITALOCEAN_API_URL", "https://api-ric1.digitalocean.com/")
    assert resolve("t", None)[1] == "https://api-ric1.digitalocean.com"


def test_no_region_is_unchanged():
    assert resolve("t", None)[1] == "https://api.digitalocean.com"
