"""Define a template in code, build it once, and boot sandboxes with the app already running.

    python examples/sandbox/27_fluent_template.py

The builder compiles to a Dockerfile. `fluent_app/` next to this script is packed
into the build context and uploaded, unless the same bytes are already stored.
The server builds the Dockerfile with BuildKit and rebases the result onto
`coding-base`. `on_build_logs` prints upload, create and status lines. The build
takes a few minutes.

Sandboxes from the template start the app with its start command.
`Sandbox.create` returns once `http://localhost:8000/health` answers inside the
sandbox.

Optional:
  ACME_PYPI_URL    a private index URL. Adds a `pip install acme-sdk` step that
                   reads it as a BuildKit secret, so it is never written into the
                   image or the Dockerfile.
  DB_URL           passed to the sandbox as the DATABASE_URL secret.
  SOURCE_OCI_REF   also import a prebuilt registry image as template `python-data`.
  TEMPLATE_NAME    defaults to fastapi-svc.
  KEEP_TEMPLATE=1  keep the templates afterwards.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API
address (such as a local sandbox-api).
"""

import os

from pydo import Sandbox
from pydo.sandbox import Template, wait_for_url

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = os.environ.get("TEMPLATE_NAME", "fastapi-svc")
ready = wait_for_url("http://localhost:8000/health")

# 1. Define the base image, packages, files and config, plus the process to
#    start. Other starting points: from_base_image(), from_image(ref),
#    from_template(name), from_dockerfile(path).
template = (
    Template(file_context_path=HERE, file_ignore_patterns=[".git", "node_modules"])
    .from_python_image("3.12")
    .apt_install("git", "curl")
    .pip_install("fastapi==0.115.0", "uvicorn")
)
if os.environ.get("ACME_PYPI_URL"):
    template.run_cmd(
        "pip install acme-sdk",
        secrets={"PIP_INDEX_URL": os.environ["ACME_PYPI_URL"]},
    )
template = (
    template.copy("./fluent_app", "/workspace/app")  # changes often, so last
    .set_workdir("/workspace/app")
    .set_start_cmd("uvicorn main:app --port 8000", ready)
)
print(template.to_dockerfile())

# 2. Build once (in CI or a script).
built = Template.build(template, NAME, on_build_logs=print)
imported = None
try:
    # 3. Boot sandboxes by name. The template object (template=built) carries the
    #    ready check too; with a name, pass it as ready_check.
    secrets = {"DATABASE_URL": os.environ["DB_URL"]} if os.environ.get("DB_URL") else {}
    with Sandbox.create(template=NAME, secrets=secrets, ready_check=ready) as sbx:
        print("health:", sbx.exec("curl -fsS http://localhost:8000/health").stdout)

    # 4. Or import a prebuilt registry image instead of building one.
    if os.environ.get("SOURCE_OCI_REF"):
        imported = Template.create(
            name="python-data", source_oci_ref=os.environ["SOURCE_OCI_REF"]
        )
        print("imported:", imported.name, imported.status)
finally:
    if os.environ.get("KEEP_TEMPLATE") != "1":
        print("template deleted:", built.delete())
        if imported is not None:
            print("imported template deleted:", imported.delete())
    built.close()
    if imported is not None:
        imported.close()
