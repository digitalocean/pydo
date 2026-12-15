"""The small web app examples/sandbox/27_fluent_template.py copies into its template."""

import os

from fastapi import FastAPI

app = FastAPI()


@app.get("/health")
def health():
    return {"ok": True, "greeting": os.environ.get("GREETING", "")}
