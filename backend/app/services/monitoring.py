"""The monitoring pages' numbers, read from Prometheus.

Every server runs node exporter (and, with a GPU, DCGM exporter; with
containers, cAdvisor); every vLLM server exposes /metrics. A Prometheus
scrapes them all, and this module asks it - a handful of PromQL queries per
page, answered over its HTTP API. Nothing here is stored.

Exporters on the same machine are matched by host: an instance label
`10.20.0.31:9100` (node exporter) and `10.20.0.31:9400` (DCGM) are the same
server. A query that fails, or returns nothing, leaves that number empty
rather than failing the page.
"""
from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.logging import get_logger

settings = get_settings()
log = get_logger(__name__)

RANGES = {"15m": 900, "1h": 3600, "6h": 6 * 3600, "24h": 24 * 3600, "7d": 7 * 86400,
          "30d": 30 * 86400}
POINTS = 60

DEFAULT_MODELS = [
    {"key": "ocr_model", "job": "ocr", "kind": "vllm"},
    {"key": "language_model", "job": "struct", "kind": "vllm"},
    {"key": "embedding_model", "job": "embedding", "kind": "vllm"},
    {"key": "detector_model", "job": "detector", "kind": "service"},
]

NET_DEVICES = 'device!~"lo|veth.*|docker.*|br-.*|virbr.*|cali.*|flannel.*|cni.*"'
FS_FILTER = 'fstype!~"tmpfs|overlay|squashfs|devtmpfs|nsfs|autofs"'


class PrometheusUnavailable(RuntimeError):
    pass


def configured() -> bool:
    return bool(settings.prometheus_url.strip())


# ─── Client ──────────────────────────────────────────────────────────────────
@dataclass
class Prom:
    base: str
    timeout: float

    def _get(self, path: str, params: dict) -> list:
        try:
            response = httpx.get(f"{self.base.rstrip('/')}/api/v1/{path}", params=params,
                                 timeout=self.timeout)
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PrometheusUnavailable(f"{type(exc).__name__}: {exc}") from exc
        if body.get("status") != "success":
            raise PrometheusUnavailable(body.get("error") or f"HTTP {response.status_code}")
        return body.get("data", {}).get("result", [])

    def query(self, expr: str) -> list[tuple[dict, float]]:
        out = []
        for item in self._get("query", {"query": expr}):
            value = _number(item.get("value", [None, None])[1])
            out.append((item.get("metric", {}), value))
        return out

    def query_range(self, expr: str, start: float, end: float,
                    step: float) -> list[tuple[dict, list[tuple[float, float | None]]]]:
        out = []
        for item in self._get("query_range", {"query": expr, "start": start, "end": end,
                                               "step": max(1, int(step))}):
            out.append((item.get("metric", {}),
                        [(float(t), _number(v)) for t, v in item.get("values", [])]))
        return out


def client() -> Prom:
    return Prom(settings.prometheus_url, float(settings.prometheus_timeout_seconds))


def _number(raw: Any) -> float | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(value) or math.isinf(value) else value


def _host(instance: str | None) -> str:
    return re.sub(r":\d+$", "", instance or "")


def _host_matcher(host: str) -> str:
    return f'instance=~"{re.escape(host)}(:[0-9]+)?"'


class Reader:
    """One page's worth of queries. Each `scalar`/`series` call swallows its
    own failure, so one exporter that is missing costs its numbers only."""

    def __init__(self, prom: Prom, range_key: str):
        self.prom = prom
        self.span = RANGES.get(range_key, RANGES["1h"])
        self.end = time.time()
        self.start = self.end - self.span
        self.step = self.span / POINTS
        self.errors: list[str] = []

    def vector(self, expr: str) -> list[tuple[dict, float | None]]:
        try:
            return self.prom.query(expr)
        except PrometheusUnavailable as exc:
            self.errors.append(str(exc))
            return []

    def scalar(self, expr: str) -> float | None:
        values = [v for _, v in self.vector(expr) if v is not None]
        return values[0] if values else None

    def matrix(self, expr: str) -> list[tuple[dict, list[float | None]]]:
        try:
            result = self.prom.query_range(expr, self.start, self.end, self.step)
        except PrometheusUnavailable as exc:
            self.errors.append(str(exc))
            return []
        return [(labels, [v for _, v in values]) for labels, values in result]

    def series(self, expr: str) -> list[float | None]:
        result = self.matrix(expr)
        return result[0][1] if result else []


# ─── Inventory ───────────────────────────────────────────────────────────────
def _json_setting(raw: str, name: str) -> list[dict]:
    if not raw.strip():
        return []
    try:
        value = json.loads(raw)
        return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []
    except ValueError:
        log.warning("%s is not valid JSON; ignored", name)
        return []


def servers(reader: Reader) -> list[dict]:
    listed = _json_setting(settings.monitoring_servers, "MONITORING_SERVERS")
    if listed:
        return [{"name": s.get("name") or s.get("address"), "address": s.get("address") or "",
                 "role": s.get("role") or ""} for s in listed if s.get("address")]
    found = {}
    for labels, _ in reader.vector("node_uname_info"):
        host = _host(labels.get("instance"))
        if host and host not in found:
            found[host] = {"name": labels.get("nodename") or host, "address": host, "role": ""}
    return sorted(found.values(), key=lambda s: s["name"])


def models() -> list[dict]:
    return _json_setting(settings.monitoring_models, "MONITORING_MODELS") or DEFAULT_MODELS


# ─── Servers ─────────────────────────────────────────────────────────────────
def _server_queries(host: str) -> dict[str, str]:
    m = _host_matcher(host)
    return {
        "cpu": f'100 * (1 - avg(rate(node_cpu_seconds_total{{mode="idle",{m}}}[5m])))',
        "mem_used": f"node_memory_MemTotal_bytes{{{m}}} - node_memory_MemAvailable_bytes{{{m}}}",
        "mem_total": f"node_memory_MemTotal_bytes{{{m}}}",
        "swap_used": f"node_memory_SwapTotal_bytes{{{m}}} - node_memory_SwapFree_bytes{{{m}}}",
        "swap_total": f"node_memory_SwapTotal_bytes{{{m}}}",
        "disk": (f'100 * (1 - sum(node_filesystem_avail_bytes{{{m},{FS_FILTER}}}) / '
                 f'sum(node_filesystem_size_bytes{{{m},{FS_FILTER}}}))'),
        "net": (f"8 * (sum(rate(node_network_receive_bytes_total{{{m},{NET_DEVICES}}}[5m])) + "
                f"sum(rate(node_network_transmit_bytes_total{{{m},{NET_DEVICES}}}[5m]))) / 1e6"),
        "rx": f"8 * sum(rate(node_network_receive_bytes_total{{{m},{NET_DEVICES}}}[5m])) / 1e6",
        "tx": f"8 * sum(rate(node_network_transmit_bytes_total{{{m},{NET_DEVICES}}}[5m])) / 1e6",
        "link": f"max(node_network_speed_bytes{{{m},{NET_DEVICES}}}) * 8",
        "net_errors": (f"sum(increase(node_network_receive_errs_total{{{m}}}[1h])) + "
                       f"sum(increase(node_network_transmit_errs_total{{{m}}}[1h]))"),
        "temp": f"max(node_hwmon_temp_celsius{{{m}}})",
        "load1": f"node_load1{{{m}}}", "load5": f"node_load5{{{m}}}",
        "load15": f"node_load15{{{m}}}",
        "cores": f'count(node_cpu_seconds_total{{mode="idle",{m}}})',
        "uptime": f"time() - node_boot_time_seconds{{{m}}}",
        "up": f'max(up{{{m}}})',
    }


def _gpus(reader: Reader, host: str) -> list[dict]:
    m = _host_matcher(host)
    fields = {
        "util": "DCGM_FI_DEV_GPU_UTIL", "mem_used": "DCGM_FI_DEV_FB_USED",
        "mem_free": "DCGM_FI_DEV_FB_FREE", "temp": "DCGM_FI_DEV_GPU_TEMP",
        "power": "DCGM_FI_DEV_POWER_USAGE", "sm_clock": "DCGM_FI_DEV_SM_CLOCK",
        "mem_clock": "DCGM_FI_DEV_MEM_CLOCK", "mem_copy": "DCGM_FI_DEV_MEM_COPY_UTIL",
        "pcie_tx": "DCGM_FI_PROF_PCIE_TX_BYTES", "pcie_rx": "DCGM_FI_PROF_PCIE_RX_BYTES",
        "xid": "DCGM_FI_DEV_XID_ERRORS", "ecc": "DCGM_FI_DEV_ECC_DBE_VOL_TOTAL",
    }
    gpus: dict[str, dict] = {}
    for key, metric in fields.items():
        for labels, value in reader.vector(f"{metric}{{{m}}}"):
            index = str(labels.get("gpu", "0"))
            gpu = gpus.setdefault(index, {"index": int(index) if index.isdigit() else index,
                                          "model": labels.get("modelName"),
                                          "driver": labels.get("DCGM_FI_DRIVER_VERSION")})
            gpu[key] = value
    for gpu in gpus.values():
        used, free = gpu.get("mem_used"), gpu.get("mem_free")
        # DCGM reports framebuffer memory in MiB.
        gpu["mem_total"] = (used + free) if used is not None and free is not None else None
    return [gpus[k] for k in sorted(gpus, key=lambda k: (len(k), k))]


def _health(cpu, mem_pct, disk, gpus, up) -> str:
    if up == 0:
        return "critical"
    limit = settings.monitoring_usage_warning_percent
    hot = settings.monitoring_gpu_temp_warning_c
    if any(v is not None and v >= limit for v in (cpu, mem_pct, disk)) or \
            any((g.get("temp") or 0) >= hot for g in gpus):
        return "warning"
    return "ok" if up else "unknown"


def server_card(reader: Reader, server: dict) -> dict:
    q = _server_queries(server["address"])
    value = {k: reader.scalar(expr) for k, expr in q.items()}
    gpus = _gpus(reader, server["address"])
    mem_pct = (100 * value["mem_used"] / value["mem_total"]
               if value["mem_used"] is not None and value["mem_total"] else None)
    return {
        **server,
        "up": value["up"],
        "health": _health(value["cpu"], mem_pct, value["disk"], gpus, value["up"]),
        "uptime_s": value["uptime"],
        "cpu": {"percent": value["cpu"], "temp_c": value["temp"], "cores": value["cores"],
                "load": [value["load1"], value["load5"], value["load15"]],
                "series": reader.series(q["cpu"])},
        "memory": {"used": value["mem_used"], "total": value["mem_total"], "percent": mem_pct,
                   "swap_used": value["swap_used"], "swap_total": value["swap_total"],
                   "series": reader.series(q["mem_used"])},
        "disk": {"percent": value["disk"], "series": reader.series(q["disk"]),
                 "mounts": _mounts(reader, server["address"])},
        "network": {"mbps": value["net"], "rx_mbps": value["rx"], "tx_mbps": value["tx"],
                    "link_bps": value["link"], "errors": value["net_errors"],
                    "series": reader.series(q["net"])},
        "gpus": gpus,
    }


def _mounts(reader: Reader, host: str) -> list[dict]:
    m = _host_matcher(host)
    size = {l.get("mountpoint"): v for l, v in reader.vector(
        f"node_filesystem_size_bytes{{{m},{FS_FILTER}}}")}
    avail = {l.get("mountpoint"): v for l, v in reader.vector(
        f"node_filesystem_avail_bytes{{{m},{FS_FILTER}}}")}
    return [{"mount": k, "size": size[k], "free": avail.get(k)}
            for k in sorted(size) if size[k]][:8]


def server_detail(reader: Reader, server: dict) -> dict:
    """The server's own page: the card, plus the long-form series."""
    host = server["address"]
    m = _host_matcher(host)
    card = server_card(reader, server)

    def by_label(expr: str, label: str) -> dict[str, list[float | None]]:
        return {l.get(label, "?"): v for l, v in reader.matrix(expr)}

    gpu_series = {}
    for key, metric in (("util", "DCGM_FI_DEV_GPU_UTIL"), ("mem_used", "DCGM_FI_DEV_FB_USED"),
                        ("temp", "DCGM_FI_DEV_GPU_TEMP"), ("power", "DCGM_FI_DEV_POWER_USAGE"),
                        ("mem_copy", "DCGM_FI_DEV_MEM_COPY_UTIL")):
        for index, values in by_label(f"{metric}{{{m}}}", "gpu").items():
            gpu_series.setdefault(index, {})[key] = values

    containers = []
    cpu = {l.get("name"): v for l, v in reader.vector(
        f'sum by (name) (rate(container_cpu_usage_seconds_total{{{m},name!=""}}[5m])) * 100')}
    mem = {l.get("name"): v for l, v in reader.vector(
        f'sum by (name) (container_memory_working_set_bytes{{{m},name!=""}})')}
    net = {l.get("name"): v for l, v in reader.vector(
        f'8 * sum by (name) (rate(container_network_receive_bytes_total{{{m},name!=""}}[5m]) '
        f'+ rate(container_network_transmit_bytes_total{{{m},name!=""}}[5m])) / 1e6')}
    started = {l.get("name"): v for l, v in reader.vector(
        f'max by (name) (container_start_time_seconds{{{m},name!=""}})')}
    for name in sorted(set(cpu) | set(mem)):
        containers.append({"name": name, "cpu_percent": cpu.get(name), "memory": mem.get(name),
                           "net_mbps": net.get(name),
                           "uptime_s": (time.time() - started[name]) if started.get(name)
                           else None})

    interfaces = []
    speeds = {l.get("device"): v for l, v in reader.vector(
        f"node_network_speed_bytes{{{m},{NET_DEVICES}}}")}
    states = {l.get("device"): v for l, v in reader.vector(
        f"node_network_up{{{m},{NET_DEVICES}}}")}
    rx = {l.get("device"): v for l, v in reader.vector(
        f"8 * rate(node_network_receive_bytes_total{{{m},{NET_DEVICES}}}[5m]) / 1e6")}
    tx = {l.get("device"): v for l, v in reader.vector(
        f"8 * rate(node_network_transmit_bytes_total{{{m},{NET_DEVICES}}}[5m]) / 1e6")}
    for device in sorted(set(speeds) | set(states) | set(rx)):
        interfaces.append({"device": device, "up": states.get(device),
                           "speed_bps": (speeds.get(device) or 0) * 8 or None,
                           "rx_mbps": rx.get(device), "tx_mbps": tx.get(device)})

    return {
        **card,
        "system": {
            "processes_running": reader.scalar(f"node_procs_running{{{m}}}"),
            "processes_total": reader.scalar(f"node_procs_running{{{m}}} + "
                                             f"node_procs_blocked{{{m}}}"),
            "sockets": reader.scalar(f"node_sockstat_sockets_used{{{m}}}"),
            "tcp": reader.scalar(f"node_sockstat_TCP_inuse{{{m}}}"),
            "fds": reader.scalar(f"node_filefd_allocated{{{m}}}"),
            "fds_max": reader.scalar(f"node_filefd_maximum{{{m}}}"),
            "containers": len(containers),
        },
        "cpu_modes": by_label(
            f'avg by (mode) (rate(node_cpu_seconds_total{{mode=~"user|system|iowait|steal",'
            f'{m}}}[5m])) * 100', "mode"),
        "memory_series": {
            "used": reader.series(_server_queries(host)["mem_used"]),
            "cache": reader.series(f"node_memory_Cached_bytes{{{m}}} + "
                                   f"node_memory_Buffers_bytes{{{m}}}"),
            "swap": reader.series(_server_queries(host)["swap_used"]),
        },
        "memory_cache": reader.scalar(f"node_memory_Cached_bytes{{{m}}} + "
                                      f"node_memory_Buffers_bytes{{{m}}}"),
        "disk_io": {
            "read_iops": reader.series(f"sum(rate(node_disk_reads_completed_total{{{m}}}[5m]))"),
            "write_iops": reader.series(f"sum(rate(node_disk_writes_completed_total{{{m}}}[5m]))"),
            "read_mbps": reader.series(f"sum(rate(node_disk_read_bytes_total{{{m}}}[5m])) / 1e6"),
            "write_mbps": reader.series(
                f"sum(rate(node_disk_written_bytes_total{{{m}}}[5m])) / 1e6"),
            "read_latency_ms": reader.series(
                f"1000 * sum(rate(node_disk_read_time_seconds_total{{{m}}}[5m])) / "
                f"clamp_min(sum(rate(node_disk_reads_completed_total{{{m}}}[5m])), 1)"),
            "write_latency_ms": reader.series(
                f"1000 * sum(rate(node_disk_write_time_seconds_total{{{m}}}[5m])) / "
                f"clamp_min(sum(rate(node_disk_writes_completed_total{{{m}}}[5m])), 1)"),
        },
        "network_series": {
            "rx": reader.series(_server_queries(host)["rx"]),
            "tx": reader.series(_server_queries(host)["tx"]),
        },
        "network_drops": {
            "rx_errors": reader.scalar(f"sum(increase(node_network_receive_errs_total{{{m}}}[1h]))"),
            "tx_errors": reader.scalar(
                f"sum(increase(node_network_transmit_errs_total{{{m}}}[1h]))"),
            "rx_drops": reader.scalar(f"sum(increase(node_network_receive_drop_total{{{m}}}[1h]))"),
            "tx_drops": reader.scalar(
                f"sum(increase(node_network_transmit_drop_total{{{m}}}[1h]))"),
        },
        "interfaces": interfaces,
        "gpu_series": gpu_series,
        "containers": containers,
    }


# ─── Models ──────────────────────────────────────────────────────────────────
def _job(model: dict) -> str:
    return f'job="{model.get("job", "")}"'


def model_card(reader: Reader, model: dict) -> dict:
    j = _job(model)
    quantile = ("1000 * histogram_quantile({q}, sum by (le) "
                "(rate(vllm:e2e_request_latency_seconds_bucket{{{j}}}[5m])))")
    ttft = ("1000 * histogram_quantile({q}, sum by (le) "
            "(rate(vllm:time_to_first_token_seconds_bucket{{{j}}}[5m])))")
    return {
        **model,
        "requests_per_min": reader.scalar(
            f"60 * sum(rate(vllm:e2e_request_latency_seconds_count{{{j}}}[5m]))"),
        "ttft_p95_ms": reader.scalar(ttft.format(q=0.95, j=j)),
        "tokens_per_s": reader.scalar(
            f"sum(rate(vllm:generation_tokens_total{{{j}}}[5m])) + "
            f"sum(rate(vllm:prompt_tokens_total{{{j}}}[5m]))"),
        "kv_cache": reader.scalar(f"100 * max(vllm:gpu_cache_usage_perc{{{j}}})"),
        "running": reader.scalar(f"sum(vllm:num_requests_running{{{j}}})"),
        "waiting": reader.scalar(f"sum(vllm:num_requests_waiting{{{j}}})"),
        "latency": {"p50": reader.series(quantile.format(q=0.5, j=j)),
                    "p95": reader.series(quantile.format(q=0.95, j=j))},
    }


def model_detail(reader: Reader, model: dict) -> dict:
    j = _job(model)
    card = model_card(reader, model)

    def q(name: str, quant: float) -> str:
        return (f"1000 * histogram_quantile({quant}, sum by (le) "
                f"(rate(vllm:{name}_bucket{{{j}}}[5m])))")

    def avg(name: str) -> str:
        return (f"1000 * sum(rate(vllm:{name}_sum{{{j}}}[5m])) / "
                f"clamp_min(sum(rate(vllm:{name}_count{{{j}}}[5m])), 1e-9)")

    def distribution(name: str) -> dict:
        """Per-bucket rates over time - the heatmap's cells."""
        rows = reader.matrix(f"sum by (le) (increase(vllm:{name}_bucket{{{j}}}[5m]))")
        rows = sorted(((labels.get("le"), values) for labels, values in rows),
                      key=lambda r: float("inf") if r[0] in ("+Inf", None) else float(r[0]))
        out, previous = [], None
        for le, values in rows:
            cells = [None if v is None else max(0.0, v - (previous[i] or 0 if previous else 0))
                     for i, v in enumerate(values)]
            out.append({"le": le, "values": cells})
            previous = values
        return {"buckets": out}

    window = f"[{int(reader.span)}s]"
    return {
        **card,
        "totals": {
            "requests": reader.scalar(
                f"sum(increase(vllm:e2e_request_latency_seconds_count{{{j}}}{window}))"),
            "generated_tokens": reader.scalar(
                f"sum(increase(vllm:generation_tokens_total{{{j}}}{window}))"),
            "prompt_tokens": reader.scalar(
                f"sum(increase(vllm:prompt_tokens_total{{{j}}}{window}))"),
        },
        "e2e": {"p50": reader.scalar(q("e2e_request_latency_seconds", 0.5)),
                "p95": reader.scalar(q("e2e_request_latency_seconds", 0.95)),
                "avg": reader.scalar(avg("e2e_request_latency_seconds")),
                "series": {"p50": reader.series(q("e2e_request_latency_seconds", 0.5)),
                           "p95": reader.series(q("e2e_request_latency_seconds", 0.95)),
                           "avg": reader.series(avg("e2e_request_latency_seconds"))}},
        "ttft": {"p50": reader.scalar(q("time_to_first_token_seconds", 0.5)),
                 "p95": reader.scalar(q("time_to_first_token_seconds", 0.95)),
                 "avg": reader.scalar(avg("time_to_first_token_seconds")),
                 "series": {"p50": reader.series(q("time_to_first_token_seconds", 0.5)),
                            "p95": reader.series(q("time_to_first_token_seconds", 0.95)),
                            "avg": reader.series(avg("time_to_first_token_seconds"))}},
        "tokens_series": {
            "generation": reader.series(f"sum(rate(vllm:generation_tokens_total{{{j}}}[5m]))"),
            "prompt": reader.series(f"sum(rate(vllm:prompt_tokens_total{{{j}}}[5m]))"),
        },
        "requests_series": {
            "running": reader.series(f"sum(vllm:num_requests_running{{{j}}})"),
            "waiting": reader.series(f"sum(vllm:num_requests_waiting{{{j}}})"),
        },
        "prefix_cache_hit": reader.scalar(
            f"100 * sum(rate(vllm:prefix_cache_hits_total{{{j}}}[5m])) / "
            f"clamp_min(sum(rate(vllm:prefix_cache_queries_total{{{j}}}[5m])), 1e-9)"),
        "input_lengths": distribution("request_prompt_tokens"),
        "output_lengths": distribution("request_generation_tokens"),
    }
