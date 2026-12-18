# pylint: disable=missing-function-docstring,redefined-outer-name,invalid-name
"""Mocked tests for sandbox names, labels, lookup and ``get_or_create``."""

import json
from urllib.parse import parse_qs, urlparse

import pytest
import responses

from pydo.sandbox import (
    AlreadyExistsError,
    ConflictError,
    NotFoundError,
    Sandbox,
    SandboxClient,
    SandboxError,
    SandboxTimeoutError,
)
from pydo.sandbox import types as sandbox_types

API = "https://sandbox.test"
CONN = {"token": "test-token", "api_url": API}
SB = "00000000-0000-4000-8000-000000000001"
HOLDER = "00000000-0000-4000-8000-000000000002"
NAME = "launch-7f3a"
LABELS = {"launch": "launch-7f3a", "rollout": "r-2026-12-17"}
CONFLICT = {
    "id": "name_conflict",
    "message": "A sandbox with this name already exists.",
    "sandbox_id": HOLDER,
    "request_id": "req-1",
}


def raw(sandbox_id, state="SANDBOX_STATE_RUNNING", **extra):
    return {
        "sandbox_id": sandbox_id,
        "template": "coding-base",
        "state": state,
        "size_slug": "mars-2vcpu-4gb",
        "created_at": "2026-11-20T12:00:00Z",
        **extra,
    }


def query(call):
    return parse_qs(urlparse(call.request.url).query)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DIGITALOCEAN_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)
    monkeypatch.setattr(sandbox_types, "HOLDER_POLL_INTERVAL", 0)


@responses.activate
def test_create_sends_name_and_labels_and_reads_them_back():
    responses.add(
        responses.POST,
        API + "/v2/sandboxes",
        json={"sandbox": raw(SB, name=NAME, labels=LABELS)},
        status=201,
    )
    sb = Sandbox.create(name=NAME, labels=LABELS, **CONN)
    assert json.loads(responses.calls[0].request.body) == {
        "template": "coding-base",
        "size_slug": "mars-2vcpu-4gb",
        "name": NAME,
        "labels": LABELS,
    }
    assert sb.name == NAME
    assert sb.labels == LABELS
    assert sb.created is True


@responses.activate
def test_a_sandbox_without_a_name_has_no_name_and_no_labels():
    responses.add(responses.GET, API + "/v2/sandboxes/" + SB, json={"sandbox": raw(SB)})
    sb = Sandbox.get(SB, **CONN)
    assert sb.name is None
    assert sb.labels == {}
    assert sb.created is False


def test_create_rejects_a_bad_name_or_labels_before_sending():
    for kwargs in [
        {"name": ""},
        {"name": "-starts-with-a-dash"},
        {"name": "has space"},
        {"name": "trailing-newline\n"},
        {"name": "a" * 65},
        {"name": HOLDER},
        {"labels": {"": "v"}},
        {"labels": {"a:b": "v"}},
        {"labels": {"k": "x" * 256}},
        {"labels": {"k": "line\nbreak"}},
        {"labels": {"k": 1}},
        {"labels": {f"k{i}": "v" for i in range(51)}},
    ]:
        with pytest.raises(SandboxError):
            Sandbox.create(**kwargs, **CONN)


@responses.activate
def test_get_with_an_id_reads_the_sandbox():
    responses.add(responses.GET, API + "/v2/sandboxes/" + SB, json={"sandbox": raw(SB)})
    assert Sandbox.get(SB, **CONN).sandbox_id == SB
    assert urlparse(responses.calls[0].request.url).path == "/v2/sandboxes/" + SB


@responses.activate
def test_get_with_a_name_lists_by_name():
    responses.add(
        responses.GET,
        API + "/v2/sandboxes",
        json={"sandboxes": [raw(SB, name=NAME, labels=LABELS)]},
    )
    sb = Sandbox.get(NAME, **CONN)
    assert sb.sandbox_id == SB
    assert sb.name == NAME
    assert query(responses.calls[0]) == {"name": [NAME], "page_size": ["2"]}


@responses.activate
def test_get_with_an_unknown_name_is_not_found():
    responses.add(responses.GET, API + "/v2/sandboxes", json={"sandboxes": []})
    with pytest.raises(NotFoundError) as missing:
        Sandbox.get(NAME, **CONN)
    assert missing.value.code == "not_found"


@responses.activate
def test_list_sends_every_filter_on_every_page():
    responses.add(
        responses.GET,
        API + "/v2/sandboxes",
        json={"sandboxes": [raw("a")], "next_page_token": "t2"},
    )
    responses.add(responses.GET, API + "/v2/sandboxes", json={"sandboxes": [raw("b")]})
    pages = Sandbox.list(
        labels=LABELS,
        name=NAME,
        state="running",
        template="coding-base",
        limit=1,
        **CONN,
    )
    assert [s.sandbox_id for s in pages] == ["a", "b"]
    first, second = (query(c) for c in responses.calls)
    filters = {
        "label": ["launch:launch-7f3a", "rollout:r-2026-12-17"],
        "name": [NAME],
        "state": ["SANDBOX_STATE_RUNNING"],
        "template": ["coding-base"],
        "page_size": ["1"],
    }
    assert first == filters
    assert second == {**filters, "page_token": ["t2"]}
    assert "label=launch%3Alaunch-7f3a" in responses.calls[0].request.url


@responses.activate
def test_list_quotes_label_values_and_keeps_api_state_values():
    responses.add(responses.GET, API + "/v2/sandboxes", json={"sandboxes": []})
    list(Sandbox.list(labels={"k": "a&b=c d"}, state="SANDBOX_STATE_PAUSED", **CONN))
    assert query(responses.calls[0]) == {
        "label": ["k:a&b=c d"],
        "state": ["SANDBOX_STATE_PAUSED"],
    }


def test_list_rejects_a_bad_label_key_before_sending():
    with pytest.raises(SandboxError, match="label key"):
        Sandbox.list(labels={"a:b": "c"}, **CONN)


@responses.activate
def test_a_name_conflict_raises_already_exists_with_the_holder():
    responses.add(responses.POST, API + "/v2/sandboxes", json=CONFLICT, status=409)
    with pytest.raises(AlreadyExistsError) as taken:
        Sandbox.create(name=NAME, **CONN)
    assert taken.value.sandbox_id == HOLDER
    assert taken.value.code == "name_conflict"
    assert taken.value.status == 409
    assert taken.value.request_id == "req-1"
    assert isinstance(taken.value, ConflictError)


@responses.activate
def test_another_conflict_is_a_plain_conflict_error():
    responses.add(
        responses.POST,
        API + "/v2/sandboxes",
        json={"id": "conflict", "message": "busy"},
        status=409,
    )
    with pytest.raises(ConflictError) as failed:
        Sandbox.create(name=NAME, **CONN)
    assert not isinstance(failed.value, AlreadyExistsError)


@responses.activate
def test_get_or_create_creates_when_the_name_is_free():
    responses.add(
        responses.POST,
        API + "/v2/sandboxes",
        json={"sandbox": raw(SB, name=NAME, labels=LABELS)},
        status=201,
    )
    sb = Sandbox.get_or_create(name=NAME, template="coding-base", labels=LABELS, **CONN)
    assert sb.created is True
    assert sb.sandbox_id == SB
    assert json.loads(responses.calls[0].request.body)["name"] == NAME
    assert len(responses.calls) == 1


@responses.activate
def test_get_or_create_waits_for_the_holder_and_returns_it():
    responses.add(responses.POST, API + "/v2/sandboxes", json=CONFLICT, status=409)
    responses.add(
        responses.GET,
        API + "/v2/sandboxes/" + HOLDER,
        json={"sandbox": raw(HOLDER, "SANDBOX_STATE_CREATING", name=NAME)},
    )
    responses.add(
        responses.GET,
        API + "/v2/sandboxes/" + HOLDER,
        json={"sandbox": raw(HOLDER, name=NAME, template="other")},
    )
    sb = Sandbox.get_or_create(name=NAME, **CONN)
    assert sb.created is False
    assert sb.sandbox_id == HOLDER
    assert sb.state == "SANDBOX_STATE_RUNNING"
    assert [c.request.method for c in responses.calls] == ["POST", "GET", "GET"]


@responses.activate
def test_get_or_create_returns_a_paused_holder():
    responses.add(responses.POST, API + "/v2/sandboxes", json=CONFLICT, status=409)
    responses.add(
        responses.GET,
        API + "/v2/sandboxes/" + HOLDER,
        json={"sandbox": raw(HOLDER, "SANDBOX_STATE_PAUSED")},
    )
    sb = Sandbox.get_or_create(name=NAME, **CONN)
    assert sb.created is False
    assert sb.state == "SANDBOX_STATE_PAUSED"


@responses.activate
def test_get_or_create_retries_when_the_holder_vanishes():
    responses.add(responses.POST, API + "/v2/sandboxes", json=CONFLICT, status=409)
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw(SB)}, status=201
    )
    responses.add(
        responses.GET,
        API + "/v2/sandboxes/" + HOLDER,
        json={"id": "not_found", "message": "gone"},
        status=404,
    )
    sb = Sandbox.get_or_create(name=NAME, **CONN)
    assert sb.created is True
    assert sb.sandbox_id == SB
    assert [c.request.method for c in responses.calls] == ["POST", "GET", "POST"]


@responses.activate
def test_get_or_create_retries_when_the_holder_will_not_start():
    responses.add(responses.POST, API + "/v2/sandboxes", json=CONFLICT, status=409)
    responses.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": raw(SB)}, status=201
    )
    responses.add(
        responses.GET,
        API + "/v2/sandboxes/" + HOLDER,
        json={"sandbox": raw(HOLDER, "SANDBOX_STATE_UNSPECIFIED")},
    )
    assert Sandbox.get_or_create(name=NAME, **CONN).created is True


@responses.activate
def test_get_or_create_gives_up_after_three_creates():
    responses.add(responses.POST, API + "/v2/sandboxes", json=CONFLICT, status=409)
    responses.add(
        responses.GET,
        API + "/v2/sandboxes/" + HOLDER,
        json={"id": "not_found", "message": "gone"},
        status=404,
    )
    with pytest.raises(ConflictError) as failed:
        Sandbox.get_or_create(name=NAME, **CONN)
    assert failed.value.code == "name_conflict"
    assert isinstance(failed.value.__cause__, AlreadyExistsError)
    posts = [c for c in responses.calls if c.request.method == "POST"]
    assert len(posts) == 3


@responses.activate
def test_get_or_create_times_out_on_a_holder_that_stays_creating(monkeypatch):
    monkeypatch.setattr(sandbox_types, "HOLDER_WAIT_TIMEOUT", 0)
    responses.add(responses.POST, API + "/v2/sandboxes", json=CONFLICT, status=409)
    responses.add(
        responses.GET,
        API + "/v2/sandboxes/" + HOLDER,
        json={"sandbox": raw(HOLDER, "SANDBOX_STATE_CREATING")},
    )
    with pytest.raises(SandboxTimeoutError, match=HOLDER):
        Sandbox.get_or_create(name=NAME, **CONN)


@responses.activate
def test_get_or_create_does_not_retry_other_errors():
    responses.add(
        responses.POST,
        API + "/v2/sandboxes",
        json={"id": "conflict", "message": "busy"},
        status=409,
    )
    with pytest.raises(ConflictError):
        Sandbox.get_or_create(name=NAME, **CONN)
    assert len(responses.calls) == 1


def test_get_or_create_needs_a_valid_name():
    for name in ("", HOLDER, "bad name"):
        with pytest.raises(SandboxError, match="name"):
            Sandbox.get_or_create(name=name, **CONN)


@responses.activate
def test_sandbox_client_binds_the_new_calls():
    responses.add(responses.POST, API + "/v2/sandboxes", json=CONFLICT, status=409)
    responses.add(
        responses.GET, API + "/v2/sandboxes/" + HOLDER, json={"sandbox": raw(HOLDER)}
    )
    responses.add(
        responses.GET, API + "/v2/sandboxes", json={"sandboxes": [raw(HOLDER)]}
    )
    client = SandboxClient(**CONN)
    assert client.Sandbox.get_or_create(name=NAME).sandbox_id == HOLDER
    assert client.Sandbox.get(NAME).sandbox_id == HOLDER
    assert [s.sandbox_id for s in client.Sandbox.list(labels=LABELS)] == [HOLDER]
