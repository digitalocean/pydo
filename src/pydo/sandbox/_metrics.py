# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""Assemble E2B-shaped sandbox metrics from Insights PromQL."""

from __future__ import annotations

import json
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

from ._transport import call
from .errors import SandboxError

# Insights cell GetMetrics queries. Guest hostmetrics for this fleet live in mem1.
DEFAULT_INSIGHTS_REGION = "mem1"

# Preview sandbox hosts (and other non-Insights edges) answer HTML for
# /v2/insights/*; the generated client then fails with a bare JSON decode error.
INSIGHTS_UNAVAILABLE = (
    "host metrics require the Insights API on https://api.digitalocean.com "
    "(token scopes insights:read or monitoring:read); "
    "this API URL returned a non-JSON Insights response"
)

_METRICS = (
    ("cpu_count", "do.mars.system.cpu.logical.count"),
    ("cpu_util", "do.mars.system.cpu.utilization"),
    ("mem_usage", "do.mars.system.memory.usage"),
    ("mem_util", "do.mars.system.memory.utilization"),
    ("fs_usage", "do.mars.system.filesystem.usage"),
)


@dataclass
class Metric:
    """One E2B-shaped sandbox metrics sample."""

    timestamp_unix: int
    timestamp: datetime
    cpu_count: int
    cpu_used_pct: float
    mem_used: int
    mem_total: int
    mem_cache: int
    disk_used: int
    disk_total: int


def get_metrics(
    client: Any,
    sandbox_id: str,
    *,
    start: datetime,
    end: datetime,
    step: Optional[float] = None,
) -> List[Metric]:
    if start is None or end is None:
        raise SandboxError("Sandbox.get_metrics: `start` and `end` are required")
    if end <= start:
        raise SandboxError("Sandbox.get_metrics: `end` must be after `start`")
    if not sandbox_id:
        raise SandboxError("Sandbox.get_metrics: sandbox id is required")

    step_s = 30 if step is None else max(1, int(round(step)))
    start_s = str(int(start.timestamp()))
    end_s = str(int(end.timestamp()))

    def one(key_name: Tuple[str, str]) -> Tuple[str, Any]:
        key, name = key_name
        query = '{__name__="%s",sandbox_id="%s"}' % (name, sandbox_id)
        try:
            # Through call() so HTML gateway pages become typed SandboxError
            # instead of a bare JSONDecodeError from the generated client.
            body = call(
                client.insights.get_prom_query_range,
                DEFAULT_INSIGHTS_REGION,
                query=query,
                start=start_s,
                end=end_s,
                step="%ds" % step_s,
            )
        except SandboxError as err:
            raise _insights_error(err) from err
        except (ValueError, TypeError, json.JSONDecodeError) as err:
            raise SandboxError(INSIGHTS_UNAVAILABLE) from err
        return key, body

    results: Dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=len(_METRICS)) as pool:
        for key, body in pool.map(one, _METRICS):
            results[key] = body
    return assemble(results)


def _insights_error(err: SandboxError) -> SandboxError:
    """Rewrites a non-JSON Insights answer into a concrete next-step message."""
    text = str(err).lower()
    if (
        "text/html" in text
        or "non-json" in text
        or "unexpected" in text
        or ("json" in text and "decode" in text)
    ):
        return SandboxError(
            INSIGHTS_UNAVAILABLE,
            status=err.status,
            code=err.code,
            request_id=err.request_id,
            retry_after=err.retry_after,
        )
    return err


def assemble(results: Mapping[str, Any]) -> List[Metric]:
    by_ts: Dict[int, Dict[str, Any]] = {}

    def ensure(ts: int) -> Dict[str, Any]:
        m = by_ts.get(ts)
        if m is None:
            m = {
                "timestamp_unix": ts,
                "timestamp": datetime.fromtimestamp(ts, tz=timezone.utc),
                "cpu_count": 0,
                "cpu_used_pct": 0.0,
                "mem_used": 0,
                "mem_total": 0,
                "mem_cache": 0,
                "disk_used": 0,
                "disk_total": 0,
            }
            by_ts[ts] = m
        return m

    for _metric, ts, value in _samples(results.get("cpu_count")):
        m = ensure(ts)
        if not m["cpu_count"]:
            m["cpu_count"] = int(round(value))

    cpu: Dict[int, Dict[str, float]] = {}
    for metric, ts, value in _samples(results.get("cpu_util")):
        acc = cpu.setdefault(
            ts,
            {
                "idle_sum": 0.0,
                "idle_n": 0.0,
                "all_sum": 0.0,
                "all_n": 0.0,
                "has_state": 0.0,
            },
        )
        state = _label(metric, "system_state", "state")
        if state:
            acc["has_state"] = 1.0
            if state == "idle":
                acc["idle_sum"] += value
                acc["idle_n"] += 1.0
        acc["all_sum"] += value
        acc["all_n"] += 1.0
    for ts, acc in cpu.items():
        m = ensure(ts)
        if acc["has_state"] and acc["idle_n"] > 0:
            m["cpu_used_pct"] = _clamp((1.0 - acc["idle_sum"] / acc["idle_n"]) * 100.0)
        elif acc["all_n"] > 0:
            m["cpu_used_pct"] = _clamp((acc["all_sum"] / acc["all_n"]) * 100.0)

    mem: Dict[int, Dict[str, float]] = {}
    for metric, ts, value in _samples(results.get("mem_usage")):
        acc = mem.setdefault(
            ts, {"used": 0.0, "cached": 0.0, "total": 0.0, "has_state": 0.0, "any": 0.0}
        )
        state = _label(metric, "system_state", "state")
        if state:
            acc["has_state"] = 1.0
            acc["total"] += value
            if state == "used":
                acc["used"] = value
            elif state in ("cached", "buff_cache", "slab_reclaimable"):
                acc["cached"] += value
        else:
            acc["any"] = value
    mem_util: Dict[int, float] = {}
    for metric, ts, value in _samples(results.get("mem_util")):
        state = _label(metric, "system_state", "state")
        if state in ("", "used"):
            mem_util[ts] = value
    for ts, acc in mem.items():
        m = ensure(ts)
        if acc["has_state"]:
            m["mem_used"] = int(round(acc["used"]))
            m["mem_cache"] = int(round(acc["cached"]))
            m["mem_total"] = int(round(acc["total"]))
        else:
            m["mem_used"] = int(round(acc["any"]))
            util = mem_util.get(ts)
            if util and util > 0:
                m["mem_total"] = int(round(acc["any"] / util))

    root_disk: Dict[int, Dict[str, float]] = {}
    other_disk: Dict[int, Dict[str, float]] = {}
    for metric, ts, value in _samples(results.get("fs_usage")):
        mount = _label(metric, "filesystem_mountpoint", "mountpoint")
        state = _label(metric, "system_state", "state")
        dest = root_disk if mount in ("/", "") else other_disk
        acc = dest.setdefault(ts, {"used": 0.0, "free": 0.0})
        if state == "used":
            acc["used"] = value
        elif state == "free":
            acc["free"] = value
        elif not state and not acc["used"]:
            acc["used"] = value

    def apply_disk(src: Mapping[int, Mapping[str, float]]) -> None:
        for ts, acc in src.items():
            m = ensure(ts)
            if m["disk_used"] or m["disk_total"]:
                continue
            m["disk_used"] = int(round(acc["used"]))
            total = acc["used"] + acc["free"]
            if total > 0:
                m["disk_total"] = int(round(total))

    apply_disk(root_disk)
    apply_disk(other_disk)

    out = [Metric(**by_ts[ts]) for ts in sorted(by_ts)]
    return out


def _samples(body: Any):
    data = (body or {}).get("data") or {}
    for series in data.get("result") or []:
        metric = series.get("metric") or {}
        for pair in series.get("values") or []:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                continue
            try:
                ts = int(round(float(pair[0])))
                value = float(pair[1])
            except (TypeError, ValueError):
                continue
            if math.isnan(value) or math.isinf(value):
                continue
            yield metric, ts, value


def _label(metric: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = metric.get(key)
        if value:
            return str(value)
    return ""


def _clamp(value: float) -> float:
    return max(0.0, min(100.0, value))
