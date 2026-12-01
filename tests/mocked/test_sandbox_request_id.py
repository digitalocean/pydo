# pylint: disable=missing-function-docstring
"""The request ID on a sandbox error: body first, else the ``x-request-id`` header."""

import pytest
import responses

from pydo.sandbox import NotFoundError, Sandbox, ServiceError
from pydo.sandbox.errors import build_error

API = "https://sandbox.test"
CONN = {"token": "test-token", "api_url": API}
MISSING = "00000000-0000-0000-0000-000000000000"


def test_header_supplies_the_id_when_the_body_has_none():
    err = build_error(
        404, {"id": "not_found", "message": "gone"}, None, {"x-request-id": "req-1"}
    )
    assert isinstance(err, NotFoundError)
    assert err.request_id == "req-1"


def test_header_lookup_ignores_case():
    err = build_error(500, {}, None, {"X-Request-Id": "req-2"})
    assert err.request_id == "req-2"


def test_the_body_wins_over_the_header():
    err = build_error(
        404, {"request_id": "from-body"}, None, {"x-request-id": "from-header"}
    )
    assert err.request_id == "from-body"


def test_no_id_anywhere_is_none():
    assert build_error(404, {"message": "x"}, None, {}).request_id is None
    assert build_error(404, {"message": "x"}).request_id is None


@responses.activate
def test_a_real_404_carries_the_header_id():
    responses.add(
        responses.GET,
        f"{API}/v2/sandboxes/{MISSING}",
        json={"id": "not_found", "message": "sandbox not found"},
        status=404,
        headers={"x-request-id": "7aabeca3-808e-497f-8d59-d4a896712e1d"},
    )
    with pytest.raises(NotFoundError) as info:
        Sandbox.get(MISSING, **CONN)
    assert info.value.request_id == "7aabeca3-808e-497f-8d59-d4a896712e1d"


@responses.activate
def test_a_non_json_gateway_error_carries_the_header_id():
    responses.add(
        responses.GET,
        f"{API}/v2/sandboxes/{MISSING}",
        body="<html>Bad Gateway</html>",
        status=502,
        content_type="text/html",
        headers={"x-request-id": "req-gw"},
    )
    with pytest.raises(ServiceError) as info:
        Sandbox.get(MISSING, **CONN)
    assert info.value.request_id == "req-gw"


@responses.activate
def test_sandbox_not_found_points_agent_sandboxes_to_box_agent():
    responses.add(
        responses.GET,
        f"{API}/v2/sandboxes/{MISSING}",
        json={"id": "not_found", "message": "sandbox not found"},
        status=404,
    )
    with pytest.raises(NotFoundError) as info:
        Sandbox.get(MISSING, **CONN)
    assert "box.agent.exec" in str(info.value)
    assert str(build_error(404, {"message": "template not found"})) == "template not found"
