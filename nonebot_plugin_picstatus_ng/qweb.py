from __future__ import annotations

import asyncio
import re
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx

from .commands import StatusRequest
from .config import config

VALID_STATES = {"online", "degraded", "offline", "unknown"}
SAFE_METRICS = {
    "app_name",
    "app_version",
    "connected",
    "good",
    "http_status",
    "messages_received",
    "messages_sent",
    "online",
    "protocol_version",
    "remaining_days",
    "runtime_name",
    "runtime_version",
    "state",
    "uptime_seconds",
    "yes",
}
SAFE_METADATA = SAFE_METRICS | {
    "platform",
    "distribution",
    "device_model",
    "service_type",
    "capabilities",
}
DISPLAY_POLICY_ITEMS = {
    "summary_napcat",
    "summary_received",
    "summary_sent",
    "summary_nodes",
    "summary_updated",
    "overview_runtime",
    "overview_connections",
    "topology",
    "resources",
    "probe_history",
    "incidents",
    "notifications",
}
HISTORY_CACHE_TTL = 60.0
_URL_RE = re.compile(r"https?://[^\s<>'\"]+", re.IGNORECASE)
_IPV4_RE = re.compile(
    r"(?<![\d.])(?:25[0-5]|2[0-4]\d|1?\d?\d)"
    r"(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}(?::\d{1,5})?(?![\d.])"
)
_CONTAINER_ID_RE = re.compile(r"(?<![0-9a-f])[0-9a-f]{12,64}(?![0-9a-f])", re.IGNORECASE)


class QWebUnavailable(RuntimeError):
    pass


class QWebPolicyDenied(QWebUnavailable):
    pass


class SelectorError(ValueError):
    pass


@dataclass(slots=True)
class _CacheEntry:
    data: Any
    stored_at: float
    fetched_at: str


@dataclass(slots=True)
class FetchResult:
    data: Any
    stale: bool
    fetched_at: str
    cached: bool = False

    @property
    def freshness(self) -> str:
        if self.stale:
            return "stale"
        return "cache" if self.cached else "live"


def _text(value: Any, fallback: str = "", limit: int = 240) -> str:
    return (str(value).strip() if value is not None else fallback)[:limit]


def _safe_message(value: Any, limit: int = 400) -> str:
    text = _text(value, limit=limit)
    text = _URL_RE.sub("[endpoint]", text)
    text = _IPV4_RE.sub("[address]", text)
    return _CONTAINER_ID_RE.sub("[container-id]", text)


def _safe_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _safe_message(value, 240)
    if isinstance(value, list):
        return [_safe_value(item) for item in value[:32] if not isinstance(item, dict)]
    return None


def _state(value: Any) -> str:
    current = _text(value, "unknown", 20).lower()
    return current if current in VALID_STATES else "unknown"


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _integer(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _first_present(value: dict[str, Any], *keys: str) -> Any:
    return next((value[key] for key in keys if value.get(key) is not None), None)


def _public_role(value: dict[str, Any]) -> bool:
    return _text(value.get("visibility_role"), "public", 30) == "public"


def _safe_metrics(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return {key: _safe_value(value[key]) for key in SAFE_METRICS if key in value}


def _safe_metadata(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return {key: _safe_value(value[key]) for key in SAFE_METADATA if key in value}


def _normalize_probe(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not value.get("id"):
        return None
    return {
        "id": _text(value.get("id"), limit=180),
        "name": _text(value.get("name"), "未命名探针", 160),
        "type": _text(value.get("type") or value.get("probe_type"), "unknown", 80),
        "role": _text(value.get("role"), "optional", 30),
        "observer_role": _text(value.get("observer_role"), "primary", 30),
        "direction": _text(value.get("direction"), "local", 30),
        "status": _state(value.get("status") or value.get("current_status")),
        "latency_ms": _integer(_first_present(value, "latency_ms", "current_latency_ms")),
        "message": _safe_message(value.get("message") or value.get("current_message")),
        "last_sample_at": value.get("last_sample_at"),
        "interval_seconds": _integer(
            _first_present(value, "interval_seconds", "check_interval_seconds")
        ),
        "metrics": _safe_metrics(value.get("metrics")),
    }


def _normalize_node(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not value.get("id") or not _public_role(value):
        return None
    probes = [
        probe
        for item in value.get("probes") or []
        if (probe := _normalize_probe(item)) is not None
    ]
    attributes = []
    for item in value.get("attributes") or []:
        if not isinstance(item, dict) or item.get("sensitive"):
            continue
        if _text(item.get("visibility"), "public", 30) != "public":
            continue
        attributes.append({
            "label": _text(item.get("label"), limit=100),
            "category": _text(item.get("category"), limit=80),
            "value": _safe_value(item.get("value")),
        })
    return {
        "id": _text(value.get("id"), limit=180),
        "name": _text(value.get("name"), "未命名节点", 160),
        "kind": _text(value.get("kind"), "service", 60),
        "location_id": value.get("location_id"),
        "group_id": value.get("group_id"),
        "parent_id": value.get("parent_id"),
        "status": _state(value.get("status")),
        "description": _text(value.get("description"), limit=1000),
        "platform": _text(value.get("platform"), limit=160),
        "metadata": _safe_metadata(value.get("metadata")),
        "importance": max(0, min(100, _integer(value.get("importance")) or 0)),
        "show_in_summary": bool(value.get("show_in_summary")),
        "layout": {
            key: _number((value.get("layout") or {}).get(key))
            for key in ("x", "y")
            if _number((value.get("layout") or {}).get(key)) is not None
        } if isinstance(value.get("layout"), dict) else {},
        "probes": probes,
        "attributes": attributes,
    }


def _normalize_edge(value: Any, visible_nodes: set[str] | None = None) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not value.get("id") or not _public_role(value):
        return None
    if _text(value.get("display_mode"), "auto", 30) in {"hidden", "focus"}:
        return None
    source = _text(value.get("source") or value.get("source_node_id"), limit=180)
    target = _text(value.get("target") or value.get("target_node_id"), limit=180)
    if not source or not target or (visible_nodes is not None and not {source, target} <= visible_nodes):
        return None
    probes = [
        probe
        for item in value.get("probes") or []
        if (probe := _normalize_probe(item)) is not None
    ]
    return {
        "id": _text(value.get("id"), limit=180),
        "source": source,
        "target": target,
        "relation": _text(value.get("relation"), "link", 80),
        "purpose": _text(value.get("purpose"), limit=80),
        "direction": _text(value.get("direction"), "directed", 30),
        "bidirectional": bool(value.get("bidirectional")) or value.get("direction") == "bidirectional",
        "impact_policy": _text(value.get("impact_policy"), "inherit", 40),
        "description": _text(value.get("description"), limit=1000),
        "status": _state(value.get("status")),
        "latency_ms": _integer(value.get("latency_ms")),
        "active": bool(value.get("active")),
        "structural": bool(value.get("structural")),
        "probes": probes,
    }


def normalize_graph(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise QWebUnavailable("QWeb 拓扑响应格式无效")
    schema_version = _integer(payload.get("schema_version"))
    if schema_version is None or schema_version < 3:
        raise QWebUnavailable("QWeb 拓扑接口版本过旧")
    nodes = [
        node
        for item in payload.get("nodes") or []
        if (node := _normalize_node(item)) is not None
    ]
    node_ids = {item["id"] for item in nodes}
    edges = [
        edge
        for item in payload.get("edges") or []
        if (edge := _normalize_edge(item, node_ids)) is not None
    ]
    groups = []
    for item in payload.get("groups") or []:
        if not isinstance(item, dict) or not item.get("id") or not _public_role(item):
            continue
        groups.append({
            "id": _text(item.get("id"), limit=180),
            "key": _text(item.get("key"), limit=120),
            "name": _text(item.get("name"), "未分组", 120),
            "description": _text(item.get("description"), limit=400),
        })
    statuses = [item["status"] for item in nodes]
    summary_source = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    overall = "unknown"
    known = [item for item in statuses if item != "unknown"]
    if known:
        overall = "offline" if "offline" in known else "degraded" if "degraded" in known else "online"
    policy = payload.get("display_policy") if isinstance(payload.get("display_policy"), dict) else {}
    raw_policy_items = policy.get("items") if isinstance(policy.get("items"), dict) else {}
    group_ids = {item["id"] for item in groups}
    if any(item.get("group_id") not in group_ids for item in nodes):
        groups.append({
            "id": "__ungrouped__",
            "key": "ungrouped",
            "name": "未分组",
            "description": "没有公开分组的运行节点",
        })
        for item in nodes:
            if item.get("group_id") not in group_ids:
                item["group_id"] = "__ungrouped__"
    return {
        "schema_version": schema_version,
        "graph_version": _integer(payload.get("graph_version")) or 0,
        "data_version": _integer(payload.get("data_version")) or 0,
        "generated_at": payload.get("generated_at"),
        "summary": {
            "status": overall,
            "nodes": len(nodes),
            "online": statuses.count("online"),
            "degraded": statuses.count("degraded"),
            "offline": statuses.count("offline"),
            "unknown": statuses.count("unknown"),
            "open_incidents": max(0, _integer(summary_source.get("open_incidents")) or 0),
        },
        "groups": groups,
        "nodes": nodes,
        "edges": edges,
        "display_policy": {
            "viewer_role": _text(policy.get("viewer_role"), "public", 30),
            "items": {
                key: raw_policy_items.get(key) is True
                for key in DISPLAY_POLICY_ITEMS
            },
        },
    }


def normalize_legacy_status(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise QWebUnavailable("QWeb 兼容状态响应格式无效")
    groups = []
    for raw_group in payload.get("groups") or []:
        if not isinstance(raw_group, dict):
            continue
        instances = []
        for item in [*(raw_group.get("targets") or []), *(raw_group.get("agents") or [])]:
            if isinstance(item, dict):
                instances.append({
                    "name": _text(item.get("name"), "未命名服务", 120),
                    "status": _state(item.get("status")),
                    "latency_ms": _integer(item.get("latency_ms")),
                })
        total = max(_integer(raw_group.get("total_instances")) or 0, len(instances))
        online = min(total, max(0, _integer(raw_group.get("online_instances")) or 0))
        groups.append({
            "name": _text(raw_group.get("name"), "未分组", 120),
            "online": online,
            "total": total,
            "configured_total": max(0, _integer(raw_group.get("configured_expected_instances")) or 0),
            "instances": instances,
        })
    snapshot = payload.get("snapshot")
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    system = snapshot.get("system")
    system = system if isinstance(system, dict) else {}
    storages = []
    for item in system.get("disks") or []:
        if not isinstance(item, dict) or item.get("kind") != "smb":
            continue
        storages.append({
            "name": _text(item.get("label") or item.get("name"), "SMB 存储", 120),
            "available": bool(item.get("available")),
            "percent": _number(item.get("percent")),
            "used": _integer(item.get("used")),
            "total": _integer(item.get("total")),
            "error": _text(item.get("error"), limit=160),
        })
    return {"groups": groups, "storages": storages}


def _normalize_incidents(
    payload: Any,
    *,
    strict: bool = False,
) -> list[dict[str, Any]]:
    if strict and not isinstance(payload, list):
        raise QWebUnavailable("QWeb 事故响应格式无效")
    result = []
    for item in payload if isinstance(payload, list) else []:
        if not isinstance(item, dict):
            continue
        result.append({
            "id": _text(item.get("id"), limit=180),
            "probe_id": _text(item.get("probe_id"), limit=180),
            "owner_type": _text(item.get("owner_type"), limit=30),
            "owner_id": _text(item.get("owner_id"), limit=180),
            "status": _text(item.get("status"), limit=30),
            "severity": _text(item.get("severity"), limit=30),
            "started_at": item.get("started_at"),
            "ended_at": item.get("ended_at"),
            "message": _safe_message(item.get("message"), 500),
        })
    return result


def _normalize_history(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise QWebUnavailable("QWeb 历史响应格式无效")
    probes = []
    for item in payload.get("probes") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        probes.append({
            "id": _text(item.get("id"), limit=180),
            "name": _text(item.get("name"), "未命名探针", 160),
            "type": _text(item.get("type"), "unknown", 80),
            "role": _text(item.get("role"), "optional", 30),
            "observer_role": _text(item.get("observer_role"), "primary", 30),
            "owner_type": _text(item.get("owner_type"), limit=30),
            "owner_id": _text(item.get("owner_id"), limit=180),
            "history_metrics": [
                {
                    "key": _text(metric.get("key"), limit=80),
                    "label": _text(metric.get("label"), limit=120),
                    "kind": _text(metric.get("kind"), limit=40),
                    "group": _text(metric.get("group"), limit=40),
                }
                for metric in item.get("history_metrics") or []
                if isinstance(metric, dict) and metric.get("key") in {"messages_received", "messages_sent"}
            ],
            "logic_history": bool(item.get("logic_history")),
        })
    probe_ids = {item["id"] for item in probes}
    series = []
    for item in payload.get("series") or []:
        if not isinstance(item, dict) or _text(item.get("probe_id"), limit=180) not in probe_ids:
            continue
        metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
        series.append({
            "probe_id": _text(item.get("probe_id"), limit=180),
            "at": item.get("at"),
            "status": _state(item.get("status")),
            "latency_ms": _integer(item.get("latency_ms")),
            "logic_value": item.get("logic_value") if isinstance(item.get("logic_value"), bool) else None,
            "metrics": {
                key: max(0, _integer(metrics.get(key)) or 0)
                for key in ("messages_received", "messages_sent")
                if metrics.get(key) is not None
            },
            "sample_count": max(0, _integer(item.get("sample_count")) or 0),
        })
    daily = []
    for item in payload.get("daily_summaries") or []:
        if not isinstance(item, dict) or _text(item.get("probe_id"), limit=180) not in probe_ids:
            continue
        daily.append({
            "probe_id": _text(item.get("probe_id"), limit=180),
            "day": item.get("day"),
            "uptime_percent": _number(item.get("uptime_percent")),
            "degraded_percent": _number(item.get("degraded_percent")),
            "incident_count": max(0, _integer(item.get("incident_count")) or 0),
            "latency_p50_ms": _integer(item.get("latency_p50_ms")),
            "latency_p95_ms": _integer(item.get("latency_p95_ms")),
        })
    return {
        "range": _text(payload.get("range"), "24h", 10),
        "bucket_seconds": _integer(payload.get("bucket_seconds")),
        "probes": probes,
        "series": series,
        "daily_summaries": daily,
        "incidents": _normalize_incidents(payload.get("incidents")),
    }


def _normalize_system(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        value = {}
    memory = value.get("memory") if isinstance(value.get("memory"), dict) else {}
    swap = value.get("swap") if isinstance(value.get("swap"), dict) else {}
    disks = []
    for item in value.get("disks") or []:
        if isinstance(item, dict):
            disks.append({
                "name": _text(item.get("label") or item.get("name"), "磁盘", 120),
                "available": bool(item.get("available", not item.get("error"))),
                "percent": _number(item.get("percent")),
                "used": _integer(item.get("used")),
                "total": _integer(item.get("total")),
                "error": _safe_message(item.get("error") or item.get("exception"), 160),
            })
    def rates(items: Any, keys: tuple[str, str]) -> list[dict[str, Any]]:
        return [
            {
                "name": _text(item.get("name"), "接口", 100),
                keys[0]: _number(item.get(keys[0])) or 0,
                keys[1]: _number(item.get(keys[1])) or 0,
            }
            for item in items or [] if isinstance(item, dict)
        ]
    return {
        "cpu_percent": _number(value.get("cpu_percent")),
        "cpu_per_core": [_number(item) for item in value.get("cpu_per_core") or []],
        "cpu_brand": _text(value.get("cpu_brand"), limit=200),
        "memory": {"percent": _number(memory.get("percent")), "used": _integer(memory.get("used")), "total": _integer(memory.get("total"))},
        "swap": {"percent": _number(swap.get("percent")), "used": _integer(swap.get("used")), "total": _integer(swap.get("total"))},
        "disks": disks,
        "disk_io": rates(value.get("disk_io"), ("read", "write")),
        "network_io": rates(value.get("network_io"), ("recv", "sent")),
        "disk_read_bps": _number(value.get("disk_read_bps")),
        "disk_write_bps": _number(value.get("disk_write_bps")),
        "system_name": _text(value.get("system_name"), limit=200),
        "kernel_version": _text(value.get("kernel_version"), limit=160),
        "system_uptime_seconds": _number(value.get("system_uptime_seconds")),
    }


def _normalize_current(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise QWebUnavailable("QWeb 资源响应格式无效")
    snapshot = payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {}
    hosts = []
    for item in payload.get("hosts") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        host_snapshot = item.get("snapshot") if isinstance(item.get("snapshot"), dict) else {}
        hosts.append({
            "id": _text(item.get("id"), limit=180),
            "probe_id": _text(item.get("probe_id"), limit=180),
            "name": _text(item.get("name"), "未命名宿主", 160),
            "status": _state(item.get("status")),
            "checked_at": item.get("checked_at"),
            "system": _normalize_system(host_snapshot.get("system")),
        })
    policy = payload.get("display_policy") if isinstance(payload.get("display_policy"), dict) else {}
    raw_policy_items = policy.get("items") if isinstance(policy.get("items"), dict) else {}
    return {
        "system": _normalize_system(snapshot.get("system")),
        "hosts": hosts,
        "display_policy": {
            "viewer_role": _text(policy.get("viewer_role"), "public", 30),
            "items": {
                key: raw_policy_items.get(key) is True
                for key in DISPLAY_POLICY_ITEMS
            },
        },
    }


def _normalize_resource_history(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise QWebUnavailable("QWeb 资源历史响应格式无效")
    allowed = (
        "cpu_percent", "memory_percent", "memory_used_bytes", "memory_total_bytes",
        "swap_percent", "network_recv_bps", "network_sent_bps",
        "disk_read_bps", "disk_write_bps",
    )
    series = []
    for item in payload.get("series") or []:
        if not isinstance(item, dict):
            continue
        row = {"at": item.get("at"), **{key: _number(item.get(key)) for key in allowed}}
        row["cpu_per_core"] = [_number(value) for value in item.get("cpu_per_core") or []]
        row["disk_devices"] = [
            {
                "name": _text(device.get("name"), "磁盘", 100),
                "read": _number(device.get("read")) or 0,
                "write": _number(device.get("write")) or 0,
            }
            for device in item.get("disk_devices") or [] if isinstance(device, dict)
        ]
        series.append(row)
    return {
        "range": _text(payload.get("range"), "24h", 10),
        "source": _text(payload.get("source"), limit=30),
        "series": series,
        "summary": {
            _text(key, limit=80): _number(value)
            for key, value in (payload.get("summary") or {}).items()
        } if isinstance(payload.get("summary"), dict) else {},
    }


def _normalize_messages(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise QWebUnavailable("QWeb 消息历史响应格式无效")
    labels = [_text(item, limit=80) for item in payload.get("labels") or []]
    aggregate = payload.get("aggregate") if isinstance(payload.get("aggregate"), dict) else {}
    agents = []
    for item in payload.get("agents") or []:
        if not isinstance(item, dict):
            continue
        agents.append({
            "id": _text(item.get("id"), limit=180),
            "name": _text(item.get("name"), "运行实例", 160),
            "agent_type": _text(item.get("agent_type"), limit=40),
            "received": [_integer(value) for value in item.get("received") or []],
            "sent": [_integer(value) for value in item.get("sent") or []],
            "latest_received": _integer(item.get("latest_received")),
            "latest_sent": _integer(item.get("latest_sent")),
            "latest_at": item.get("latest_at"),
        })
    def positive_delta(items: list[dict[str, Any]], key: str) -> int | None:
        total = 0
        found = False
        for agent in items:
            previous = None
            for value in agent[key]:
                current = _integer(value)
                if current is None:
                    continue
                if previous is not None:
                    total += max(0, current - previous)
                    found = True
                previous = current
        return total if found else None

    raw_summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    return {
        "range": _text(payload.get("range"), "24h", 10),
        "labels": labels,
        "aggregate": {
            "received": [_integer(value) for value in aggregate.get("received") or []],
            "sent": [_integer(value) for value in aggregate.get("sent") or []],
        },
        "agents": agents,
        "summary": {
            "received": _integer(raw_summary.get("received")),
            "sent": _integer(raw_summary.get("sent")),
            "agents": max(0, _integer(raw_summary.get("agents")) or 0),
            "delta_received": positive_delta(agents, "received"),
            "delta_sent": positive_delta(agents, "sent"),
        },
    }


def _normalize_owner_detail(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise QWebUnavailable("QWeb 运行对象详情响应格式无效")
    return {
        "probes": [
            probe
            for item in payload.get("probes") or []
            if (probe := _normalize_probe(item)) is not None
        ],
        "related_probes": [
            probe
            for item in payload.get("related_probes") or []
            if (probe := _normalize_probe(item)) is not None
        ],
        "related_edges": [
            edge
            for item in payload.get("related_edges") or []
            if (edge := _normalize_edge(item)) is not None
        ],
        "incidents": _normalize_incidents(payload.get("incidents"))[:8],
    }


def _recent_incidents(*collections: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    anonymous = 0
    for collection in collections:
        for item in collection:
            key = item.get("id")
            if not key:
                anonymous += 1
                key = f"anonymous:{anonymous}"
            unique.setdefault(key, item)
    return sorted(
        unique.values(),
        key=lambda item: _text(item.get("started_at")),
        reverse=True,
    )[:limit]


def _policy_allows(graph: dict[str, Any], key: str) -> bool:
    return graph.get("display_policy", {}).get("items", {}).get(key, True) is not False


def _candidate_text(rows: list[dict[str, Any]], label: str) -> str:
    candidates = "\n".join(f"- {row.get('name') or row.get('relation')} · {row.get('id')}" for row in rows[:8])
    return f"{label}不唯一，请使用更完整的名称或 ID：\n{candidates}"


def _select_named(rows: list[dict[str, Any]], selector: str, label: str) -> dict[str, Any]:
    needle = selector.strip().casefold()
    exact_id = [row for row in rows if needle == _text(row.get("id")).casefold()]
    if len(exact_id) == 1:
        return exact_id[0]
    exact_name = [row for row in rows if needle == _text(row.get("name")).casefold()]
    if len(exact_name) == 1:
        return exact_name[0]
    partial = [row for row in rows if needle and needle in _text(row.get("name")).casefold()]
    matches = exact_id or exact_name or partial
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise SelectorError(_candidate_text(matches, label))
    raise SelectorError(f"未找到{label}：{selector}")


def _select_edge(graph: dict[str, Any], request: StatusRequest) -> dict[str, Any]:
    edges = graph["edges"]
    if not request.peer_selector:
        exact = [row for row in edges if _text(row.get("id")).casefold() == request.selector.casefold()]
        if len(exact) == 1:
            return exact[0]
        raise SelectorError(f"未找到链路 ID：{request.selector}；也可以使用“源节点 -> 目标节点”。")
    source = _select_named(graph["nodes"], request.selector, "源节点")
    target = _select_named(graph["nodes"], request.peer_selector, "目标节点")
    matches = [
        row
        for row in edges
        if (
            row["source"] == source["id"]
            and row["target"] == target["id"]
        ) or (
            row.get("bidirectional")
            and row["source"] == target["id"]
            and row["target"] == source["id"]
        )
    ]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise SelectorError(_candidate_text(matches, "链路"))
    raise SelectorError(f"{source['name']} 与 {target['name']} 之间没有公开链路。")


def _filter_graph_group(graph: dict[str, Any], selector: str) -> dict[str, Any]:
    group = _select_named(graph["groups"], selector, "拓扑分组")
    selected = {row["id"] for row in graph["nodes"] if row.get("group_id") == group["id"]}
    result = dict(graph)
    result["nodes"] = [row for row in graph["nodes"] if row["id"] in selected]
    result["edges"] = [row for row in graph["edges"] if {row["source"], row["target"]} <= selected]
    result["groups"] = [group]
    statuses = [row["status"] for row in result["nodes"]]
    result["summary"] = {
        **graph["summary"],
        "nodes": len(statuses),
        **{state: statuses.count(state) for state in VALID_STATES},
    }
    result["selected_group"] = group
    return result


class QWebClient:
    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self._cache: dict[str, _CacheEntry] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    @property
    def api_url(self) -> str | None:
        if config.ps_qweb_api_url:
            return str(config.ps_qweb_api_url).rstrip("/")
        if not config.ps_qweb_status_url:
            return None
        value = str(config.ps_qweb_status_url).rstrip("/")
        for suffix in ("/public/status", "/public/runtime/snapshot"):
            if value.endswith(suffix):
                return value[: -len(suffix)]
        return value

    @property
    def legacy_url(self) -> str | None:
        if config.ps_qweb_status_url:
            return str(config.ps_qweb_status_url)
        return f"{self.api_url}/public/status" if self.api_url else None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            headers = {}
            if config.ps_qweb_status_token:
                headers["Authorization"] = f"Bearer {config.ps_qweb_status_token.get_secret_value()}"
            self._client = httpx.AsyncClient(
                timeout=config.ps_qweb_status_timeout,
                follow_redirects=True,
                trust_env=False,
                proxy=config.ps_qweb_proxy,
                headers=headers,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def clear(self) -> None:
        self._cache.clear()

    async def _fetch(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        ttl: float | None = None,
        absolute: bool = False,
        normalizer: Callable[[Any], Any] | None = None,
    ) -> FetchResult:
        base = self.api_url
        if not absolute and not base:
            raise QWebUnavailable("未配置 QWeb API 地址")
        url = path if absolute else f"{base}/{path.lstrip('/')}"
        normalizer_name = (
            f"{normalizer.__module__}.{normalizer.__qualname__}"
            if normalizer is not None
            else "raw"
        )
        key = f"{url}?{sorted((params or {}).items())}#{normalizer_name}"
        ttl = config.ps_qweb_cache_ttl if ttl is None else ttl
        now = time.monotonic()
        cached = self._cache.get(key)
        if cached and now - cached.stored_at <= ttl:
            return FetchResult(cached.data, False, cached.fetched_at, cached=True)
        async with self._locks[key]:
            now = time.monotonic()
            cached = self._cache.get(key)
            if cached and now - cached.stored_at <= ttl:
                return FetchResult(cached.data, False, cached.fetched_at, cached=True)
            try:
                response = await self._http().get(url, params=params)
                response.raise_for_status()
                raw_data = response.json()
                data = normalizer(raw_data) if normalizer else raw_data
            except (
                httpx.HTTPError,
                QWebUnavailable,
                AttributeError,
                TypeError,
                ValueError,
            ) as exc:
                if cached and now - cached.stored_at <= config.ps_qweb_stale_ttl:
                    return FetchResult(cached.data, True, cached.fetched_at, cached=True)
                if isinstance(exc, httpx.TimeoutException):
                    message = "QWeb 请求超时"
                elif isinstance(exc, httpx.HTTPStatusError):
                    message = f"QWeb 返回 HTTP {exc.response.status_code}"
                elif isinstance(exc, QWebUnavailable):
                    message = str(exc)
                else:
                    message = f"QWeb 请求失败：{exc.__class__.__name__}"
                raise QWebUnavailable(message) from exc
            fetched_at = datetime.now(timezone.utc).isoformat()
            self._cache[key] = _CacheEntry(data, time.monotonic(), fetched_at)
            return FetchResult(data, False, fetched_at)

    async def graph(self, mode: str) -> FetchResult:
        return await self._fetch(
            "public/runtime/snapshot",
            params={"mode": mode},
            normalizer=normalize_graph,
        )

    async def legacy(self) -> FetchResult:
        if not self.legacy_url:
            raise QWebUnavailable("未配置 QWeb 状态地址")
        return await self._fetch(
            self.legacy_url,
            absolute=True,
            normalizer=normalize_legacy_status,
        )

    async def endpoint(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        history: bool = False,
        normalizer: Callable[[Any], Any] | None = None,
    ) -> FetchResult:
        return await self._fetch(
            path,
            params=params,
            ttl=HISTORY_CACHE_TTL if history else None,
            normalizer=normalizer,
        )


qweb_client = QWebClient()


def _meta(*values: FetchResult, source: str = "qweb-v3") -> dict[str, Any]:
    freshness = "live"
    if any(item.stale for item in values):
        freshness = "stale"
    elif any(item.cached for item in values):
        freshness = "cache"
    return {
        "source": source,
        "freshness": freshness,
        "stale": freshness == "stale",
        "fetched_at": max((item.fetched_at for item in values), default=None),
    }


async def build_qweb_view(request: StatusRequest) -> dict[str, Any]:
    if request.view == "local":
        return {"kind": "local", "available": False, "meta": {"source": "local"}}
    if not qweb_client.api_url and not qweb_client.legacy_url:
        return {"kind": request.view, "available": False, "error": "未配置 QWeb API 地址", "meta": {"source": "local"}}
    try:
        if request.view == "overview":
            try:
                graph_result = await qweb_client.graph("compact")
            except QWebUnavailable:
                legacy = await qweb_client.legacy()
                return {"kind": "overview", "available": True, "legacy": legacy.data, "meta": _meta(legacy, source="qweb-legacy")}
            if not (
                _policy_allows(graph_result.data, "overview_runtime")
                or _policy_allows(graph_result.data, "summary_nodes")
            ):
                raise QWebPolicyDenied("当前公开策略不允许展示运行总览")
            return {"kind": "overview", "available": True, "graph": graph_result.data, "meta": _meta(graph_result)}
        if request.view == "topology":
            mode = "full" if request.topology_scope != "compact" else "compact"
            graph_result = await qweb_client.graph(mode)
            graph = graph_result.data
            if not _policy_allows(graph, "topology"):
                raise QWebPolicyDenied("当前公开策略不允许展示拓扑")
            if request.topology_scope not in {"compact", "all"}:
                graph = _filter_graph_group(graph, request.topology_scope)
            return {"kind": "topology", "available": True, "graph": graph, "scope": request.topology_scope, "meta": _meta(graph_result)}
        if request.view == "owner":
            graph_result = await qweb_client.graph("full")
            graph = graph_result.data
            if not _policy_allows(graph, "probe_history"):
                raise QWebPolicyDenied("当前公开策略不允许展示探针历史")
            owner = _select_named(graph["nodes"], request.selector, "节点") if request.owner_type == "node" else _select_edge(graph, request)
            owner_id = owner["id"]
            plural = "nodes" if request.owner_type == "node" else "edges"
            owner_query = {f"{request.owner_type}_id": owner_id, "include_related": "true", "current_only": "true", "range": request.range_name}
            detail_result, history_result = await asyncio.gather(
                qweb_client.endpoint(
                    f"public/runtime/{plural}/{owner_id}",
                    normalizer=_normalize_owner_detail,
                ),
                qweb_client.endpoint(
                    "public/runtime/history",
                    owner_query,
                    history=True,
                    normalizer=_normalize_history,
                ),
            )
            raw_detail = detail_result.data
            detail = dict(owner)
            detail.update(raw_detail)
            visible_ids = {item["id"] for item in graph["nodes"]}
            detail["related_edges"] = [
                edge
                for edge in detail["related_edges"]
                if {edge["source"], edge["target"]} <= visible_ids
            ]
            history = history_result.data
            node_map = {item["id"]: item["name"] for item in graph["nodes"]}
            return {
                "kind": "owner",
                "available": True,
                "owner_type": request.owner_type,
                "history_only": request.history_only,
                "detail": detail,
                "history": history,
                "incidents": _recent_incidents(
                    detail["incidents"],
                    history["incidents"],
                    limit=8,
                ),
                "node_names": node_map,
                "range": request.range_name,
                "meta": _meta(graph_result, detail_result, history_result),
            }
        if request.view == "resource":
            current_result = await qweb_client.endpoint(
                "public/status/current",
                normalizer=_normalize_current,
            )
            current = current_result.data
            if current.get("display_policy", {}).get("items", {}).get("resources", True) is False:
                raise QWebPolicyDenied("当前公开策略不允许展示系统资源")
            params: dict[str, Any] = {"range": request.range_name}
            selected = None
            system = current["system"]
            if request.selector:
                selected = _select_named(current["hosts"], request.selector, "宿主")
                system = selected["system"]
                if selected.get("probe_id"):
                    params["probe_id"] = selected["probe_id"]
                elif selected.get("id"):
                    params["host_id"] = selected["id"]
            history_result = await qweb_client.endpoint(
                "public/status/resources/history",
                params,
                history=True,
                normalizer=_normalize_resource_history,
            )
            return {
                "kind": "resource",
                "available": True,
                "host": selected or {"name": "主 Bot", "status": "online"},
                "system": system,
                "history": history_result.data,
                "range": request.range_name,
                "meta": _meta(current_result, history_result),
            }
        if request.view == "messages":
            value = await qweb_client.endpoint(
                "public/status/messages/history",
                {"range": request.range_name},
                history=True,
                normalizer=_normalize_messages,
            )
            return {"kind": "messages", "available": True, "messages": value.data, "range": request.range_name, "meta": _meta(value)}
        if request.view == "incidents":
            graph_result = await qweb_client.graph("compact")
            if not _policy_allows(graph_result.data, "incidents"):
                raise QWebPolicyDenied("当前公开策略不允许展示事故记录")
            value = await qweb_client.endpoint(
                "public/runtime/incidents",
                {"status": request.incident_status},
                history=True,
                normalizer=lambda payload: _normalize_incidents(payload, strict=True),
            )
            incidents = value.data[:20]
            node_names = {item["id"]: item["name"] for item in graph_result.data["nodes"]}
            return {"kind": "incidents", "available": True, "incidents": incidents, "incident_status": request.incident_status, "node_names": node_names, "meta": _meta(graph_result, value)}
    except QWebUnavailable as exc:
        if request.view == "overview" and not isinstance(exc, QWebPolicyDenied):
            try:
                legacy = await qweb_client.legacy()
                return {"kind": "overview", "available": True, "legacy": legacy.data, "meta": _meta(legacy, source="qweb-legacy")}
            except QWebUnavailable:
                pass
        return {"kind": request.view, "available": False, "error": str(exc), "meta": {"source": "local"}}
    return {"kind": request.view, "available": False, "error": "不支持的状态视图", "meta": {"source": "local"}}
