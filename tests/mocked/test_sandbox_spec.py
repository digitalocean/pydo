# pylint: disable=missing-function-docstring,redefined-outer-name
"""Mocked tests for the Agent Sandbox spec helpers (``pydo.sandbox``)."""

import json

import pytest
import responses

from pydo.sandbox import (
    Agent,
    AuthError,
    AuthenticationError,
    Bash,
    BuildError,
    CommandTimeoutError,
    ConflictError,
    Email,
    Image,
    NotSupportedError,
    Permissions,
    Sandbox,
    SandboxError,
    SandboxTimeoutError,
    Secret,
    Slack,
    StateError,
    UnsupportedError,
)
from pydo.sandbox._agent import manifest_from_agent, trigger_body
from pydo.sandbox._spec import (
    egress_to_internet_access,
    egress_to_manifest,
    resolve_image,
    secrets_to_env,
)

API = "https://sandbox.test"
CONN = {"token": "test-token", "api_url": API}
TEMPLATES = API + "/v2/sandboxes/templates"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DIGITALOCEAN_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)


@pytest.fixture
def rsps():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


def tpl(status="TEMPLATE_STATUS_READY"):
    return {"template_id": "t-1", "name": "acme/tools", "status": status}


# -- errors ---------------------------------------------------------------


def test_the_spec_names_are_the_same_classes():
    assert AuthError is AuthenticationError
    assert StateError is ConflictError
    assert CommandTimeoutError is SandboxTimeoutError
    assert NotSupportedError is UnsupportedError
    assert issubclass(UnsupportedError, SandboxError)
    err = BuildError("failed", log="step 3 failed")
    assert (str(err), err.log) == ("failed", "step 3 failed")
    assert BuildError("failed").log is None


# -- permissions ----------------------------------------------------------


def test_permissions_go_out_as_allow_then_ask_then_deny():
    rules = Permissions(
        default="ask",
        deny=[Bash("rm -rf *")],
        ask=["web.fetch"],
        allow=[
            Bash("git *"),
            "file.read",
            {"tool": "file.write", "match": {"path": "/tmp/*"}},
        ],
    ).to_manifest()
    assert rules["default"] == "ask"
    assert [(r["tool"], r["action"]) for r in rules["rules"]] == [
        ("bash", "allow"),
        ("file.read", "allow"),
        ("file.write", "allow"),
        ("web.fetch", "ask"),
        ("bash", "deny"),
    ]
    assert rules["rules"][0]["match"] == {"command": "git *"}
    assert Permissions().to_manifest() == {}


def test_permissions_reject_bad_input():
    with pytest.raises(SandboxError, match="default"):
        Permissions(default="maybe")
    with pytest.raises(SandboxError, match="pattern"):
        Bash(" ")
    with pytest.raises(SandboxError, match="tool name"):
        Permissions(allow=[""]).to_manifest()
    with pytest.raises(SandboxError, match="tool name"):
        Permissions(deny=[{"match": {}}]).to_manifest()


def test_a_manifest_block_passes_through_as_permissions():
    manifest = manifest_from_agent(
        Agent("opencode", permissions={"default": "allow"}), "x"
    )
    assert manifest["permissions"] == {"default": "allow"}


def test_an_agent_can_be_a_mapping():
    manifest = manifest_from_agent({"harness": "codex", "model": "m"}, "x")
    assert manifest == {"harness": "codex", "env": {"HARNESS_INFERENCE_MODEL": "m"}}
    with pytest.raises(SandboxError, match="unsupported agent option"):
        manifest_from_agent({"harness": "codex", "size": "big"}, "x")
    with pytest.raises(SandboxError, match="must be an Agent"):
        manifest_from_agent("opencode", "x")


# -- secrets and egress ---------------------------------------------------


def test_secrets_become_plain_values_and_host_bound_ones_are_refused():
    assert secrets_to_env({"A": "1", "B": Secret("2")}, "x") == {"A": "1", "B": "2"}
    with pytest.raises(UnsupportedError, match="bound to hosts"):
        secrets_to_env({"A": Secret("1", hosts=["api.com"])}, "x")
    with pytest.raises(UnsupportedError, match="bound to hosts"):
        secrets_to_env({"A": Secret("1", url="https://api.com")}, "x")
    with pytest.raises(SandboxError, match="string or a Secret"):
        secrets_to_env({"A": 1}, "x")
    with pytest.raises(SandboxError, match="value"):
        Secret("")


def test_egress_forms_for_an_agent():
    assert egress_to_manifest(["a.com"], "x") == ["a.com"]
    assert egress_to_manifest([], "x") == []
    assert egress_to_manifest("none", "x") == "none"
    assert egress_to_manifest("unrestricted", "x") == "unrestricted"
    assert egress_to_manifest(
        {"allow_hosts": ["a.com"], "allow_ips": ["10.0.0.1"]}, "x"
    ) == {"allow_hosts": ["a.com"], "allow_ips": ["10.0.0.1"]}
    assert egress_to_manifest({"allow": ["a.com"]}, "x") == {"allow_hosts": ["a.com"]}
    for bad in ("sometimes", {}, {"allow": ["a"], "allow_hosts": ["b"]}, [""], 3):
        with pytest.raises(SandboxError, match="egress"):
            egress_to_manifest(bad, "x")


def test_a_bare_sandbox_egress_is_all_or_nothing():
    assert egress_to_internet_access("none", "x") is False
    assert egress_to_internet_access([], "x") is False
    assert egress_to_internet_access("unrestricted", "x") is True
    for bad in (["a.com"], {"allow_hosts": ["a.com"]}):
        with pytest.raises(UnsupportedError, match="Create it with an agent"):
            egress_to_internet_access(bad, "x")


# -- trigger outputs ------------------------------------------------------


def test_outputs_become_trigger_output_blocks():
    def body(output):
        return trigger_body("n", "p", "* * * * *", None, None, output, manifest="m")

    assert body(Email("me@example.com"))["output"] == {
        "mode": "email",
        "email": "me@example.com",
    }
    assert body(Slack("https://hooks"))["output"] == {
        "mode": "slack",
        "slack": {"webhook_url": "https://hooks"},
    }
    assert body(None)["output"] == {"mode": "none"}
    with pytest.raises(SandboxError, match="Email"):
        body("me@example.com")
    with pytest.raises(SandboxError, match="address"):
        Email(" ")
    with pytest.raises(SandboxError, match="webhook URL"):
        Slack("")


# -- images ---------------------------------------------------------------


def test_coding_and_named_images_resolve_and_the_rest_are_unsupported():
    assert resolve_image(None, None, "x") is None
    assert resolve_image(Image.coding(), None, "x") is None
    assert resolve_image(None, "coding", "x") is None
    assert resolve_image("acme/tools", None, "x") == "acme/tools"
    assert resolve_image(Image.named("acme/tools"), None, "x") == "acme/tools"
    for image in (
        Image.browser(),
        Image.interpreter(),
        Image.app_builder(),
        Image.desktop(),
        Image.ubuntu("24.04"),
        Image.from_dockerfile("./Dockerfile"),
        Image.from_registry("r.io/a/b@sha256:1"),
        Image.coding().apt_install("ffmpeg"),
        Image.coding().pip_install("numpy").run("echo hi").with_harness("opencode"),
    ):
        with pytest.raises(UnsupportedError):
            resolve_image(image, None, "x")
    with pytest.raises(UnsupportedError, match="registry image has to be built"):
        resolve_image(Image.from_registry("r.io/a/b:1"), None, "x")
    with pytest.raises(UnsupportedError, match="apt-install ffmpeg"):
        Image.coding().apt_install("ffmpeg").resolve("x")


def test_image_input_is_checked():
    with pytest.raises(SandboxError, match="not both"):
        resolve_image("a", "coding", "x")
    with pytest.raises(SandboxError, match="unknown environment"):
        resolve_image(None, "toaster", "x")
    with pytest.raises(SandboxError, match="non-empty"):
        resolve_image(" ", None, "x")
    with pytest.raises(SandboxError, match="reference"):
        Image.from_registry("")
    with pytest.raises(SandboxError, match="name"):
        Image.named("")
    with pytest.raises(SandboxError, match="argument"):
        Image.coding().apt_install()
    assert Image.coding().apt_install("a", "b").steps == ("apt-install a b",)


def test_a_registry_image_builds_into_a_named_template(rsps):
    rsps.add(
        responses.POST,
        TEMPLATES,
        json={"template": tpl("TEMPLATE_STATUS_PENDING")},
        status=201,
    )
    rsps.add(responses.GET, TEMPLATES + "/t-1", json={"template": tpl()})
    template = Image.from_registry("r.io/a/b@sha256:1").build(
        "acme/tools", base_template="coding-base", poll_interval=0.01, **CONN
    )
    assert template.status == "TEMPLATE_STATUS_READY"
    assert json.loads(rsps.calls[0].request.body) == {
        "name": "acme/tools",
        "base_template": "coding-base",
        "source_oci_ref": "r.io/a/b@sha256:1",
    }
    rsps.add(
        responses.POST,
        API + "/v2/sandboxes",
        json={"sandbox": {"sandbox_id": "sb"}},
        status=201,
    )
    Sandbox.create(image=Image.named(template.name), **CONN)
    assert json.loads(rsps.calls[-1].request.body)["template"] == "acme/tools"


def test_a_failed_image_build_raises_with_its_log(rsps):
    rsps.add(
        responses.POST,
        TEMPLATES,
        json={"template": tpl("TEMPLATE_STATUS_PENDING")},
        status=201,
    )
    rsps.add(
        responses.GET,
        TEMPLATES + "/t-1",
        json={"template": tpl("TEMPLATE_STATUS_FAILED")},
    )
    rsps.add(
        responses.GET,
        TEMPLATES + "/t-1/builds",
        json={
            "builds": [
                {
                    "build_id": "b",
                    "template_id": "t-1",
                    "status": "TEMPLATE_BUILD_STATUS_FAILED",
                    "error": "no such image",
                }
            ]
        },
    )
    with pytest.raises(BuildError, match="no such image") as err:
        Image.from_registry("r.io/a/b:1").build("acme/tools", **CONN)
    assert err.value.log == "no such image"


def test_only_a_plain_registry_image_can_build(rsps):
    for image in (
        Image.coding(),
        Image.named("a"),
        Image.ubuntu("24.04"),
        Image.from_registry("r.io/a/b:1").apt_install("x"),
    ):
        with pytest.raises(UnsupportedError, match="from_registry"):
            image.build("n", **CONN)
    assert not rsps.calls


def test_image_list_is_the_templates_list(rsps):
    rsps.add(responses.GET, TEMPLATES, json={"templates": [tpl()]})
    assert [t.name for t in Image.list(**CONN)] == ["acme/tools"]


# -- exec_stream ----------------------------------------------------------


def lines(*results):
    return "".join(json.dumps({"result": r}) + "\n" for r in results)


@pytest.fixture
def sandbox(rsps):
    rsps.add(
        responses.POST,
        API + "/v2/sandboxes",
        json={"sandbox": {"sandbox_id": "sb-1", "state": "SANDBOX_STATE_RUNNING"}},
        status=201,
    )
    return Sandbox.create(**CONN)


def test_exec_stream_yields_chunks_then_the_result(sandbox, rsps):
    rsps.add(
        responses.POST,
        API + "/v2/sandboxes/sb-1/exec",
        content_type="application/json",
        body=lines(
            {"stdout": "SGVs"},
            {"stderr": "b29wcwo="},
            {"stdout": "bG8K"},
            {"exit": {"exit_code": 3, "duration_ms": "5"}},
        ),
    )
    stream = sandbox.exec_stream(
        "echo hello", cwd="/work", env={"A": "1"}, timeout="2m"
    )
    assert stream.result is None
    chunks = [(c.stream, c.text) for c in stream]
    assert chunks == [("stdout", "Hel"), ("stderr", "oops\n"), ("stdout", "lo\n")]
    assert (stream.result.exit_code, stream.result.stdout, stream.result.stderr) == (
        3,
        "Hello\n",
        "oops\n",
    )
    body = json.loads(rsps.calls[-1].request.body)
    assert body["argv"] == ["bash", "-lc", "echo hello"]
    assert (body["workdir"], body["env_vars"], body["timeout_seconds"]) == (
        "/work",
        {"A": "1"},
        "120",
    )
    with pytest.raises(SandboxError, match="already read"):
        list(stream)


def test_exec_stream_wait_and_check(sandbox, rsps):
    rsps.add(
        responses.POST,
        API + "/v2/sandboxes/sb-1/exec",
        content_type="application/json",
        body=lines({"exit": {"exit_code": 2}}),
    )
    assert sandbox.exec_stream("false").wait().exit_code == 2
    from pydo.sandbox import CommandError  # pylint: disable=import-outside-toplevel

    stream = sandbox.exec_stream("false", check=True)
    with pytest.raises(CommandError) as err:
        list(stream)
    assert err.value.result.exit_code == 2 and stream.result.exit_code == 2


def test_exec_stream_that_ends_early_is_an_error(sandbox, rsps):
    rsps.add(
        responses.POST,
        API + "/v2/sandboxes/sb-1/exec",
        content_type="application/json",
        body=lines({"stdout": "SGVs"}),
    )
    with pytest.raises(SandboxError, match="before the process exited"):
        list(sandbox.exec_stream("x"))
