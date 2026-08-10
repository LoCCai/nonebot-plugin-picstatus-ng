from __future__ import annotations

from typing import Any

GROUP_NAMES = ("网络入口", "计算宿主", "统一存储", "QQ 网关", "Bot 应用", "数据底座")
POLICY_ITEMS = {
    "summary_napcat": True,
    "summary_received": True,
    "summary_sent": True,
    "summary_nodes": True,
    "summary_updated": True,
    "overview_runtime": True,
    "overview_connections": True,
    "topology": True,
    "resources": True,
    "probe_history": True,
    "incidents": True,
    "notifications": False,
}


def make_graph(node_count: int = 34, edge_count: int = 40) -> dict[str, Any]:
    groups = [
        {
            "id": f"group:{index + 1}",
            "key": f"group-{index + 1}",
            "name": name,
            "description": f"公开分组 {index + 1}",
        }
        for index, name in enumerate(GROUP_NAMES)
    ]
    nodes = []
    states = ("online", "online", "degraded", "unknown", "online", "offline")
    kinds = ("network", "host", "nas", "napcat", "nonebot", "service")
    for index in range(node_count):
        number = index + 1
        status = states[index % len(states)]
        probes = [] if number % 7 == 0 else [{
            "id": f"probe:{number:02d}",
            "name": f"节点 {number} 心跳",
            "type": "framework.heartbeat" if number % 3 else "http",
            "role": "required",
            "observer_role": "auxiliary" if number % 5 == 0 else "primary",
            "direction": "local",
            "status": status,
            "latency_ms": 12 + number if status == "online" else None,
            "message": (
                "GET https://10.0.0.8:8443/internal from abcdef1234567890"
                if number == 1
                else "公开采样证据"
            ),
            "last_sample_at": f"2026-08-10T0{index % 9}:20:00+00:00",
            "interval_seconds": 30,
            "metrics": {
                "messages_received": 1000 + number,
                "messages_sent": 500 + number,
                "secret": "drop-me",
            },
        }]
        nodes.append({
            "id": f"node:{number:02d}",
            "name": f"运行节点 {number:02d}",
            "kind": kinds[index % len(kinds)],
            "location_id": "location:public",
            "group_id": groups[index % len(groups)]["id"],
            "parent_id": None,
            "status": status,
            "description": (
                "带有很长名称与公开说明的七七主运行节点，用于检查卡片文字截断。"
                if number == 1
                else f"节点 {number} 的公开探针摘要"
            ),
            "platform": "Linux",
            "metadata": {
                "runtime_name": "NoneBot2",
                "runtime_version": "2.4.3",
                "dashboard_url": "https://private.invalid",
                "container_id": "abcdef1234567890",
            },
            "importance": 100 - index % 50,
            "show_in_summary": True,
            "visibility_role": "public",
            "layout": {"x": index % 6 * 180, "y": index // 6 * 130},
            "probes": probes,
            "endpoints": [{
                "url": "http://10.0.0.2:8080/internal",
                "address": "10.0.0.2",
            }],
            "dashboard_url": "https://private.invalid/dashboard",
            "attributes": [
                {
                    "label": "版本",
                    "category": "运行",
                    "value": "2.3",
                    "visibility": "public",
                    "sensitive": False,
                },
                {
                    "label": "密钥",
                    "category": "内部",
                    "value": "secret",
                    "visibility": "admin",
                    "sensitive": True,
                },
            ],
        })
    edges = []
    for index in range(edge_count):
        edges.append({
            "id": f"edge:{index + 1:02d}",
            "source": nodes[index % node_count]["id"],
            "target": nodes[(index + (1 if index < node_count else 7)) % node_count]["id"],
            "relation": ("network", "depends_on", "websocket", "storage")[index % 4],
            "purpose": "runtime",
            "direction": "bidirectional" if index % 5 == 0 else "directed",
            "impact_policy": "inherit",
            "description": "公开运行链路",
            "display_mode": "auto",
            "visibility_role": "public",
            "status": ("online", "degraded", "unknown")[index % 3],
            "latency_ms": None if index % 3 == 2 else 8 + index,
            "active": index % 4 == 0,
            "structural": index % 3 == 2,
            "probes": [],
        })
    return {
        "schema_version": 3,
        "graph_version": 2026081001,
        "data_version": 2026081002,
        "generated_at": "2026-08-10T08:30:00+00:00",
        "summary": {"open_incidents": 2},
        "groups": groups,
        "nodes": nodes,
        "edges": edges,
        "display_policy": {"viewer_role": "public", "items": POLICY_ITEMS},
    }


def make_history() -> dict[str, Any]:
    series = []
    for index in range(8):
        at = f"2026-08-10T0{index}:00:00+00:00"
        series.extend([
            {
                "probe_id": "probe:01",
                "at": at,
                "status": "degraded" if index == 5 else "online",
                "latency_ms": 20 + index * 2,
                "logic_value": True,
                "metrics": {
                    "messages_received": 1000 + index * 20,
                    "messages_sent": 500 + index * 10,
                },
                "sample_count": 30,
            },
            {
                "probe_id": "probe:02",
                "at": at,
                "status": "offline" if index == 3 else "online",
                "latency_ms": 10 + index,
                "logic_value": None,
                "metrics": {},
                "sample_count": 30,
            },
        ])
    return {
        "range": "24h",
        "bucket_seconds": 900,
        "probes": [
            {
                "id": "probe:01",
                "name": "主心跳",
                "type": "framework.heartbeat",
                "role": "required",
                "observer_role": "primary",
                "owner_type": "node",
                "owner_id": "node:01",
                "history_metrics": [],
                "logic_history": True,
            },
            {
                "id": "probe:02",
                "name": "辅助心跳",
                "type": "tcp",
                "role": "required",
                "observer_role": "auxiliary",
                "owner_type": "node",
                "owner_id": "node:01",
                "history_metrics": [],
                "logic_history": False,
            },
        ],
        "series": series,
        "daily_summaries": [{
            "probe_id": "probe:01",
            "day": "2026-08-09",
            "uptime_percent": 99.8,
            "degraded_percent": 0.2,
            "incident_count": 1,
            "latency_p50_ms": 22,
            "latency_p95_ms": 48,
        }],
        "incidents": [{
            "id": "incident:history",
            "probe_id": "probe:02",
            "status": "resolved",
            "started_at": "2026-08-10T03:00:00+00:00",
            "ended_at": "2026-08-10T03:15:00+00:00",
            "message": "链路短暂不可用",
        }],
    }


def make_current() -> dict[str, Any]:
    system = {
        "cpu_percent": 28.5,
        "cpu_per_core": [20, 25, 30, 39],
        "cpu_brand": "AMD EPYC",
        "memory": {"percent": 62.4, "used": 10_000_000_000, "total": 16_000_000_000},
        "swap": {"percent": 3.1, "used": 100_000_000, "total": 4_000_000_000},
        "disks": [{
            "label": "系统盘",
            "name": "/",
            "available": True,
            "percent": 51.2,
            "used": 100_000_000_000,
            "total": 200_000_000_000,
            "device": "/dev/private",
        }],
        "disk_io": [{"name": "nvme", "read": 1_000_000, "write": 500_000}],
        "network_io": [{"name": "eth0", "recv": 2_500_000, "sent": 900_000}],
        "disk_read_bps": 1_000_000,
        "disk_write_bps": 500_000,
        "system_name": "Qiqi Host",
        "kernel_version": "Linux 6.8",
        "system_uptime_seconds": 864_000,
        "processes": [{"name": "private-container"}],
    }
    return {
        "snapshot": {"system": system},
        "hosts": [{
            "id": "host:public",
            "probe_id": "probe:host",
            "name": "公开宿主",
            "status": "online",
            "checked_at": "2026-08-10T08:29:00+00:00",
            "snapshot": {"system": system},
        }],
        "display_policy": {"viewer_role": "public", "items": POLICY_ITEMS},
    }


def make_resource_history() -> dict[str, Any]:
    return {
        "range": "24h",
        "source": "bot",
        "summary": {"max_cpu_percent": 60, "max_memory_percent": 70},
        "series": [
            {
                "at": f"2026-08-10T0{index}:00:00+00:00",
                "cpu_percent": 20 + index * 4,
                "cpu_per_core": [20 + index, 25 + index],
                "memory_percent": 55 + index,
                "memory_used_bytes": 8_000_000_000 + index * 100_000_000,
                "memory_total_bytes": 16_000_000_000,
                "swap_percent": index,
                "network_recv_bps": 1_000_000 + index * 100_000,
                "network_sent_bps": 500_000 + index * 50_000,
                "disk_read_bps": 800_000 + index * 30_000,
                "disk_write_bps": 400_000 + index * 20_000,
                "disk_devices": [{"name": "nvme", "read": 800_000, "write": 400_000}],
            }
            for index in range(8)
        ],
    }


def make_messages() -> dict[str, Any]:
    return {
        "range": "24h",
        "labels": [f"2026-08-10T0{index}:00:00+00:00" for index in range(4)],
        "aggregate": {"received": [300, 350, 420, 500], "sent": [150, 170, 210, 260]},
        "agents": [
            {
                "id": "msg:1",
                "name": "七七 NoneBot",
                "agent_type": "nonebot",
                "received": [100, 120, 150, 180],
                "sent": [50, 60, 70, 85],
                "latest_received": 180,
                "latest_sent": 85,
                "latest_at": "2026-08-10T03:00:00+00:00",
            },
            {
                "id": "msg:2",
                "name": "AstrBot",
                "agent_type": "astrbot",
                "received": [200, 230, 270, 320],
                "sent": [100, 110, 140, 175],
                "latest_received": 320,
                "latest_sent": 175,
                "latest_at": "2026-08-10T03:00:00+00:00",
            },
        ],
        "summary": {"received": 500, "sent": 260, "agents": 2},
    }


def make_incidents() -> list[dict[str, Any]]:
    return [
        {
            "id": "incident:1",
            "probe_id": "probe:01",
            "owner_type": "node",
            "owner_id": "node:01",
            "status": "open",
            "severity": "offline",
            "started_at": "2026-08-10T07:00:00+00:00",
            "ended_at": None,
            "message": "节点心跳中断",
            "details": {"secret": "drop"},
        },
        {
            "id": "incident:2",
            "probe_id": "probe:02",
            "owner_type": "node",
            "owner_id": "node:02",
            "status": "resolved",
            "severity": "degraded",
            "started_at": "2026-08-09T07:00:00+00:00",
            "ended_at": "2026-08-09T07:30:00+00:00",
            "message": "链路延迟升高",
        },
    ]


def make_owner_detail(graph: dict[str, Any] | None = None) -> dict[str, Any]:
    graph = graph or make_graph(68, 78)
    node = graph["nodes"][0]
    return {
        **node,
        "related_edges": [
            edge
            for edge in graph["edges"]
            if node["id"] in {edge["source"], edge["target"]}
        ],
        "related_probes": [],
        "incidents": make_incidents()[:1],
        "notifications": [{"destination": "secret@example.invalid"}],
    }
