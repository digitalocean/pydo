# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""DigitalOcean Sandboxes (``/v2/sandboxes``).

Hand-written; preserved across ``make generate``. Not imported by ``import pydo``:
import it where you use it.

.. code-block:: python

    from pydo.sandbox import Sandbox

    sandbox = Sandbox.create(template="coding-base")
    sandbox.pause()
    sandbox.resume()
    sandbox.kill()

``Sandbox.create(agent=Agent(...))`` creates the sandbox with an agent running in it and
returns an :class:`AgentSandbox`: every sandbox call works on it, and ``box.agent`` is the agent.

The async twin is :mod:`pydo.aio.sandbox`.
"""

from ._agent import Agent, ApprovalRequest, WebhookSetup, WebhookTrigger
from ._commands import CommandEvent, CommandInfo, CommandResult
from ._spec import Bash, Email, Permissions, Secret, Slack, StreamChunk
from .agent_sandbox import AgentHandle, AgentSandbox
from .client import SandboxClient
from .commands import Command, Commands
from ._exec import ExecEvent, ExecInfo, ExecResult
from .exec import Exec, ExecSession, ExecStream
from ._files import FileEntry, FileType, MakeDirResult
from ._transfers import FileTransferResult
from .files import Files
from ._templates import ImageSource, TemplateBuildInfo, TemplateInfo, TemplateStatus
from .templates import Pages, Template
from ._snapshots import SnapshotInfo, SnapshotState
from .snapshots import Snapshot
from .spec import Image
from .trigger import Trigger
from ._ingress import DEFAULT_PREVIEW_PORTS, PreviewUrlInfo, PreviewUrlState
from .ingress import PreviewUrl
from ._workspaces import WorkspaceInfo, WorkspaceState
from .workspaces import Workspace
from .errors import (
    AuthenticationError,
    AuthError,
    BuildError,
    CommandError,
    CommandTimeoutError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    NotSupportedError,
    PermissionDeniedError,
    RateLimitError,
    SandboxError,
    SandboxTimeoutError,
    ServiceError,
    StateError,
    UnsupportedError,
    TooLargeError,
)
from ._metrics import DEFAULT_INSIGHTS_REGION, Metric
from .sandbox import Sandbox, SandboxPaginator
from .types import (
    DEFAULT_SIZE,
    DEFAULT_TEMPLATE,
    ForkError,
    ForkResult,
    SandboxInfo,
    SandboxState,
)

__all__ = [
    "DEFAULT_INSIGHTS_REGION",
    "DEFAULT_PREVIEW_PORTS",
    "PreviewUrl",
    "PreviewUrlInfo",
    "PreviewUrlState",
    "Metric",
    "Agent",
    "AgentHandle",
    "AgentSandbox",
    "ApprovalRequest",
    "AuthError",
    "AuthenticationError",
    "Bash",
    "BuildError",
    "CommandTimeoutError",
    "Email",
    "ExecStream",
    "Image",
    "NotSupportedError",
    "Permissions",
    "Secret",
    "Slack",
    "StateError",
    "StreamChunk",
    "Trigger",
    "UnsupportedError",
    "WebhookSetup",
    "WebhookTrigger",
    "Command",
    "CommandEvent",
    "CommandInfo",
    "CommandResult",
    "Commands",
    "Exec",
    "ExecEvent",
    "ExecInfo",
    "ExecResult",
    "ExecSession",
    "ForkError",
    "ForkResult",
    "FileEntry",
    "FileTransferResult",
    "FileType",
    "Files",
    "MakeDirResult",
    "ImageSource",
    "Pages",
    "Snapshot",
    "SnapshotInfo",
    "SnapshotState",
    "Template",
    "TemplateBuildInfo",
    "TemplateInfo",
    "TemplateStatus",
    "Workspace",
    "WorkspaceInfo",
    "WorkspaceState",
    "CommandError",
    "ConflictError",
    "DEFAULT_SIZE",
    "DEFAULT_TEMPLATE",
    "InvalidRequestError",
    "NotFoundError",
    "PermissionDeniedError",
    "RateLimitError",
    "Sandbox",
    "SandboxClient",
    "SandboxError",
    "SandboxInfo",
    "SandboxPaginator",
    "SandboxState",
    "SandboxTimeoutError",
    "ServiceError",
    "TooLargeError",
]
