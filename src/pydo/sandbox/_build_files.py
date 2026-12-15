# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Uploads a template build context: ``/v2/sandboxes/templates/build-files``.

Hand-written; preserved across ``make generate``. Hand-rolled requests until the
OpenAPI spec carries these routes. The archive is addressed by its sha256
(``files_hash``): one already stored for the team is not sent again.
"""

import logging
import time
from typing import Any, Dict, List

import requests
import urllib3
from requests.auth import AuthBase

from ._transport import request_json
from .errors import SandboxError

_LOG = logging.getLogger(__name__)

_PATH = "/v2/sandboxes/templates/build-files"

#: Part size when the API does not choose one.
DEFAULT_PART_SIZE = 8 * 1024 * 1024

#: Part URLs requested per call.
_PART_URL_BATCH = 100

#: Seconds to connect to storage, and to wait for it between bytes.
_STORAGE_TIMEOUT = (10, 300)

_PUT_ATTEMPTS = 3

_STORAGE_ERRORS = (requests.RequestException, urllib3.exceptions.HTTPError)


class _NoAuth(AuthBase):  # pylint: disable=too-few-public-methods
    """Sends no credentials: presigned URLs carry their own signature."""

    def __call__(self, r):
        return r


def upload_build_context(client: Any, archive: bytes, files_hash: str) -> bool:
    """Stores ``archive`` under ``files_hash``. Returns ``False`` if it was already stored."""
    init = (
        request_json(
            client,
            "POST",
            _PATH,
            {"files_hash": files_hash, "size_bytes": len(archive)},
        )
        or {}
    )
    if init.get("present"):
        return False
    upload_id = init.get("upload_id") or ""
    try:
        if init.get("upload_url"):
            _put(init["upload_url"], archive, "the build context")
        elif upload_id:
            part_size = int(init.get("part_size") or 0) or DEFAULT_PART_SIZE
            _put_parts(client, upload_id, archive, part_size)
        else:
            raise SandboxError("the API response did not include an upload URL")
        if upload_id:
            request_json(
                client,
                "POST",
                _PATH + "/commit",
                {"upload_id": upload_id, "files_hash": files_hash},
            )
    except BaseException:
        if upload_id:
            _abort(client, upload_id)
        raise
    return True


def _put_parts(client: Any, upload_id: str, archive: bytes, part_size: int) -> None:
    count = max(1, -(-len(archive) // part_size))
    numbers = list(range(1, count + 1))
    urls: Dict[int, str] = {}
    for start in range(0, count, _PART_URL_BATCH):
        batch: List[int] = numbers[start : start + _PART_URL_BATCH]
        res = (
            request_json(
                client,
                "POST",
                _PATH + "/part-upload-urls",
                {"upload_id": upload_id, "part_numbers": batch},
            )
            or {}
        )
        for item in res.get("part_urls") or []:
            urls[int(item.get("part_number") or 0)] = item.get("upload_url") or ""
    for n in numbers:
        url = urls.get(n)
        if not url:
            raise SandboxError("the API did not return an upload URL for part %d" % n)
        _put(url, archive[(n - 1) * part_size : n * part_size], "part %d" % n)


def _put(url: str, data: bytes, what: str) -> None:
    for attempt in range(_PUT_ATTEMPTS):
        try:
            response = requests.put(
                url,
                data=data,
                headers={"Content-Type": "application/octet-stream"},
                timeout=_STORAGE_TIMEOUT,
                auth=_NoAuth(),
            )
        except _STORAGE_ERRORS as err:
            failure = SandboxError(
                "could not send %s to storage: %s"
                % (what, " ".join(str(err).split())[:200])
            )
        else:
            status = response.status_code
            response.close()
            if 200 <= status < 300:
                return
            failure = SandboxError(
                "storage refused %s (HTTP %d)" % (what, status), status=status
            )
            if status < 500 and status != 429:
                raise failure
        if attempt + 1 >= _PUT_ATTEMPTS:
            raise failure
        time.sleep(2**attempt)


def _abort(client: Any, upload_id: str) -> None:
    try:
        request_json(client, "POST", _PATH + "/abort", {"upload_id": upload_id})
    except Exception as err:  # pylint: disable=broad-except
        _LOG.debug("could not abort build context upload: %s", err)
