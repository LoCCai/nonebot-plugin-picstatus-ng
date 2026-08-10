import asyncio

import httpx

from nonebot_plugin_picstatus_ng.collectors import qweb
from nonebot_plugin_picstatus_ng.collectors.qweb import (
    QWebStatus,
    normalize_qweb_status,
)
from nonebot_plugin_picstatus_ng.config import config
from nonebot_plugin_picstatus_ng.qweb import QWebClient
from nonebot_plugin_picstatus_ng.templates.default import ENVIRONMENT


def test_normalize_qweb_status_uses_dynamic_group_counts_and_public_fields():
    result = normalize_qweb_status(
        {
            "groups": [
                {
                    "name": "Bot 服务",
                    "configured_expected_instances": 4,
                    "total_instances": 2,
                    "online_instances": 1,
                    "targets": [
                        {
                            "name": "七七",
                            "status": "online",
                            "latency_ms": 23,
                            "endpoint": "private-value",
                        }
                    ],
                    "agents": [{"name": "JM", "status": "unknown"}],
                }
            ],
            "snapshot": {
                "system": {
                    "disks": [
                        {
                            "kind": "smb",
                            "label": "视频库",
                            "name": "/media/video",
                            "available": True,
                            "percent": 36.5,
                            "used": 100,
                            "total": 300,
                            "device": "//private/share",
                        },
                        {"kind": "local", "label": "系统盘", "available": True},
                    ]
                }
            },
        }
    )

    assert result.available is True
    assert (result.online, result.total) == (1, 2)
    assert result.groups[0].status == "degraded"
    assert result.groups[0].configured_total == 4
    assert result.groups[0].instances[0].latency_ms == 23
    assert not hasattr(result.groups[0].instances[0], "endpoint")
    assert [item.name for item in result.storages] == ["视频库"]
    assert not hasattr(result.storages[0], "device")


def test_normalize_qweb_status_rejects_invalid_response():
    result = normalize_qweb_status(["not", "an", "object"])

    assert result.available is False
    assert result.error == "响应格式无效"


def test_normalize_qweb_status_tolerates_malformed_nested_snapshot():
    result = normalize_qweb_status({"groups": [], "snapshot": ["invalid"]})

    assert result.available is True
    assert result.storages == []


def test_qweb_collector_fetches_public_status(monkeypatch):
    async def run():
        async def handler(request: httpx.Request):
            assert request.url.path.endswith("/qweb/api/v1/public/status")
            return httpx.Response(
                200,
                json={"groups": [], "snapshot": {"system": {"disks": []}}},
            )

        client = QWebClient()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(qweb, "qweb_client", client)
        monkeypatch.setattr(
            config,
            "ps_qweb_status_url",
            "http://qweb/qweb/api/v1/public/status",
        )
        try:
            return await qweb.qweb_status()
        finally:
            await client.close()

    result = asyncio.run(run())

    assert result.available is True
    assert result.error == ""


def test_qweb_collector_degrades_on_timeout(monkeypatch):
    async def run():
        async def handler(request: httpx.Request):
            raise httpx.ReadTimeout("timeout", request=request)

        client = QWebClient()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(qweb, "qweb_client", client)
        monkeypatch.setattr(
            config,
            "ps_qweb_status_url",
            "http://qweb/qweb/api/v1/public/status",
        )
        try:
            return await qweb.qweb_status()
        finally:
            await client.close()

    result = asyncio.run(run())

    assert result.available is False
    assert result.error == "请求超时"


def test_default_template_renders_qweb_fallback_card():
    async def render():
        template = ENVIRONMENT.get_template("macros.html.jinja")
        module = await template.make_module_async()
        return str(
            await module.qweb({"qweb_status": QWebStatus(False, error="请求超时")})
        )

    html = asyncio.run(render())

    assert "七七服务波测" in html
    assert "QWeb 波测暂不可用" in html
    assert "请求超时" in html
