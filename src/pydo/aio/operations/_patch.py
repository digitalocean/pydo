# ------------------------------------
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
# ------------------------------------
"""Customize generated code here.

Follow our quickstart for examples: https://aka.ms/azsdk/python/dpcodegen/python/customize

Async mirror of ``pydo/operations/_patch.py``.  See that module for the
full design rationale.  If no inference / agent-inference operations have
been generated, this module exports nothing.
"""
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # pylint: disable=unused-import,ungrouped-imports
    from typing import List

# ---------------------------------------------------------------------------
# Serverless Inference operations (async)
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
        AsyncStreamingMixin,
        install_streaming_wrappers,
        recover_async_invoke_from_200_error,
    )

    class InferenceOperations(AsyncStreamingMixin, _GeneratedInferenceOperations):
        """Async InferenceOperations with fully automatic streaming support.

        Mirror of the sync version in ``pydo/operations/_patch.py``.
        """

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            install_streaming_wrappers(
                self, _GeneratedInferenceOperations, _ops, is_async=True
            )

        async def create_async_invoke(self, body, **kwargs):
            try:
                return await super().create_async_invoke(body, **kwargs)
            except HttpResponseError as exc:
                recovered = recover_async_invoke_from_200_error(exc)
                if recovered is not None:
                    return recovered
                raise


# ---------------------------------------------------------------------------
# Agent Inference operations (async)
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
            AsyncStreamingMixin,
            install_streaming_wrappers,
        )

    class AgentInferenceOperations(
        AsyncStreamingMixin, _GeneratedAgentInferenceOperations
    ):
        """Async AgentInferenceOperations with fully automatic streaming support.

        Mirror of the sync version in ``pydo/operations/_patch.py``.
        """

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            install_streaming_wrappers(
                self, _GeneratedAgentInferenceOperations, _ops, is_async=True
            )


# ---------------------------------------------------------------------------
# Insights PromQL form posts (async)
# ---------------------------------------------------------------------------

try:
    from ._operations import InsightsOperations as _GeneratedInsightsOperations

    _HAS_INSIGHTS = True
except ImportError:
    _HAS_INSIGHTS = False

if _HAS_INSIGHTS:
    from pydo.custom_insights_prom import AsyncPromFormMixin

    class InsightsOperations(  # pylint: disable=too-few-public-methods
        AsyncPromFormMixin, _GeneratedInsightsOperations
    ):
        """Async Insights operations, including form-urlencoded PromQL posts."""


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
        """Async Signals operations. ``agent_id`` aliases ``environment_id``."""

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
    from pydo.aio.custom_sandbox_file_transfers import AsyncSandboxFileTransfersMixin

    class SandboxesOperations(
        AsyncSandboxFileTransfersMixin, _GeneratedSandboxesOperations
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
