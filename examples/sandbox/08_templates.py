"""List your templates; optionally build one from a container image.

    python examples/sandbox/08_templates.py
    TEMPLATE_IMAGE=registry.example.com/team/image:tag python examples/sandbox/08_templates.py

You should see your custom templates (the built-in `coding-base` is not listed).
With TEMPLATE_IMAGE set, the script builds a template, runs one command in a
sandbox made from it, then gets the template, lists its builds, reads one build,
starts a second build with `update`, and deletes the sandbox and the template.
The builds take a few minutes. This SDK has no `Image` helpers (`Image.coding()`,
`Image.named(...)`): a template is built from a plain OCI reference.

Needs DIGITALOCEAN_ACCESS_TOKEN. Set DIGITALOCEAN_API_URL to use another API address.
"""

import os
import time

from pydo import Sandbox
from pydo.sandbox import Template

# 1. List your custom templates.
templates = list(Template.list())
print(f"{len(templates)} custom template(s)")
for t in templates:
    print(" ", t.template_id, t.name, t.status)

# 2. Building needs an image, so stop here if TEMPLATE_IMAGE is not set.
image = os.environ.get("TEMPLATE_IMAGE")
if not image:
    print(
        "\nTo build a template, set TEMPLATE_IMAGE=<registry/repository:tag> and run again."
    )
else:
    # 3. Start a build from the image.
    template = Template.create(name=f"example-{int(time.time())}", source_oci_ref=image)
    try:
        print("\nbuilding", template.template_id, template.status)
        # 4. Wait for the build. It can take a few minutes.
        template.wait_until_ready()
        print("ready   :", template.status)
        # 5. Run a sandbox from the new template.
        with Sandbox.create(template=template.name) as sbx:
            print("from it :", sbx.exec("echo built from my image").stdout.strip())

        # 6. Get the template again by id, then look at its builds.
        same = Template.get(template.template_id)
        print("get     :", same.name, same.status, same.info.base_template)
        same.close()
        builds = list(template.builds())
        print("builds  :", len(builds))
        for b in builds:
            one = template.build(b.build_id)  # one build: status, error, image
            print("  build :", one.build_id, one.status, one.error or "no error")

        # 7. update starts a new build (here: the same image again).
        template.update(source_oci_ref=image)
        print("update  :", template.status)
        template.wait_until_ready()
        print("rebuilt :", template.status, "builds now", len(list(template.builds())))
    finally:
        # 8. Always delete the template.
        print("template deleted:", template.delete())
        template.close()
