"""Catch the typed errors of the SDK.

    python examples/sandbox/09_errors.py

You should see three API errors caught by type (not found, invalid request,
authentication) with status, code and request id (the request id may be None),
a name check done by the SDK itself, then the base class `SandboxError`.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

from pydo import Sandbox
from pydo.sandbox import (
    AuthenticationError,
    InvalidRequestError,
    NotFoundError,
    SandboxError,
)

# 1. Not found (404): no such sandbox.
try:
    Sandbox.get("00000000-0000-0000-0000-000000000000")
except NotFoundError as err:
    print("not found:", type(err).__name__, "status", err.status, "code", err.code)
    print("   message   :", err.message)
    print("   request_id:", err.request_id)

# 2. Invalid request (422): "no-such-size" is not a size.
try:
    Sandbox.create(size="no-such-size")
except InvalidRequestError as err:
    print("invalid:", type(err).__name__, "status", err.status, "code", err.code)
    print("   message   :", err.message)
    print("   request_id:", err.request_id)

# 3. Some checks run in the SDK before any request is sent. A bad snapshot
#    name ("Bad Name") raises a plain SandboxError with status 0.
with Sandbox.create() as sbx:
    try:
        sbx.create_snapshot(name="Bad Name")
    except SandboxError as err:
        print("bad name:", type(err).__name__, "status", err.status, "code", err.code)
        print("   message   :", err.message)
        print("   request_id:", err.request_id)

# 4. Authentication (401): pass a wrong token to this one call only.
try:
    Sandbox.get("00000000-0000-0000-0000-000000000000", token="not-a-real-token")
except AuthenticationError as err:
    print("auth:", type(err).__name__, "status", err.status, "code", err.code)
    print("   message   :", err.message)
    print("   request_id:", err.request_id)

# 5. SandboxError is the base class of every error above.
try:
    Sandbox.get("00000000-0000-0000-0000-000000000000")
except SandboxError as err:
    print("base class   :", type(err).__name__, "is a SandboxError, status", err.status)
