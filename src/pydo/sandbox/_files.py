# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Types and helpers shared by the sync and async sandbox files.

Hand-written; preserved across ``make generate``.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional, Union

from .errors import SandboxError
from .types import _parse_time

#: ``"file"``, ``"directory"``, ``"symlink"`` or ``"unspecified"``.
FileType = str

_TYPES = {
    "FILE_ENTRY_TYPE_FILE": "file",
    "FILE_ENTRY_TYPE_DIRECTORY": "directory",
    "FILE_ENTRY_TYPE_SYMLINK": "symlink",
}


@dataclass(frozen=True)
class FileEntry:
    """A file, directory or symlink in the sandbox."""

    name: str
    type: FileType
    #: The absolute path in the sandbox.
    path: str
    #: Size in bytes.
    size: int = 0
    #: Unix mode bits, such as ``420`` (``0o644``).
    mode: int = 0
    #: The permissions in ``ls`` form, such as ``-rw-r--r--``.
    permissions: str = ""
    owner: str = ""
    group: str = ""
    modified_time: Optional[datetime] = None
    #: Where a symlink points. ``None`` for anything else.
    symlink_target: Optional[str] = None


@dataclass(frozen=True)
class WriteInfo:
    """The outcome of an upload."""

    #: The absolute path written to (the directory, for an archive).
    path: str
    bytes_written: int


@dataclass(frozen=True)
class MakeDirResult:
    """The outcome of :meth:`Files.make_dir`."""

    #: ``False`` when the directory already existed.
    created: bool
    entry: FileEntry


def _int(raw: Any) -> int:
    try:
        return int(raw) if raw not in (None, "") else 0
    except (TypeError, ValueError):
        return 0


def to_entry(raw: Any) -> FileEntry:
    """Builds a :class:`FileEntry` from a file entry object."""
    if not isinstance(raw, dict) or not raw.get("path"):
        raise SandboxError("the API response did not include the file entry")
    modified = raw.get("modified_time")
    return FileEntry(
        name=raw.get("name") or "",
        type=_TYPES.get(raw.get("type") or "", "unspecified"),
        path=raw["path"],
        size=_int(raw.get("size")),
        mode=_int(raw.get("mode")),
        permissions=raw.get("permissions") or "",
        owner=raw.get("owner") or "",
        group=raw.get("group") or "",
        modified_time=_parse_time(modified) if modified else None,
        symlink_target=raw.get("symlink_target") or None,
    )


def to_make_dir(raw: Any) -> MakeDirResult:
    """Builds a :class:`MakeDirResult`. ``created`` is omitted from the body when false."""
    raw = raw if isinstance(raw, dict) else {}
    return MakeDirResult(
        created=bool(raw.get("created")), entry=to_entry(raw.get("entry"))
    )


def require_path(path: str, name: str = "path") -> str:
    if not isinstance(path, str) or not path.strip():
        raise SandboxError("`%s` is required" % name)
    return path


def require_depth(depth: Optional[int]) -> Optional[int]:
    if depth is None:
        return None
    if isinstance(depth, bool) or not isinstance(depth, int) or depth < 0:
        raise SandboxError("`depth` must be a non-negative integer")
    return depth


def to_bytes(data: Union[str, bytes]) -> bytes:
    """Encodes the upload body: ``str`` as UTF-8, bytes-like as is."""
    if isinstance(data, str):
        return data.encode("utf-8")
    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)
    raise SandboxError("`data` must be str or bytes")
