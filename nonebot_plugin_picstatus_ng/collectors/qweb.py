from dataclasses import dataclass, field
from typing import Any

import httpx

from ..config import config
from . import normal_collector

VALID_STATES = {"online", "degraded", "offline", "unknown"}


@dataclass
class QWebInstanceStatus:
    name: str
    status: str
    latency_ms: int | None = None


@dataclass
class QWebGroupStatus:
    name: str
    online: int
    total: int
    configured_total: int
    status: str
    instances: list[QWebInstanceStatus] = field(default_factory=list)


@dataclass
class QWebStorageStatus:
    name: str
    available: bool
    percent: float | None = None
    used: int | None = None
    total: int | None = None
    error: str = ""


@dataclass
class QWebStatus:
    available: bool
    groups: list[QWebGroupStatus] = field(default_factory=list)
    storages: list[QWebStorageStatus] = field(default_factory=list)
    online: int = 0
    total: int = 0
    error: str = ""


def _integer(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _state(value: Any) -> str:
    state = str(value or "unknown").lower()
    return state if state in VALID_STATES else "unknown"


def normalize_qweb_status(payload: Any) -> QWebStatus:
    if not isinstance(payload, dict):
        return QWebStatus(available=False, error="响应格式无效")

    groups: list[QWebGroupStatus] = []
    online_total = 0
    instance_total = 0
    for raw_group in payload.get("groups") or []:
        if not isinstance(raw_group, dict):
            continue
        raw_instances = [
            item
            for item in [
                *(raw_group.get("targets") or []),
                *(raw_group.get("agents") or []),
            ]
            if isinstance(item, dict)
        ]
        instances = [
            QWebInstanceStatus(
                name=str(item.get("name") or "未命名服务")[:120],
                status=_state(item.get("status")),
                latency_ms=(
                    _integer(item.get("latency_ms"))
                    if item.get("latency_ms") is not None
                    else None
                ),
            )
            for item in raw_instances
        ]
        total = _integer(raw_group.get("total_instances"), len(instances))
        total = max(total, len(instances), 0)
        online = _integer(
            raw_group.get("online_instances"),
            sum(item.status in {"online", "degraded"} for item in instances),
        )
        online = min(max(online, 0), total)
        states = {item.status for item in instances}
        if not total:
            status = "unknown"
        elif "offline" in states or online == 0:
            status = "offline"
        elif "unknown" in states or online < total or "degraded" in states:
            status = "degraded"
        else:
            status = "online"
        groups.append(
            QWebGroupStatus(
                name=str(raw_group.get("name") or "未分类")[:120],
                online=online,
                total=total,
                configured_total=max(
                    _integer(raw_group.get("configured_expected_instances")), 0
                ),
                status=status,
                instances=instances,
            )
        )
        online_total += online
        instance_total += total

    system = (payload.get("snapshot") or {}).get("system") or {}
    storages: list[QWebStorageStatus] = []
    for item in system.get("disks") or []:
        if not isinstance(item, dict) or item.get("kind") != "smb":
            continue
        storages.append(
            QWebStorageStatus(
                name=str(item.get("label") or "SMB 存储")[:120],
                available=bool(item.get("available")),
                percent=_number(item.get("percent")),
                used=_integer(item.get("used"))
                if item.get("used") is not None
                else None,
                total=_integer(item.get("total"))
                if item.get("total") is not None
                else None,
                error=str(item.get("error") or "")[:120],
            )
        )

    return QWebStatus(
        available=True,
        groups=groups,
        storages=storages,
        online=online_total,
        total=instance_total,
    )


def _request_error(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "请求超时"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return exc.__class__.__name__


@normal_collector("qweb_status")
async def qweb_status() -> QWebStatus:
    if config.ps_qweb_status_url is None:
        return QWebStatus(available=False, error="未配置 QWeb 状态接口")
    headers = {}
    if config.ps_qweb_status_token:
        headers["Authorization"] = (
            f"Bearer {config.ps_qweb_status_token.get_secret_value()}"
        )
    try:
        async with httpx.AsyncClient(
            timeout=config.ps_qweb_status_timeout,
            follow_redirects=True,
            headers=headers,
        ) as client:
            response = await client.get(str(config.ps_qweb_status_url))
            response.raise_for_status()
            return normalize_qweb_status(response.json())
    except (httpx.HTTPError, ValueError) as exc:
        return QWebStatus(available=False, error=_request_error(exc))
