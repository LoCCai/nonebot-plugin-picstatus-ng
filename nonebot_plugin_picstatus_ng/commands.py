from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

HistoryRange = Literal["24h", "7d", "30d", "90d"]
StatusView = Literal[
    "overview",
    "local",
    "topology",
    "owner",
    "resource",
    "messages",
    "incidents",
    "help",
]

HISTORY_RANGES: set[str] = {"24h", "7d", "30d", "90d"}


class CommandParseError(ValueError):
    """The status command contains an unsupported or incomplete argument."""


@dataclass(frozen=True, slots=True)
class StatusRequest:
    view: StatusView = "overview"
    selector: str = ""
    peer_selector: str = ""
    range_name: HistoryRange = "24h"
    topology_scope: str = "compact"
    owner_type: Literal["node", "edge"] = "node"
    history_only: bool = False
    incident_status: Literal["open", "resolved", "all"] = "open"


HELP_TEXT = """PicStatus 运行状态参数
状态 / 状态 总览
状态 本机
状态 拓扑 [全部|分组名]
状态 节点 <名称或 ID> [24h|7d|30d|90d]
状态 心跳|历史 <名称或 ID> [范围]
状态 链路 <源节点> -> <目标节点> [范围]
状态 资源 [宿主名] [范围]
状态 消息 [范围]
状态 事故 [进行中|已恢复|全部]

名称优先精确匹配；唯一的部分名称也可以使用。"""


def _split_range(parts: list[str]) -> tuple[list[str], HistoryRange]:
    if parts and parts[-1].lower() in HISTORY_RANGES:
        return parts[:-1], parts[-1].lower()  # type: ignore[return-value]
    return parts, "24h"


def _required_selector(parts: list[str], label: str) -> str:
    selector = " ".join(parts).strip()
    if not selector:
        raise CommandParseError(f"请提供{label}。\n\n{HELP_TEXT}")
    return selector


def parse_status_request(value: str) -> StatusRequest:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return StatusRequest()
    parts = text.split(" ")
    command = parts.pop(0).lower()

    if command in {"总览", "概览", "overview", "summary"}:
        if parts:
            raise CommandParseError(f"总览参数无效：{' '.join(parts)}\n\n{HELP_TEXT}")
        return StatusRequest(view="overview")
    if command in {"本机", "本地", "local", "host"}:
        if parts:
            raise CommandParseError(f"本机参数无效：{' '.join(parts)}\n\n{HELP_TEXT}")
        return StatusRequest(view="local")
    if command in {"拓扑", "topology", "graph"}:
        scope = " ".join(parts).strip() or "compact"
        if scope.lower() in {"全部", "全量", "all", "full"}:
            scope = "all"
        return StatusRequest(view="topology", topology_scope=scope)
    if command in {"节点", "node", "心跳", "heartbeat", "历史", "history"}:
        parts, range_name = _split_range(parts)
        return StatusRequest(
            view="owner",
            owner_type="node",
            selector=_required_selector(parts, "节点名称或 ID"),
            range_name=range_name,
            history_only=command in {"心跳", "heartbeat", "历史", "history"},
        )
    if command in {"链路", "edge", "link"}:
        parts, range_name = _split_range(parts)
        selector = _required_selector(parts, "链路 ID，或“源节点 -> 目标节点”")
        normalized = selector.replace("→", "->")
        if "->" in normalized:
            source, target = (item.strip() for item in normalized.split("->", 1))
            if not source or not target:
                raise CommandParseError(f"链路两端都必须提供节点名称。\n\n{HELP_TEXT}")
            return StatusRequest(
                view="owner",
                owner_type="edge",
                selector=source,
                peer_selector=target,
                range_name=range_name,
            )
        return StatusRequest(
            view="owner",
            owner_type="edge",
            selector=selector,
            range_name=range_name,
        )
    if command in {"资源", "resource", "resources"}:
        parts, range_name = _split_range(parts)
        return StatusRequest(
            view="resource",
            selector=" ".join(parts).strip(),
            range_name=range_name,
        )
    if command in {"消息", "message", "messages"}:
        parts, range_name = _split_range(parts)
        if parts:
            raise CommandParseError(f"消息参数无效：{' '.join(parts)}\n\n{HELP_TEXT}")
        return StatusRequest(view="messages", range_name=range_name)
    if command in {"事故", "故障", "incident", "incidents"}:
        raw = " ".join(parts).strip().lower() or "进行中"
        status_map = {
            "进行中": "open",
            "未恢复": "open",
            "open": "open",
            "已恢复": "resolved",
            "resolved": "resolved",
            "全部": "all",
            "all": "all",
        }
        if raw not in status_map:
            raise CommandParseError(f"事故状态无效：{raw}\n\n{HELP_TEXT}")
        return StatusRequest(
            view="incidents",
            incident_status=status_map[raw],  # type: ignore[arg-type]
        )
    if command in {"帮助", "help", "?", "-h", "--help"}:
        return StatusRequest(view="help")
    raise CommandParseError(f"未知状态参数：{command}\n\n{HELP_TEXT}")
