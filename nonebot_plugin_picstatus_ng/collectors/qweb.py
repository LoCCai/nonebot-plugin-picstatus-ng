"""Compatibility helpers for the pre-2.3 QWeb status collector.

QWeb is deliberately no longer registered as a Collector. QWeb itself reads
PicStatus collectors for the local runtime snapshot, so a remote collector in
that set could create a QWeb -> PicStatus -> QWeb request cycle.
"""

from dataclasses import dataclass, field
from typing import Any

from ..qweb import QWebUnavailable, normalize_legacy_status, qweb_client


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
    configured_total: int = 0
    status: str = "unknown"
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


def normalize_qweb_status(payload: Any) -> QWebStatus:
    try:
        normalized = normalize_legacy_status(payload)
    except QWebUnavailable as exc:
        return QWebStatus(False, error="响应格式无效" if "格式无效" in str(exc) else str(exc).removeprefix("QWeb "))
    groups = []
    for item in normalized["groups"]:
        instances = [QWebInstanceStatus(**row) for row in item["instances"]]
        states = {row.status for row in instances}
        status = (
            "unknown" if not item["total"]
            else "offline" if "offline" in states or item["online"] == 0
            else "degraded" if states & {"unknown", "degraded"} or item["online"] < item["total"]
            else "online"
        )
        groups.append(QWebGroupStatus(
            name=item["name"],
            online=item["online"],
            total=item["total"],
            configured_total=item["configured_total"],
            status=status,
            instances=instances,
        ))
    return QWebStatus(
        available=True,
        groups=groups,
        storages=[QWebStorageStatus(**row) for row in normalized["storages"]],
        online=sum(row.online for row in groups),
        total=sum(row.total for row in groups),
    )


async def qweb_status() -> QWebStatus:
    """Fetch the legacy summary for callers that imported the old helper."""
    try:
        result = await qweb_client.legacy()
    except QWebUnavailable as exc:
        return QWebStatus(False, error=str(exc).removeprefix("QWeb "))
    groups = []
    for item in result.data["groups"]:
        instances = [QWebInstanceStatus(**row) for row in item["instances"]]
        groups.append(QWebGroupStatus(
            name=item["name"], online=item["online"], total=item["total"],
            configured_total=item["configured_total"],
            status="online" if item["total"] and item["online"] == item["total"] else "degraded",
            instances=instances,
        ))
    return QWebStatus(
        True,
        groups,
        [QWebStorageStatus(**row) for row in result.data["storages"]],
        online=sum(row.online for row in groups),
        total=sum(row.total for row in groups),
    )
