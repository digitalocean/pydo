# pylint: disable=missing-function-docstring,redefined-outer-name
# pylint: disable=duplicate-code,protected-access
"""Mocked tests for the fluent template builder (``pydo.sandbox``)."""

import hashlib
import io
import json
import tarfile

import pytest
import responses

from pydo.sandbox import (
    ReadyCheck,
    Sandbox,
    SandboxError,
    SandboxTimeoutError,
    Template,
    TemplateBuilder,
    wait_for_url,
)

API = "https://sandbox.test"
CONN = {"token": "test-token", "api_url": API}
TEMPLATES = API + "/v2/sandboxes/templates"
BUILD_FILES = TEMPLATES + "/build-files"
STORAGE = "https://spaces.test/put"


def tpl(status, template_id="t-1"):
    return {
        "template_id": template_id,
        "name": "fastapi-svc",
        "status": status,
        "spec": {"base_template": "coding-base"},
    }


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DIGITALOCEAN_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("DIGITALOCEAN_API_URL", raising=False)


@pytest.fixture
def rsps():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture
def context(tmp_path):
    app = tmp_path / "app"
    (app / "__pycache__").mkdir(parents=True)
    (app / "main.py").write_text("app = 1\n")
    (app / "__pycache__" / "main.cpython-312.pyc").write_bytes(b"\0")
    (app / "run.sh").write_text("#!/bin/sh\n")
    (app / "run.sh").chmod(0o755)
    (tmp_path / "secret.env").write_text("TOKEN=x\n")
    return tmp_path


def fastapi_builder(context):
    return (
        TemplateBuilder(
            file_context_path=str(context), file_ignore_patterns=["__pycache__"]
        )
        .from_python_image("3.12")
        .apt_install("curl", "git")
        .pip_install(["fastapi>=0.110", "uvicorn"])
        .run_cmd(
            ["npm config set //r/:_authToken=$NPM_TOKEN", "npm ci"],
            secrets={"NPM_TOKEN": "s3cr3t"},
        )
        .copy("./app", "/workspace/app")
        .set_envs({"GREETING": "hello world", "PORT": "8000"})
        .set_workdir("/workspace/app")
        .set_start_cmd(
            "uvicorn main:app --host 0.0.0.0 --port 8000",
            wait_for_url("http://localhost:8000/health", timeout=30),
        )
    )


def test_template_without_arguments_is_a_builder():
    assert isinstance(Template(), TemplateBuilder)
    assert isinstance(Template(file_ignore_patterns=["*.pyc"]), TemplateBuilder)


def test_to_dockerfile(context):
    assert fastapi_builder(context).to_dockerfile() == (
        "FROM python:3.12-slim\n"
        "RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y "
        "--no-install-recommends curl git\n"
        "RUN pip install --no-cache-dir 'fastapi>=0.110' uvicorn\n"
        "RUN --mount=type=secret,id=NPM_TOKEN,env=NPM_TOKEN "
        "npm config set //r/:_authToken=$NPM_TOKEN && npm ci\n"
        "COPY app /workspace/app\n"
        "ENV GREETING='hello world'\n"
        "ENV PORT=8000\n"
        "WORKDIR /workspace/app\n"
        "CMD uvicorn main:app --host 0.0.0.0 --port 8000\n"
    )


def test_secret_values_stay_out_of_the_dockerfile(context):
    builder = fastapi_builder(context)
    assert "s3cr3t" not in builder.to_dockerfile()
    assert builder.build_secrets == {"NPM_TOKEN": "s3cr3t"}


def test_copy_with_spaces_uses_json_form():
    builder = TemplateBuilder().from_image("alpine:3.20").copy("my dir", "/opt/my dir")
    assert builder.to_dockerfile().splitlines()[-1] == 'COPY ["my dir", "/opt/my dir"]'


def test_pack_context_is_reproducible_and_honours_ignores(context):
    archive, files_hash = fastapi_builder(context).pack_context()
    again, again_hash = fastapi_builder(context).pack_context()
    assert archive == again and files_hash == again_hash
    assert files_hash == hashlib.sha256(archive).hexdigest()
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        members = {m.name: m for m in tar.getmembers()}
    assert sorted(members) == ["app", "app/main.py", "app/run.sh"]
    assert members["app/run.sh"].mode == 0o755
    assert members["app/main.py"].mode == 0o644
    assert {m.mtime for m in members.values()} == {0}


def test_pack_context_without_copies_is_none():
    assert TemplateBuilder().from_python_image().run_cmd("true").pack_context() is None


def test_from_dockerfile_reads_file_and_packs_its_copy_sources(context):
    (context / "Dockerfile").write_text(
        "FROM node:20-slim\n"
        "COPY --chown=node:node app \\\n  /srv/app\n"
        "COPY --from=builder /x /y\n"
        "ADD https://example.com/f /f\n"
    )
    builder = (
        TemplateBuilder(file_context_path=str(context))
        .from_dockerfile("Dockerfile")
        .run_cmd("npm ci")
    )
    assert builder.to_dockerfile().startswith("FROM node:20-slim\n")
    assert builder.to_dockerfile().endswith("RUN npm ci\n")
    assert builder.context_paths() == ["app"]


def test_from_base_image_uses_the_coding_base_distro():
    builder = TemplateBuilder().from_base_image().apt_install("git")
    assert builder.to_dockerfile().splitlines()[0] == "FROM ubuntu:24.04"
    assert builder.base_template == "coding-base"


def test_from_template_sets_the_base_only():
    builder = TemplateBuilder().from_template("coding-builder")
    assert builder.base_template == "coding-builder"
    with pytest.raises(SandboxError, match="no image"):
        builder.to_dockerfile()


@pytest.mark.parametrize(
    "build, match",
    [
        (
            lambda: TemplateBuilder().from_image("a").from_image("b"),
            "already has an image",
        ),
        (
            lambda: TemplateBuilder().from_image("a").copy("/etc/passwd", "/x"),
            "relative",
        ),
        (lambda: TemplateBuilder().from_image("a").copy("../up", "/x"), "inside"),
        (lambda: TemplateBuilder().from_image("a").copy("app", "rel"), "absolute"),
        (lambda: TemplateBuilder().from_image("a").run_cmd("a\nb"), "single line"),
        (
            lambda: TemplateBuilder()
            .from_image("a")
            .run_cmd("x", secrets={"bad-name": "v"}),
            "secret name",
        ),
        (
            lambda: TemplateBuilder()
            .from_image("a")
            .run_cmd("x", secrets={"T": "1"})
            .run_cmd("y", secrets={"T": "2"}),
            "two different values",
        ),
        (
            lambda: TemplateBuilder().from_image("a").pip_install(),
            "at least one package",
        ),
        (
            lambda: TemplateBuilder().from_image("a").set_envs({"1BAD": "v"}),
            "invalid variable",
        ),
        (lambda: wait_for_url("localhost:8000"), "http"),
    ],
)
def test_validation(build, match):
    with pytest.raises(SandboxError, match=match):
        build()


def test_copy_source_must_exist(tmp_path):
    builder = (
        TemplateBuilder(file_context_path=str(tmp_path))
        .from_image("a")
        .copy("missing", "/x")
    )
    with pytest.raises(SandboxError, match="not found"):
        builder.pack_context()


def add_create_and_poll(rsps):
    rsps.add(
        responses.POST,
        TEMPLATES,
        json={"template": tpl("TEMPLATE_STATUS_PENDING")},
        status=201,
    )
    rsps.add(
        responses.GET,
        TEMPLATES + "/t-1",
        json={"template": tpl("TEMPLATE_STATUS_BUILDING")},
    )
    rsps.add(
        responses.GET,
        TEMPLATES + "/t-1",
        json={"template": tpl("TEMPLATE_STATUS_READY")},
    )


def calls_to(rsps, url, method="POST"):
    return [
        c for c in rsps.calls if c.request.url == url and c.request.method == method
    ]


def test_build_uploads_context_creates_and_waits(rsps, context):
    builder = fastapi_builder(context)
    archive, files_hash = builder.pack_context()
    rsps.add(
        responses.POST,
        BUILD_FILES,
        json={
            "present": False,
            "upload_url": STORAGE,
            "upload_id": "up-1",
            "part_size": "8388608",
        },
    )
    rsps.add(responses.PUT, STORAGE, status=200)
    rsps.add(responses.POST, BUILD_FILES + "/commit", json={"files_hash": files_hash})
    add_create_and_poll(rsps)

    logs = []
    template = Template.build(
        builder, "fastapi-svc", on_build_logs=logs.append, poll_interval=0, **CONN
    )

    assert json.loads(calls_to(rsps, BUILD_FILES)[0].request.body) == {
        "files_hash": files_hash,
        "size_bytes": len(archive),
    }
    put = calls_to(rsps, STORAGE, "PUT")[0].request
    assert put.body == archive and "Authorization" not in put.headers
    assert json.loads(calls_to(rsps, BUILD_FILES + "/commit")[0].request.body) == {
        "upload_id": "up-1",
        "files_hash": files_hash,
    }
    assert json.loads(calls_to(rsps, TEMPLATES)[0].request.body) == {
        "name": "fastapi-svc",
        "base_template": "coding-base",
        "dockerfile": builder.to_dockerfile(),
        "files_hash": files_hash,
        "build_secrets": {"NPM_TOKEN": "s3cr3t"},
    }
    assert template.status == "TEMPLATE_STATUS_READY"
    assert template.ready_check == ReadyCheck("http://localhost:8000/health", 30.0)
    assert logs[-1] == "template t-1: TEMPLATE_STATUS_READY"
    assert not any("s3cr3t" in line for line in logs)


def test_build_skips_upload_when_present(rsps, context):
    rsps.add(responses.POST, BUILD_FILES, json={"present": True})
    add_create_and_poll(rsps)
    logs = []
    Template.build(
        fastapi_builder(context),
        "fastapi-svc",
        on_build_logs=logs.append,
        poll_interval=0,
        **CONN,
    )
    assert not calls_to(rsps, STORAGE, "PUT")
    assert "build context already uploaded" in logs


def test_build_multipart_upload(rsps, context):
    builder = fastapi_builder(context)
    archive, files_hash = builder.pack_context()
    part = 1024
    count = -(-len(archive) // part)
    rsps.add(
        responses.POST, BUILD_FILES, json={"upload_id": "up-1", "part_size": str(part)}
    )
    rsps.add(
        responses.POST,
        BUILD_FILES + "/part-upload-urls",
        json={
            "part_urls": [
                {"part_number": n, "upload_url": f"{STORAGE}/{n}"}
                for n in range(1, count + 1)
            ]
        },
    )
    for n in range(1, count + 1):
        rsps.add(responses.PUT, f"{STORAGE}/{n}", status=200)
    rsps.add(responses.POST, BUILD_FILES + "/commit", json={"files_hash": files_hash})
    add_create_and_poll(rsps)

    Template.build(builder, "fastapi-svc", poll_interval=0, **CONN)

    sent = b"".join(c.request.body for c in rsps.calls if c.request.method == "PUT")
    assert sent == archive
    asked = json.loads(
        calls_to(rsps, BUILD_FILES + "/part-upload-urls")[0].request.body
    )
    assert asked == {"upload_id": "up-1", "part_numbers": list(range(1, count + 1))}


def test_build_aborts_a_failed_upload(rsps, context):
    rsps.add(
        responses.POST, BUILD_FILES, json={"upload_url": STORAGE, "upload_id": "up-1"}
    )
    rsps.add(responses.PUT, STORAGE, status=400)
    rsps.add(responses.POST, BUILD_FILES + "/abort", json={"aborted": True})
    with pytest.raises(SandboxError, match="storage refused"):
        Template.build(fastapi_builder(context), "fastapi-svc", **CONN)
    assert json.loads(calls_to(rsps, BUILD_FILES + "/abort")[0].request.body) == {
        "upload_id": "up-1"
    }
    assert not calls_to(rsps, TEMPLATES)


def test_build_raises_the_build_error(rsps):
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
                    "build_id": "b-1",
                    "template_id": "t-1",
                    "status": "TEMPLATE_BUILD_STATUS_FAILED",
                    "error": "RUN pip install: exit 1",
                }
            ]
        },
    )
    logs = []
    builder = TemplateBuilder().from_python_image().pip_install("nope")
    with pytest.raises(SandboxError, match="RUN pip install: exit 1"):
        Template.build(
            builder, "fastapi-svc", on_build_logs=logs.append, poll_interval=0, **CONN
        )
    assert "exit 1" in logs[-1]
    body = json.loads(calls_to(rsps, TEMPLATES)[0].request.body)
    assert "files_hash" not in body and "build_secrets" not in body


def test_record_build_still_fetches_a_build(rsps):
    rsps.add(
        responses.GET,
        TEMPLATES + "/t-1",
        json={"template": tpl("TEMPLATE_STATUS_READY")},
    )
    rsps.add(
        responses.GET,
        TEMPLATES + "/t-1/builds/b-1",
        json={
            "build": {
                "build_id": "b-1",
                "template_id": "t-1",
                "status": "TEMPLATE_BUILD_STATUS_SUCCEEDED",
            }
        },
    )
    template = Template.get("t-1", **CONN)
    assert template.build("b-1").build_id == "b-1"
    with pytest.raises(TypeError):
        template.build("b-1", on_build_logs=print)


SANDBOX = {
    "sandbox_id": "sb-1",
    "template": "fastapi-svc",
    "state": "SANDBOX_STATE_RUNNING",
    "size_slug": "mars-2vcpu-4gb",
}


def built_template(rsps):
    rsps.add(
        responses.GET,
        TEMPLATES + "/t-1",
        json={"template": tpl("TEMPLATE_STATUS_READY")},
    )
    template = Template.get("t-1", **CONN)
    template.ready_check = wait_for_url("http://localhost:8000/health", timeout=5)
    return template


def test_sandbox_create_waits_for_the_ready_check(rsps):
    template = built_template(rsps)
    rsps.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": SANDBOX}, status=201
    )
    rsps.add(
        responses.POST,
        API + "/v2/sandboxes/sb-1/commands",
        json={"pid": 1, "exit_code": 0, "stdout": "", "stderr": ""},
    )
    sandbox = Sandbox.create(template=template, **CONN)
    assert sandbox.sandbox_id == "sb-1"
    assert (
        json.loads(calls_to(rsps, API + "/v2/sandboxes")[0].request.body)["template"]
        == "fastapi-svc"
    )
    probe = json.loads(rsps.calls[-1].request.body)
    assert (
        probe["args"][0] == "-lc" and "http://localhost:8000/health" in probe["args"][1]
    )


def test_sandbox_create_deletes_a_sandbox_that_never_gets_ready(rsps):
    template = built_template(rsps)
    rsps.add(
        responses.POST, API + "/v2/sandboxes", json={"sandbox": SANDBOX}, status=201
    )
    rsps.add(
        responses.POST,
        API + "/v2/sandboxes/sb-1/commands",
        json={"pid": 1, "exit_code": 1, "stdout": "", "stderr": ""},
    )
    rsps.add(responses.DELETE, API + "/v2/sandboxes/sb-1", status=204)
    with pytest.raises(SandboxTimeoutError, match="did not answer"):
        Sandbox.create(template=template, **CONN)
    assert calls_to(rsps, API + "/v2/sandboxes/sb-1", "DELETE")
