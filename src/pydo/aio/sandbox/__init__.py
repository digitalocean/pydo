# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Async DigitalOcean Sandboxes (``/v2/sandboxes``).

Hand-written; preserved across ``make generate``. The async twin of
:mod:`pydo.sandbox`. Errors and types are shared with it.
"""

from pydo.sandbox.errors import (
    AuthenticationError,
    CommandError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    SandboxError,
    SandboxTimeoutError,
    ServiceError,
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

from .client import SandboxClient
from .commands import Command, Commands
from pydo.sandbox._exec import ExecEvent, ExecInfo, ExecResult, ProcessInfo
from .exec import Exec, ExecSession, Process, Processes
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
from pydo.sandbox._ingress import DEFAULT_PREVIEW_PORTS, PreviewUrlInfo, PreviewUrlState
from pydo.sandbox._workspaces import WorkspaceInfo, WorkspaceState
from .ingress import PreviewUrl
from .workspaces import Workspace
from .templates import Pages, Template
from .sandbox import Sandbox, SandboxPaginator

__all__ = [
    "AuthenticationError",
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
    "ExecInfo",
    "ExecResult",
    "ExecSession",
    "Process",
    "ProcessInfo",
    "Processes",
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
