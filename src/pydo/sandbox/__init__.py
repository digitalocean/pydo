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

The async twin is :mod:`pydo.aio.sandbox`.
"""

from ._commands import CommandEvent, CommandInfo, CommandResult
from .client import SandboxClient
from .commands import Command, Commands
from ._exec import ExecEvent, ExecInfo, ExecResult, ProcessInfo
from .exec import Exec, ExecSession, Process, Processes
from ._files import FileEntry, FileType, MakeDirResult
from ._transfers import FileTransferResult
from .files import Files
from ._templates import ImageSource, TemplateBuildInfo, TemplateInfo, TemplateStatus
from .templates import Pages, Template
from ._snapshots import SnapshotInfo, SnapshotState
from .snapshots import Snapshot
from ._ingress import DEFAULT_PREVIEW_PORTS, PreviewUrlInfo, PreviewUrlState
from .ingress import PreviewUrl
from ._workspaces import WorkspaceInfo, WorkspaceState
from .workspaces import Workspace
from .errors import (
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
    "AuthenticationError",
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
