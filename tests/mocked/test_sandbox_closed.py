# pylint: disable=missing-function-docstring
"""A call on a closed client raises a typed SandboxError, not a bare AttributeError."""

import pytest

from pydo.aio.sandbox._transport import call as acall
from pydo.sandbox import SandboxError
from pydo.sandbox._transport import call


def test_closed_client_is_a_sandbox_error():
    def op(*_a, **_k):
        raise AttributeError("'NoneType' object has no attribute 'request'")

    with pytest.raises(SandboxError, match="connection is closed"):
        call(op)


def test_other_attribute_errors_pass_through():
    def op(*_a, **_k):
        raise AttributeError("'Foo' object has no attribute 'bar'")

    with pytest.raises(AttributeError):
        call(op)


@pytest.mark.asyncio
async def test_closed_async_client_is_a_sandbox_error():
    async def op(*_a, **_k):
        raise AttributeError("'NoneType' object has no attribute '__aenter__'")

    with pytest.raises(SandboxError, match="connection is closed"):
        await acall(op)


def test_exec_open_is_never_retried():
    """A retry would run the command twice."""
    from types import SimpleNamespace

    from pydo.sandbox._transport import open_exec

    seen = {}

    def run(request, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(http_response="resp")

    pipeline = SimpleNamespace(run=run)
    client = SimpleNamespace(
        _client=SimpleNamespace(format_url=lambda url: url, _pipeline=pipeline)
    )
    assert open_exec(client, "sb-1", {"argv": ["true"]}) == "resp"
    assert seen == {"stream": True, "retry_total": 0}


def test_closed_client_through_the_harness_is_a_sandbox_error():
    from pydo.sandbox.errors import via_harness

    def op():
        raise AttributeError("'NoneType' object has no attribute 'request'")

    with pytest.raises(SandboxError, match="connection is closed"):
        via_harness(op)
