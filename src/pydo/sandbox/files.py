# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Files in a sandbox: ``/v2/sandboxes/{id}/files``.

Hand-written; preserved across ``make generate``. Every call goes through the
generated ``client.sandboxes`` operations, so auth, User-Agent and the API
origin match the rest of pydo. ``upload`` and ``download`` move a file of up to
50 GiB, using the direct route for small files and the staged Spaces route for
large ones, and check it by SHA-256 both ways; they are
``client.sandboxes.upload_file`` and ``download_file`` for this sandbox.

.. code-block:: python

    sandbox.files.upload("/workspace/data.bin", "data.bin")
    sandbox.files.download("/workspace/data.bin", "copy.bin")
    sandbox.files.upload("/workspace/hello.txt", b"Hello")
    for entry in sandbox.files.list("/workspace"):
        print(entry.type, entry.path, entry.size)
"""

from typing import Any, Callable, List, Optional

from . import _files as _f
from ._files import FileEntry, MakeDirResult
from ._transfers import FileTransferResult
from ._transport import call as _call


class Files:
    """Reads, writes and manages the files of one sandbox."""

    def __init__(self, client: Any, sandbox_id: str) -> None:
        self._client = client
        self._sandbox_id = sandbox_id

    # -- transfers -------------------------------------------------------

    def upload(
        self,
        remote_path: str,
        source: Any,
        *,
        is_archive: bool = False,
        concurrency: int = 4,
        on_progress: Optional[Callable[[int, int], Any]] = None,
    ) -> FileTransferResult:
        """Uploads a file of up to 50 GiB to ``remote_path``.

        Missing parent directories are created and an existing file is replaced.

        :param source: A local path (``str`` or ``os.PathLike``), bytes, or a
            binary file object that can seek. A ``str`` is always a path, never
            the content: to upload text, pass ``text.encode()``.
        :keyword is_archive: ``source`` is a tar archive to extract into the
            directory ``remote_path``.
        :keyword concurrency: How many parts are sent at once on the staged route.
        :keyword on_progress: Called as ``on_progress(sent_bytes, total_bytes)``.
        :return: A :class:`FileTransferResult`.

        See ``client.sandboxes.upload_file`` for the details.
        """
        return self._client.sandboxes.upload_file(
            self._sandbox_id,
            remote_path,
            source,
            is_archive=is_archive,
            concurrency=concurrency,
            on_progress=on_progress,
        )

    def download(
        self,
        remote_path: str,
        dest: Any,
        *,
        as_archive: bool = False,
        on_progress: Optional[Callable[[int, int], Any]] = None,
    ) -> FileTransferResult:
        """Downloads a file of up to 50 GiB from ``remote_path``.

        :param dest: A local path (``str`` or ``os.PathLike``), or a binary file
            object such as ``io.BytesIO()`` to keep the bytes in memory. A path
            is written to a temporary file and renamed into place once the
            SHA-256 matches, so a failed download leaves nothing behind.
        :keyword as_archive: Download ``remote_path`` as a tar archive. Required
            for a directory.
        :keyword on_progress: Called as ``on_progress(received_bytes, total_bytes)``.
        :return: A :class:`FileTransferResult`.
        :raises NotFoundError: ``remote_path`` does not exist.

        See ``client.sandboxes.download_file`` for the details.
        """
        return self._client.sandboxes.download_file(
            self._sandbox_id,
            remote_path,
            dest,
            as_archive=as_archive,
            on_progress=on_progress,
        )

    # -- metadata --------------------------------------------------------

    def list(self, path: str, *, depth: Optional[int] = None) -> List[FileEntry]:
        """Lists a directory. Symlinks are listed, not followed.

        :keyword depth: How many levels to list. ``1``, the default, lists the
            directory's own entries; ``2`` adds the entries of its subdirectories.
        """
        res = _call(
            self._client.sandboxes.list_files,
            self._sandbox_id,
            path=_f.require_path(path),
            depth=_f.require_depth(depth),
        )
        return [_f.to_entry(raw) for raw in (res or {}).get("entries") or []]

    def get_info(self, path: str) -> FileEntry:
        """Describes a file, directory or symlink.

        Raises :class:`NotFoundError` when nothing is at ``path``.
        """
        res = _call(
            self._client.sandboxes.get_file_info,
            self._sandbox_id,
            path=_f.require_path(path),
        )
        return _f.to_entry((res or {}).get("entry"))

    def exists(self, path: str) -> bool:
        """True when a file, directory or symlink exists at ``path``."""
        res = _call(
            self._client.sandboxes.get_files_exists,
            self._sandbox_id,
            path=_f.require_path(path),
        )
        return bool((res or {}).get("exists"))

    def make_dir(self, path: str) -> MakeDirResult:
        """Creates a directory and any missing parents.

        ``created`` is ``False`` when the directory already existed.
        """
        res = _call(
            self._client.sandboxes.post_files_make_directory,
            self._sandbox_id,
            {"path": _f.require_path(path)},
        )
        return _f.to_make_dir(res)

    def move(self, source: str, destination: str) -> FileEntry:
        """Moves or renames a file, directory or symlink.

        Returns the entry at its new path. Missing parents of ``destination``
        are created, and a file already there is replaced.
        """
        body = {
            "source": _f.require_path(source, "source"),
            "destination": _f.require_path(destination, "destination"),
        }
        res = _call(self._client.sandboxes.post_files_move, self._sandbox_id, body)
        return _f.to_entry((res or {}).get("entry"))

    def remove(self, path: str) -> None:
        """Removes a file, or a directory with everything in it.

        A missing path is not an error.
        """
        _call(
            self._client.sandboxes.post_files_remove,
            self._sandbox_id,
            {"path": _f.require_path(path)},
        )


__all__ = ["FileEntry", "FileTransferResult", "Files", "MakeDirResult"]
