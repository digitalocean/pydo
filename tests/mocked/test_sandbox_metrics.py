# pylint: disable=missing-function-docstring,redefined-outer-name
"""Mocked tests for Sandbox.get_metrics Insights handling."""

import re
from datetime import datetime, timezone

import pytest
import responses

from pydo.sandbox import Sandbox, SandboxError
from pydo.sandbox._metrics import INSIGHTS_UNAVAILABLE

API = "https://sandbox.test"
CONN = {"token": "test-token", "api_url": API}
START = datetime.fromtimestamp(1700000000, tz=timezone.utc)
END = datetime.fromtimestamp(1700000030, tz=timezone.utc)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DIGITALOCEAN_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)


@responses.activate
def test_get_metrics_empty_window():
    responses.add(
        responses.GET,
        API + "/v2/insights/query/mem1/prom/api/v1/query_range",
        json={"status": "success", "data": {"resultType": "matrix", "result": []}},
        status=200,
    )
    assert Sandbox.get_metrics("sb-1", START, END, **CONN) == []
    assert len(responses.calls) == 5


@responses.activate
def test_get_metrics_html_insights_404():
    responses.add(
        responses.GET,
        API + "/v2/insights/query/mem1/prom/api/v1/query_range",
        body="<!DOCTYPE html><html><title>DigitalOcean - Maintenance</title></html>",
        status=404,
        content_type="text/html",
    )
    with pytest.raises(SandboxError, match=re.escape(INSIGHTS_UNAVAILABLE)) as failed:
        Sandbox.get_metrics("sb-1", START, END, **CONN)
    assert failed.value.status == 404
