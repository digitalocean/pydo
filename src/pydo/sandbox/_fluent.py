# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Fluent template builder: chained steps compiled to a Dockerfile plus a build context.

Hand-written; preserved across ``make generate``. Nothing here talks to the API:
``Template.build(builder, name)`` uploads the packed context and sends the
compiled Dockerfile. The server builds it with BuildKit and rebases the result
onto ``base_template``.

.. code-block:: python

    template = (
        Template(file_ignore_patterns=["__pycache__", "*.pyc"])
        .from_python_image("3.12")
        .apt_install("curl")
        .pip_install("fastapi", "uvicorn")
        .copy("app", "/workspace/app")
        .set_workdir("/workspace/app")
        .set_start_cmd("uvicorn main:app --port 8000", wait_for_url("http://localhost:8000/health"))
    )
    built = Template.build(template, "fastapi-svc", on_build_logs=print)
"""

import fnmatch
import gzip
import hashlib
import io
import json
import os
import re
import shlex
import tarfile
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from ._templates import DEFAULT_BASE_TEMPLATE
from .errors import SandboxError

#: Python version ``from_python_image`` uses when none is given.
DEFAULT_PYTHON_VERSION = "3.12"
DEFAULT_BASE_IMAGE = "ubuntu:24.04"

#: The largest build context the API accepts (gzipped).
MAX_CONTEXT_BYTES = 2 * 1024 * 1024 * 1024

# Same commands the server expands pip_install / apt_install into.
_APT_PREFIX = (
    "apt-get update && DEBIAN_FRONTEND=noninteractive "
    "apt-get install -y --no-install-recommends"
)
_PIP_PREFIX = "pip install --no-cache-dir"

_SECRET_NAME = re.compile(r"^[A-Za-z0-9_]+$")
_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_COPY_LINE = re.compile(r"^\s*(COPY|ADD)\s+(.*)$", re.IGNORECASE)
_FROM_LINE = re.compile(r"^\s*FROM\s+", re.IGNORECASE)


@dataclass(frozen=True)
class ReadyCheck:
    """A URL that must answer before a sandbox counts as ready.

    ``Sandbox.create`` polls it from inside the sandbox (with ``curl``, ``wget``
    or ``python3``, whichever the image has) until it answers 2xx/3xx or
    ``timeout`` seconds pass. It is not checked during the template build.
    """

    url: str
    timeout: float = 60.0

    def command(self) -> str:
        """The shell probe ``Sandbox.create`` runs in the sandbox."""
        url = shlex.quote(self.url)
        seconds = max(1, int(self.timeout))
        return (
            "u=%s; end=$(( $(date +%%s) + %d )); while :; do "
            "if command -v curl >/dev/null 2>&1; then "
            'curl -fsS -o /dev/null --max-time 5 "$u" && exit 0; '
            "elif command -v wget >/dev/null 2>&1; then "
            'wget -q -T 5 -O /dev/null "$u" && exit 0; '
            "elif command -v python3 >/dev/null 2>&1; then "
            "python3 -c 'import sys,urllib.request; "
            'urllib.request.urlopen(sys.argv[1], timeout=5)\' "$u" >/dev/null 2>&1 && exit 0; '
            'else echo "no curl, wget or python3 to probe $u" >&2; exit 2; fi; '
            '[ "$(date +%%s)" -ge "$end" ] && exit 1; sleep 1; done'
        ) % (url, seconds)


def wait_for_url(url: str, *, timeout: float = 60.0) -> ReadyCheck:
    """A ready check for :meth:`TemplateBuilder.set_start_cmd`.

    ``url`` is as seen from inside the sandbox, such as ``http://localhost:8000/health``.
    """
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise SandboxError("wait_for_url: `url` must start with http:// or https://")
    if any(c.isspace() for c in url):
        raise SandboxError("wait_for_url: `url` must not contain whitespace")
    if timeout <= 0:
        raise SandboxError("wait_for_url: `timeout` must be positive")
    return ReadyCheck(url=url, timeout=float(timeout))


def _one_line(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SandboxError("%s is required" % what)
    if "\n" in value or "\r" in value:
        raise SandboxError(
            "%s must be a single line (pass a list to run_cmd to chain commands)" % what
        )
    return value.strip()


def _flatten(items: Iterable[Any]) -> List[str]:
    out: List[str] = []
    for item in items:
        if isinstance(item, str):
            out.append(item)
        else:
            out.extend(item)
    return out


def _packages(items: Iterable[Any], what: str) -> str:
    pkgs = [p.strip() for p in _flatten(items) if p and p.strip()]
    if not pkgs:
        raise SandboxError("%s: pass at least one package" % what)
    for p in pkgs:
        if "\n" in p or "\r" in p:
            raise SandboxError("%s: package %r contains a newline" % (what, p))
    return " ".join(shlex.quote(p) for p in pkgs)


def _context_rel(src: str, what: str) -> str:
    """A COPY source as a clean POSIX path relative to the build context."""
    raw = _one_line(src, what).replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:/", raw):
        raise SandboxError(
            "%s: %r must be relative to file_context_path, not absolute" % (what, src)
        )
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise SandboxError("%s: %r must stay inside file_context_path" % (what, src))
    return "/".join(parts) or "."


def _abs_dest(dest: str, what: str) -> str:
    dest = _one_line(dest, what)
    if not dest.startswith("/") or ".." in dest.split("/"):
        raise SandboxError("%s: %r must be an absolute path" % (what, dest))
    return dest


def _env_value(value: str) -> str:
    if value == "":
        return '""'
    if any(c in value for c in " \t\"'\\$"):
        return "'" + value.replace("'", "'\"'\"'") + "'"
    return value


def _ignored(rel: str, patterns: Sequence[str]) -> bool:
    """``.dockerignore``-style match: whole path, any path segment, or a directory prefix."""
    parts = rel.split("/")
    for pat in patterns:
        p = pat.strip().replace("\\", "/").rstrip("/")
        if p.startswith("./"):
            p = p[2:]
        if not p:
            continue
        if fnmatch.fnmatchcase(rel, p) or rel.startswith(p + "/"):
            return True
        if "/" not in p and any(fnmatch.fnmatchcase(part, p) for part in parts):
            return True
    return False


def _dockerfile_copy_sources(text: str) -> List[str]:
    """COPY/ADD sources a Dockerfile reads from the build context."""
    lines: List[str] = []
    pending = ""
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if not pending and line.lstrip().startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        lines.append(pending + line)
        pending = ""
    if pending:
        lines.append(pending)

    sources: List[str] = []
    for line in lines:
        m = _COPY_LINE.match(line)
        if not m:
            continue
        args = m.group(2).strip()
        if args.startswith("["):
            try:
                tokens = [str(t) for t in json.loads(args)]
            except ValueError as err:
                raise SandboxError(
                    "from_dockerfile: invalid %s line" % m.group(1)
                ) from err
        else:
            tokens = args.split()
        if any(t.startswith("--from") for t in tokens):
            continue
        tokens = [t for t in tokens if not t.startswith("--")]
        for src in tokens[:-1]:
            if "://" in src:
                continue
            sources.append(_context_rel(src, "from_dockerfile COPY source"))
    return sources


class TemplateBuilder:  # pylint: disable=too-many-instance-attributes
    """Chain steps, then pass it to ``Template.build``. ``Template()`` with no arguments returns one.

    :keyword file_context_path: Directory ``copy`` sources are relative to.
        Defaults to the current working directory.
    :keyword file_ignore_patterns: Patterns left out of the build context, such as
        ``"__pycache__"``, ``"*.pyc"`` or ``"node_modules/"``.
    """

    def __init__(
        self,
        *,
        file_context_path: Optional[str] = None,
        file_ignore_patterns: Optional[Sequence[str]] = None,
    ) -> None:
        self._context = os.path.abspath(file_context_path or os.getcwd())
        self._ignore: List[str] = list(file_ignore_patterns or [])
        self._image: Optional[str] = None
        self._dockerfile: Optional[str] = None
        self._base_template: Optional[str] = None
        self._lines: List[str] = []
        self._copy_sources: List[str] = []
        self._secrets: Dict[str, str] = {}
        #: Set by :meth:`set_start_cmd`; the built template carries it to ``Sandbox.create``.
        self.ready_check: Optional[ReadyCheck] = None

    def __repr__(self) -> str:
        return "TemplateBuilder(image=%r, base_template=%r, steps=%d)" % (
            self._image or ("<dockerfile>" if self._dockerfile else None),
            self.base_template,
            len(self._lines),
        )

    # -- sources --------------------------------------------------------

    def file_ignore_patterns(
        self, *patterns: Union[str, Sequence[str]]
    ) -> "TemplateBuilder":
        """Adds patterns left out of the build context."""
        self._ignore.extend(_flatten(patterns))
        return self

    def from_image(self, image: str) -> "TemplateBuilder":
        """Starts from an OCI image (``FROM image``)."""
        image = _one_line(image, "from_image: `image`")
        if any(c.isspace() for c in image):
            raise SandboxError("from_image: `image` must not contain whitespace")
        self._set_source(image=image)
        return self

    def from_base_image(self) -> "TemplateBuilder":
        """Starts from the distro the ``coding-base`` sandbox base uses (``ubuntu:24.04``)."""
        return self.from_image(DEFAULT_BASE_IMAGE)

    def from_python_image(
        self, version: str = DEFAULT_PYTHON_VERSION
    ) -> "TemplateBuilder":
        """Starts from the official slim Python image (``FROM python:<version>-slim``)."""
        return self.from_image(
            "python:%s-slim" % _one_line(version, "from_python_image: `version`")
        )

    def from_dockerfile(self, dockerfile: str) -> "TemplateBuilder":
        """Starts from a Dockerfile: a path (relative to ``file_context_path``) or its text.

        Its ``COPY``/``ADD`` sources are packed into the build context. Later
        steps are appended after it. Single-stage only.
        """
        if not isinstance(dockerfile, str) or not dockerfile.strip():
            raise SandboxError("from_dockerfile: pass a path or the Dockerfile text")
        text = dockerfile
        if "\n" not in dockerfile and not _FROM_LINE.match(dockerfile):
            path = os.path.join(self._context, dockerfile)
            try:
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
            except OSError as err:
                raise SandboxError(
                    "from_dockerfile: cannot read %s: %s" % (path, err)
                ) from err
        if not any(_FROM_LINE.match(line) for line in text.splitlines()):
            raise SandboxError(
                "from_dockerfile: the Dockerfile has no FROM instruction"
            )
        sources = _dockerfile_copy_sources(text)
        self._set_source(dockerfile=text.rstrip() + "\n")
        self._copy_sources.extend(sources)
        return self

    def from_template(self, name: str) -> "TemplateBuilder":
        """Rebases onto this base template (a catalog name such as ``coding-base``).

        It picks the sandbox base, not the image: also call ``from_image``,
        ``from_python_image`` or ``from_dockerfile``.
        """
        self._base_template = _one_line(name, "from_template: `name`")
        return self

    # -- steps ----------------------------------------------------------

    def apt_install(self, *packages: Union[str, Sequence[str]]) -> "TemplateBuilder":
        """``apt-get install`` packages (Debian/Ubuntu images)."""
        self._lines.append(
            "RUN %s %s" % (_APT_PREFIX, _packages(packages, "apt_install"))
        )
        return self

    def pip_install(self, *packages: Union[str, Sequence[str]]) -> "TemplateBuilder":
        """``pip install`` packages. Version specifiers such as ``fastapi>=0.110`` are quoted."""
        self._lines.append(
            "RUN %s %s" % (_PIP_PREFIX, _packages(packages, "pip_install"))
        )
        return self

    def run_cmd(
        self,
        command: Union[str, Sequence[str]],
        *,
        secrets: Optional[Mapping[str, str]] = None,
    ) -> "TemplateBuilder":
        """Runs a shell command at build time. A list is joined with ``&&``.

        :keyword secrets: Name to value. Each is exposed to this command only, as
            an environment variable of that name (a BuildKit secret mount). Values
            are sent with the build request and never written into the image or
            the Dockerfile.
        """
        if not isinstance(command, str):
            command = " && ".join(
                _one_line(c, "run_cmd: each command") for c in command
            )
        cmd = _one_line(command, "run_cmd: `command`")
        mounts = []
        for name in sorted(secrets or {}):
            value = (secrets or {})[name]
            if not _SECRET_NAME.match(name or ""):
                raise SandboxError(
                    "run_cmd: secret name %r must be [A-Za-z0-9_]" % name
                )
            if not isinstance(value, str):
                raise SandboxError("run_cmd: secret %r must be a string" % name)
            if name in self._secrets and self._secrets[name] != value:
                raise SandboxError(
                    "run_cmd: secret %r was given two different values" % name
                )
            self._secrets[name] = value
            mounts.append("--mount=type=secret,id=%s,env=%s" % (name, name))
        self._lines.append("RUN " + " ".join(mounts + [cmd]))
        return self

    def copy(self, src: str, dest: str) -> "TemplateBuilder":
        """Copies a file or directory from ``file_context_path`` into the image.

        A directory's contents land in ``dest``, as with Docker ``COPY``.
        """
        rel = _context_rel(src, "copy: `src`")
        dst = _abs_dest(dest, "copy: `dest`")
        self._copy_sources.append(rel)
        if any(c.isspace() for c in rel + dst):
            self._lines.append("COPY " + json.dumps([rel, dst]))
        else:
            self._lines.append("COPY %s %s" % (rel, dst))
        return self

    def set_workdir(self, path: str) -> "TemplateBuilder":
        """Sets the working directory for later steps and the start command."""
        self._lines.append("WORKDIR " + _abs_dest(path, "set_workdir: `path`"))
        return self

    def set_user(self, user: str) -> "TemplateBuilder":
        """Sets the user for later steps and the start command."""
        user = _one_line(user, "set_user: `user`")
        if any(c.isspace() for c in user):
            raise SandboxError("set_user: `user` must not contain whitespace")
        self._lines.append("USER " + user)
        return self

    def set_envs(self, envs: Mapping[str, str]) -> "TemplateBuilder":
        """Sets environment variables in the image. Not for secrets: they are baked in."""
        if not envs:
            raise SandboxError("set_envs: pass at least one variable")
        for key in sorted(envs):
            value = envs[key]
            if not _ENV_KEY.match(key or ""):
                raise SandboxError("set_envs: invalid variable name %r" % key)
            if not isinstance(value, str) or "\n" in value or "\r" in value:
                raise SandboxError("set_envs: %r must be a single-line string" % key)
            self._lines.append("ENV %s=%s" % (key, _env_value(value)))
        return self

    def set_start_cmd(
        self, command: str, ready_cmd: Optional[ReadyCheck] = None
    ) -> "TemplateBuilder":
        """Sets the command every sandbox from this template starts with.

        :param ready_cmd: Optional :func:`wait_for_url` check. ``Sandbox.create``
            waits for it after the sandbox starts.
        """
        self._lines.append("CMD " + _one_line(command, "set_start_cmd: `command`"))
        if ready_cmd is not None and not isinstance(ready_cmd, ReadyCheck):
            raise SandboxError(
                "set_start_cmd: `ready_cmd` must come from wait_for_url()"
            )
        self.ready_check = ready_cmd
        return self

    # -- compiled output --------------------------------------------------

    @property
    def base_template(self) -> str:
        """The base template the image is rebased onto."""
        return self._base_template or DEFAULT_BASE_TEMPLATE

    @property
    def build_secrets(self) -> Dict[str, str]:
        """Secrets ``run_cmd`` steps use, sent with the build request."""
        return dict(self._secrets)

    def context_paths(self) -> List[str]:
        """Context-relative paths ``COPY`` reads, in first-use order."""
        return list(dict.fromkeys(self._copy_sources))

    def to_dockerfile(self) -> str:
        """The Dockerfile the server builds."""
        if self._dockerfile is not None:
            head = self._dockerfile
        elif self._image is not None:
            head = "FROM %s\n" % self._image
        else:
            raise SandboxError(
                "template has no image: call from_image, from_python_image or from_dockerfile"
            )
        return head + "".join(line + "\n" for line in self._lines)

    def pack_context(self) -> Optional[Tuple[bytes, str]]:
        """The gzipped tar of every ``COPY`` source and its sha256 (the ``files_hash``).

        ``None`` when nothing is copied. The archive is reproducible (fixed
        timestamps and owners), so an unchanged context is not uploaded twice.
        """
        paths = self.context_paths()
        if not paths:
            return None
        entries = self._context_entries(paths)
        buf = io.BytesIO()
        with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
                for arcname in sorted(entries):
                    _add_entry(tar, entries[arcname], arcname)
        archive = buf.getvalue()
        if len(archive) > MAX_CONTEXT_BYTES:
            raise SandboxError(
                "build context is %d bytes; the limit is %d"
                % (len(archive), MAX_CONTEXT_BYTES)
            )
        return archive, hashlib.sha256(archive).hexdigest()

    # -- internals ------------------------------------------------------

    def _set_source(
        self, *, image: Optional[str] = None, dockerfile: Optional[str] = None
    ) -> None:
        if self._image is not None or self._dockerfile is not None:
            raise SandboxError(
                "template already has an image: call one of from_image, "
                "from_python_image or from_dockerfile, once"
            )
        self._image = image
        self._dockerfile = dockerfile

    def _context_entries(self, paths: Sequence[str]) -> Dict[str, str]:
        """Archive name to local path for every packed file and directory."""
        entries: Dict[str, str] = {}
        raw_total = 0
        for rel in paths:
            root = self._context if rel == "." else os.path.join(self._context, rel)
            if not os.path.lexists(root):
                raise SandboxError(
                    "copy source %r not found in %s" % (rel, self._context)
                )
            if rel != ".":
                entries[rel] = root
            if not os.path.isdir(root) or os.path.islink(root):
                raw_total += os.path.getsize(root) if os.path.isfile(root) else 0
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                rel_dir = os.path.relpath(dirpath, self._context).replace(os.sep, "/")
                kept = []
                for d in sorted(dirnames):
                    arc = d if rel_dir == "." else rel_dir + "/" + d
                    if _ignored(arc, self._ignore):
                        continue
                    kept.append(d)
                    entries[arc] = os.path.join(dirpath, d)
                dirnames[:] = kept
                for f in filenames:
                    arc = f if rel_dir == "." else rel_dir + "/" + f
                    if _ignored(arc, self._ignore):
                        continue
                    path = os.path.join(dirpath, f)
                    entries[arc] = path
                    if os.path.isfile(path) and not os.path.islink(path):
                        raw_total += os.path.getsize(path)
            if raw_total > MAX_CONTEXT_BYTES:
                raise SandboxError(
                    "build context exceeds %d bytes; add file_ignore_patterns"
                    % MAX_CONTEXT_BYTES
                )
        return entries


def _add_entry(tar: tarfile.TarFile, path: str, arcname: str) -> None:
    info = tar.gettarinfo(path, arcname=arcname)
    info.mtime = 0
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    if info.isdir():
        info.mode = 0o755
        tar.addfile(info)
    elif info.isreg():
        info.mode = 0o755 if info.mode & 0o111 else 0o644
        with open(path, "rb") as fh:
            tar.addfile(info, fh)
    elif info.issym():
        tar.addfile(info)
    # Sockets, devices and FIFOs are skipped.


__all__ = ["ReadyCheck", "TemplateBuilder", "wait_for_url"]
