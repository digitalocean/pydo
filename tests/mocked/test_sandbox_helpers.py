# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
# pylint: disable=missing-function-docstring,redefined-outer-name,invalid-name,unexpected-keyword-arg,missing-class-docstring,unused-argument,too-few-public-methods,consider-using-f-string,line-too-long,import-outside-toplevel,unused-variable,protected-access,use-implicit-booleaness-not-comparison,unbalanced-tuple-unpacking
"""Unit tests for sandbox shell / CodeInterpreter helpers (no live API)."""

from pydo.sandbox import CodeInterpreter, Sandbox
from pydo.sandbox.code_interpreter import CodeResult
from pydo.sandbox.types import SandboxInfo


def test_code_interpreter_rejects_blank():
    info = SandboxInfo(
        sandbox_id="sb-1",
        template="coding-base",
        state="SANDBOX_STATE_RUNNING",
        size_slug="mars-2vcpu-4gb",
    )
    sandbox = Sandbox(client=object(), info=info)
    interpreter = CodeInterpreter(sandbox.exec)
    try:
        interpreter.run("   ")
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_code_result_dataclass():
    result = CodeResult(stdout="10\n", stderr="")
    assert result.stdout == "10\n"
    assert result.stderr == ""
