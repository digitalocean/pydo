# pylint: disable=missing-function-docstring,protected-access,missing-class-docstring,too-few-public-methods
# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Shared fakes for gateway tests — no network, fake pipeline plumbing."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, List, Optional
from unittest.mock import MagicMock

from pydo.aio.gateway import AsyncGatewayResources
from pydo.aio.gateway.custom_operations import AsyncRESTTransport
from pydo.aio.operations import SessionsOperations as AsyncSessionsOperations
from pydo.custom_extensions import _BaseURLProxy
from pydo.gateway import GatewayResources, RESTTransport
from pydo.operations import SessionsOperations

TEST_SESSION_URN = "do:managed_agents_session:test-session"
TEST_GATEWAY_URL = "https://actions.do-ai-test.run"


class FakeResponse:
    def __init__(self, status_code: int, body: Any = None):
        self.status_code = status_code
        self.reason = ""
        self.headers: dict = {}
        if isinstance(body, (dict, list)):
            self._body_bytes = json.dumps(body).encode("utf-8")
        elif isinstance(body, str):
            self._body_bytes = body.encode("utf-8")
        elif isinstance(body, bytes):
            self._body_bytes = body
        else:
            self._body_bytes = b""

    def text(self) -> str:
        return self._body_bytes.decode("utf-8")

    @property
    def content(self) -> bytes:
        return self._body_bytes

    def json(self) -> Any:
        return json.loads(self._body_bytes)

    def body(self) -> bytes:
        return self._body_bytes

    def read(self) -> bytes:
        return self._body_bytes

    def close(self) -> None:
        pass


class AsyncFakeResponse(FakeResponse):
    def __init__(self, status_code: int, body: Any = None):
        super().__init__(status_code, body)
        self.read_calls = 0

    async def read(self) -> bytes:  # pylint: disable=invalid-overridden-method
        self.read_calls += 1
        return self._body_bytes


class FakePipeline:
    def __init__(self, responses: List[FakeResponse]):
        self._responses = list(responses)
        self.calls: List[Any] = []

    def run(self, request, *, stream=False):
        self.calls.append(SimpleNamespace(request=request, stream=stream))
        return SimpleNamespace(http_response=self._responses.pop(0))


class AsyncFakePipeline:
    def __init__(self, responses: List[AsyncFakeResponse]):
        self._responses = list(responses)
        self.calls: List[Any] = []

    async def run(self, request, *, stream=False):
        self.calls.append(SimpleNamespace(request=request, stream=stream))
        return SimpleNamespace(http_response=self._responses.pop(0))


def jsonrpc_result(result: Any, *, rpc_id: int = 1) -> dict:
    return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


def jsonrpc_error(code: int, message: str, *, rpc_id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": code, "message": message},
    }


def call_result(
    structured: Any = None,
    *,
    is_error: bool = False,
    text: str = "",
    meta: Any = None,
) -> dict:
    """MCP tools/call result shape (legacy helper for MCP-specific tests)."""
    result: dict = {"isError": is_error}
    if structured is not None:
        result["structuredContent"] = structured
    if text:
        result["content"] = [{"type": "text", "text": text}]
    if meta is not None:
        result["_meta"] = meta
    return result


def tool_result(
    output: Any = None, *, error: Any = None, call_id: str = "call_1"
) -> dict:
    """REST ToolResult envelope (search / code)."""
    if error is not None:
        return {"status": "failed", "error": error, "call_id": call_id}
    return {"status": "succeeded", "output": output, "call_id": call_id}


def invoke_envelope(
    results: List[dict] | None = None,
    *,
    tool: str = "web_search",
    output: Any = None,
    error: Any = None,
    invocation_id: str | None = None,
) -> dict:
    """Build a gateway ``action_invoke`` result envelope for tests."""
    if results is None:
        if error is not None:
            result_body: dict = {"status": "failed", "error": error}
        else:
            if output is None:
                output = {"answer": 1}
            result_body = {"status": "succeeded", "output": output}
        entry: dict = {"index": 0, "tool": tool, "result": result_body}
        if invocation_id is not None:
            entry["invocation_id"] = invocation_id
        results = [entry]
    return {
        "total_count": len(results),
        "success_count": sum(
            1 for item in results if item["result"].get("status") == "succeeded"
        ),
        "error_count": sum(
            1 for item in results if item["result"].get("status") != "succeeded"
        ),
        "results": results,
    }


def chat_tool_response(
    *,
    name: str = "web_search",
    arguments: str = '{"query": "do"}',
    call_id: str = "call_1",
) -> dict:
    """Build a chat-completions response containing one tool call."""
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": arguments,
                            },
                        }
                    ],
                }
            }
        ]
    }


def session_create_response(
    *,
    session_urn: str = TEST_SESSION_URN,
    name: str = "test-session",
) -> dict:
    return {
        "session": {
            "sessionUrn": session_urn,
            "name": name,
            "actorId": "actor-123",
            "policy": {"defaultAction": "ask", "rules": []},
        },
        "mcpUrl": f"{TEST_GATEWAY_URL}/mcp/session/test-session",
        "tools": [],
    }


TEST_ENDPOINT_ID = "1b4d4e0f-9a7c-4d5b-8f3c-2a6e6e8f0a13"
TEST_BACKING_SESSION_ID = "9a7c2d5b-6e8f-4a13-8f3c-2a6e1b4d4e0f"
TEST_ENDPOINT_MCP_URL = f"{TEST_GATEWAY_URL}/mcp/endpoint/{TEST_ENDPOINT_ID}"
TEST_VERSION_MCP_URL = f"{TEST_ENDPOINT_MCP_URL}/version/{TEST_BACKING_SESSION_ID}"


def endpoint_version_payload(
    *,
    number: int = 1,
    actor_id: str = "actor-123",
    promoted_from: Optional[int] = None,
) -> dict:
    version: dict = {
        "id": f"{TEST_ENDPOINT_ID}.v{number}",
        "endpoint_id": TEST_ENDPOINT_ID,
        "version_number": number,
        "actor_id": actor_id,
        "policy": {"defaultAction": "ask", "rules": []},
        "tools": {"references": []},
        "mcp_url": TEST_VERSION_MCP_URL,
        "created_at": "2026-10-15T14:00:00Z",
    }
    if promoted_from is not None:
        version["promoted_from_version_number"] = promoted_from
    return version


def endpoint_payload(
    *,
    name: str = "support-agent",
    actor_id: str = "actor-123",
    head_version: Optional[dict] = None,
    is_default: Optional[bool] = None,
    is_user_default: Optional[bool] = None,
    owning_user_id: Optional[str] = None,
) -> dict:
    endpoint: dict = {
        "id": TEST_ENDPOINT_ID,
        "name": name,
        "actor_id": actor_id,
        "insights": {"logs": True},
        "mcp_url": TEST_ENDPOINT_MCP_URL,
        "created_at": "2026-10-15T14:00:00Z",
        "updated_at": "2026-10-15T14:00:00Z",
    }
    if head_version is not None:
        endpoint["head_version"] = head_version
    if is_default is not None:
        endpoint["is_default"] = is_default
    if is_user_default is not None:
        endpoint["is_user_default"] = is_user_default
    if owning_user_id is not None:
        endpoint["owning_user_id"] = owning_user_id
    return endpoint


def endpoint_publish_response(
    *,
    number: int = 1,
    actor_id: str = "actor-123",
    promoted_from: Optional[int] = None,
) -> dict:
    version = endpoint_version_payload(
        number=number, actor_id=actor_id, promoted_from=promoted_from
    )
    return {
        "endpoint": endpoint_payload(actor_id=actor_id, head_version=version),
        "version": version,
        "mcp_url": TEST_ENDPOINT_MCP_URL,
        "version_mcp_url": TEST_VERSION_MCP_URL,
    }


def make_parent(responses: List[FakeResponse]) -> MagicMock:
    parent = MagicMock()
    parent._client = MagicMock()
    parent._client._pipeline = FakePipeline(responses)
    parent._client.format_url = lambda url, **_kwargs: (
        url if str(url).startswith("http") else f"https://api.digitalocean.com{url}"
    )
    parent.sessions = SessionsOperations(
        parent._client,
        MagicMock(),
        MagicMock(),
        MagicMock(),
    )
    return parent


def make_async_parent(responses: List[AsyncFakeResponse]) -> MagicMock:
    parent = MagicMock()
    parent._client = MagicMock()
    parent._client._pipeline = AsyncFakePipeline(responses)
    parent._client.format_url = lambda url, **_kwargs: (
        url if str(url).startswith("http") else f"https://api.digitalocean.com{url}"
    )
    parent.sessions = AsyncSessionsOperations(
        parent._client,
        MagicMock(),
        MagicMock(),
        MagicMock(),
    )
    return parent


def make_gateway(
    responses: List[FakeResponse],
    provider=None,
    *,
    session_id: str = TEST_SESSION_URN,
    actor_id: str = "actor-123",
) -> GatewayResources:
    parent = make_parent(responses)
    proxy = _BaseURLProxy(parent._client, TEST_GATEWAY_URL)
    transport = RESTTransport(proxy, session_id=session_id, actor_id=actor_id)
    return GatewayResources(
        parent,
        gateway_endpoint=TEST_GATEWAY_URL,
        provider=provider,
        transport=transport,
    )


def make_async_gateway(
    responses: List[AsyncFakeResponse],
    provider=None,
    *,
    session_id: str = TEST_SESSION_URN,
    actor_id: str = "actor-123",
) -> AsyncGatewayResources:
    parent = make_async_parent(responses)
    proxy = _BaseURLProxy(parent._client, TEST_GATEWAY_URL)
    transport = AsyncRESTTransport(proxy, session_id=session_id, actor_id=actor_id)
    return AsyncGatewayResources(
        parent,
        gateway_endpoint=TEST_GATEWAY_URL,
        provider=provider,
        transport=transport,
    )


def pipeline_of(gateway) -> Any:
    return gateway._transport._client._original._pipeline


def sent_request(gateway, index: int = 0) -> Any:
    return pipeline_of(gateway).calls[index].request


def sent_payload(gateway, index: int = 0) -> Optional[dict]:
    request = sent_request(gateway, index)
    content = request.content
    if content is None:
        return None
    if isinstance(content, bytes):
        content = content.decode("utf-8")
    if not content:
        return None
    return json.loads(content)
