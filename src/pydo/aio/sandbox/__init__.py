# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Async DigitalOcean Sandboxes (``/v2/sandboxes``).

Hand-written; preserved across ``make generate``. The async twin of
:mod:`pydo.sandbox`. Errors and types are shared with it.
"""

from pydo.sandbox._agent import Agent, ApprovalRequest, WebhookSetup, WebhookTrigger
from pydo.sandbox._spec import Bash, Email, Permissions, Secret, Slack, StreamChunk
from pydo.sandbox.errors import (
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
from pydo.sandbox._commands import CommandEvent, CommandInfo, CommandResult
from pydo.sandbox.types import (
    DEFAULT_SIZE,
    DEFAULT_TEMPLATE,
    ForkError,
    ForkResult,
    SandboxInfo,
    SandboxState,
)

from .agent_sandbox import AgentHandle, AgentSandbox
from .client import SandboxClient
from .commands import Command, Commands
from pydo.sandbox._exec import ExecEvent, ExecResult
from .exec import Exec, ExecSession, ExecStream
from pydo.sandbox._files import FileEntry, FileType, MakeDirResult
from pydo.sandbox._transfers import FileTransferResult
from .files import Files
from pydo.sandbox._templates import (
    ImageSource,
    TemplateBuildInfo,
    TemplateInfo,
    TemplateStatus,
)
from pydo.sandbox._snapshots import SnapshotInfo, SnapshotState
from .snapshots import Snapshot
from .spec import Image
from .trigger import Trigger
from pydo.sandbox._ingress import DEFAULT_PREVIEW_PORTS, PreviewUrlInfo, PreviewUrlState
from pydo.sandbox._workspaces import WorkspaceInfo, WorkspaceState
from .ingress import PreviewUrl
from .workspaces import Workspace
from .templates import Pages, Template
from .sandbox import Sandbox, SandboxPaginator

__all__ = [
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
    "DEFAULT_PREVIEW_PORTS",
    "PreviewUrl",
    "PreviewUrlInfo",
    "PreviewUrlState",
    "Command",
    "CommandEvent",
    "CommandInfo",
    "CommandResult",
    "Commands",
    "Exec",
    "ExecEvent",
    "ExecResult",
    "ExecSession",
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
    "ForkError",
    "ForkResult",
    "SandboxInfo",
    "SandboxPaginator",
    "SandboxState",
    "SandboxTimeoutError",
    "ServiceError",
    "TooLargeError",
]
