# ------------------------------------
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
# ------------------------------------
"""Customize generated code here.

Follow our quickstart for examples: https://aka.ms/azsdk/python/dpcodegen/python/customize

Streaming for inference / agent-inference operations
-----------------------------------------------------
All generated methods on ``InferenceOperations`` and
``AgentInferenceOperations`` that accept a ``body`` parameter are
**automatically** wrapped at init time.  When the caller passes
``"stream": True`` in the request body, the wrapper bypasses the
generated (non-streaming) code, runs the HTTP pipeline with
``stream=True``, and returns an :class:`~pydo.custom_extensions.SSEStream`.

This means new endpoints added to the OpenAPI spec and regenerated via
``make generate`` get streaming support with **zero manual changes** to
this file.
"""
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # pylint: disable=unused-import,ungrouped-imports
    pass

# ---------------------------------------------------------------------------
# Serverless Inference operations
# ---------------------------------------------------------------------------

try:
    from ._operations import InferenceOperations as _GeneratedInferenceOperations

    import pydo.operations._operations as _ops

    _HAS_INFERENCE = True
except ImportError:
    _HAS_INFERENCE = False

if _HAS_INFERENCE:
    from azure.core.exceptions import HttpResponseError

    from pydo.custom_extensions import (
        StreamingMixin,
        install_streaming_wrappers,
        recover_async_invoke_from_200_error,
    )

    class InferenceOperations(StreamingMixin, _GeneratedInferenceOperations):
        """InferenceOperations with fully automatic streaming support.

        Every generated method that takes a ``body`` parameter is wrapped
        so that ``body["stream"] == True`` triggers SSE streaming
        automatically.  No per-endpoint overrides are needed.
        """

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            install_streaming_wrappers(
                self, _GeneratedInferenceOperations, _ops, is_async=False
            )

        def create_async_invoke(self, body, **kwargs):
            try:
                return super().create_async_invoke(body, **kwargs)
            except HttpResponseError as exc:
                recovered = recover_async_invoke_from_200_error(exc)
                if recovered is not None:
                    return recovered
                raise


# ---------------------------------------------------------------------------
# Agent Inference operations
# ---------------------------------------------------------------------------

try:
    from ._operations import (
        AgentInferenceOperations as _GeneratedAgentInferenceOperations,
    )

    if not _HAS_INFERENCE:
        import pydo.operations._operations as _ops

    _HAS_AGENT_INFERENCE = True
except ImportError:
    _HAS_AGENT_INFERENCE = False

if _HAS_AGENT_INFERENCE:
    if not _HAS_INFERENCE:
        from pydo.custom_extensions import (
            StreamingMixin,
            install_streaming_wrappers,
        )

    class AgentInferenceOperations(StreamingMixin, _GeneratedAgentInferenceOperations):
        """AgentInferenceOperations with fully automatic streaming support.

        Same auto-wrapping strategy as ``InferenceOperations``.  The
        builder prefix is derived from the class name
        (``agent_inference``), so builders named
        ``build_agent_inference_<method>_request`` are discovered
        automatically.
        """

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            install_streaming_wrappers(
                self, _GeneratedAgentInferenceOperations, _ops, is_async=False
            )


# ---------------------------------------------------------------------------
# Insights PromQL form posts
# ---------------------------------------------------------------------------
# AutoRest marks application/x-www-form-urlencoded operations abstract.
# This subclass exists once `make generate` emits InsightsOperations.

try:
    from ._operations import InsightsOperations as _GeneratedInsightsOperations

    _HAS_INSIGHTS = True
except ImportError:
    _HAS_INSIGHTS = False

if _HAS_INSIGHTS:
    from pydo.custom_insights_prom import PromFormMixin

    class InsightsOperations(
        PromFormMixin, _GeneratedInsightsOperations
    ):  # pylint: disable=too-few-public-methods
        """Insights operations, including form-urlencoded PromQL posts."""


# ---------------------------------------------------------------------------
# Signals path id alias
# ---------------------------------------------------------------------------

try:
    from ._operations import SignalsOperations as _GeneratedSignalsOperations

    _HAS_SIGNALS = True
except ImportError:
    _HAS_SIGNALS = False

if _HAS_SIGNALS:
    from pydo.custom_signals import with_agent_id_alias

    class SignalsOperations(_GeneratedSignalsOperations):
        """Signals operations. ``agent_id`` aliases ``environment_id``."""

        get_consent = with_agent_id_alias(_GeneratedSignalsOperations.get_consent)
        update_consent = with_agent_id_alias(_GeneratedSignalsOperations.update_consent)
        list_agent_sessions = with_agent_id_alias(
            _GeneratedSignalsOperations.list_agent_sessions
        )


# ---------------------------------------------------------------------------
# Sandbox file transfers: upload_file / download_file
# ---------------------------------------------------------------------------

try:
    from ._operations import SandboxesOperations as _GeneratedSandboxesOperations

    _HAS_SANDBOXES = True
except ImportError:
    _HAS_SANDBOXES = False

if _HAS_SANDBOXES:
    from pydo.custom_sandbox_file_transfers import SandboxFileTransfersMixin

    class SandboxesOperations(
        SandboxFileTransfersMixin, _GeneratedSandboxesOperations
    ):  # pylint: disable=too-few-public-methods
        """Sandbox operations, plus ``upload_file`` and ``download_file``.

        The two methods select direct small-file routes or the eight staged
        file transfer routes. The staged routes stay available as the generated
        ``post_files_upload``, ``post_files_upload_commit`` and so on.
        """


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------

__all__ = []  # type: ignore[assignment]
if _HAS_INFERENCE:
    __all__.append("InferenceOperations")
if _HAS_AGENT_INFERENCE:
    __all__.append("AgentInferenceOperations")
if _HAS_INSIGHTS:
    __all__.append("InsightsOperations")
if _HAS_SIGNALS:
    __all__.append("SignalsOperations")
if _HAS_SANDBOXES:
    __all__.append("SandboxesOperations")


def patch_sdk():
    """Do not remove from this file.

    `patch_sdk` is a last resort escape hatch that allows you to do customizations
    you can't accomplish using the techniques described in
    https://aka.ms/azsdk/python/dpcodegen/python/customize
    """
