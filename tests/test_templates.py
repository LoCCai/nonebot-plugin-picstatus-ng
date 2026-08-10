import asyncio
from types import SimpleNamespace

import pytest

from nonebot_plugin_picstatus_ng.qweb import (
    _filter_graph_group,
    _normalize_current,
    _normalize_history,
    _normalize_incidents,
    _normalize_messages,
    _normalize_resource_history,
    normalize_graph,
)
from nonebot_plugin_picstatus_ng.templates import loaded_templates
from nonebot_plugin_picstatus_ng.templates.default import (
    ENVIRONMENT,
    template_config,
)
from tests.qweb_fixtures import (
    make_current,
    make_graph,
    make_history,
    make_incidents,
    make_messages,
    make_resource_history,
)


def local_data(view):
    return {
        "qweb_view": view,
        "bots": [{
            "self_id": "10000",
            "nick": "七七",
            "adapter": "OneBot V11",
            "bot_connected": "在线",
            "msg_rec": 12345,
            "msg_sent": 6789,
        }],
        "nonebot_version": "2.4.3",
        "nonebot_run_time": "3天 04:05:06",
        "system_run_time": "10天 01:02:03",
        "ps_version": "2.3.0",
        "python_version": "CPython 3.12.11",
        "time": "2026-08-10 08:30:00",
        "system_name": "Linux x86_64",
        "cpu_percent": 35.2,
        "cpu_count": 8,
        "cpu_count_logical": 16,
        "cpu_freq": SimpleNamespace(current=3_200_000_000, max=4_200_000_000),
        "cpu_brand": "AMD EPYC",
        "memory_stat": SimpleNamespace(
            percent=62.4,
            used=10_000_000_000,
            total=16_000_000_000,
        ),
        "swap_stat": SimpleNamespace(
            percent=2.0,
            used=100_000_000,
            total=4_000_000_000,
        ),
        "disk_usage": [{
            "name": "/",
            "percent": 51.2,
            "used": 100_000_000_000,
            "total": 200_000_000_000,
            "exception": None,
        }],
        "disk_io": [{"name": "nvme", "read": 1_000_000, "write": 500_000}],
        "network_io": [{"name": "eth0", "recv": 2_500_000, "sent": 900_000}],
        "network_connection": [{
            "name": "QWeb",
            "status": 200,
            "reason": "OK",
            "delay": 12.4,
            "error": None,
        }],
        "process_status": [{"name": "python", "cpu": 12.5, "mem": 123_000_000}],
    }


def meta(freshness="live"):
    return {
        "source": "qweb-v3",
        "freshness": freshness,
        "stale": freshness == "stale",
        "fetched_at": "2026-08-10T08:30:00+00:00",
    }


def all_views():
    compact = normalize_graph(make_graph())
    full = normalize_graph(make_graph(68, 78))
    detail = dict(full["nodes"][0])
    detail["related_probes"] = []
    detail["related_edges"] = [
        edge
        for edge in full["edges"]
        if detail["id"] in {edge["source"], edge["target"]}
    ]
    detail["incidents"] = _normalize_incidents(make_incidents()[:1])
    current = _normalize_current(make_current())
    return [
        {"kind": "overview", "available": True, "graph": compact, "meta": meta()},
        {
            "kind": "topology",
            "available": True,
            "graph": compact,
            "scope": "compact",
            "meta": meta("cache"),
        },
        {
            "kind": "topology",
            "available": True,
            "graph": full,
            "scope": "all",
            "meta": meta(),
        },
        {
            "kind": "topology",
            "available": True,
            "graph": _filter_graph_group(full, "Bot 应用"),
            "scope": "Bot 应用",
            "meta": meta(),
        },
        {
            "kind": "owner",
            "available": True,
            "owner_type": "node",
            "history_only": False,
            "detail": detail,
            "history": _normalize_history(make_history()),
            "incidents": _normalize_incidents(make_incidents()),
            "node_names": {item["id"]: item["name"] for item in full["nodes"]},
            "range": "24h",
            "meta": meta("stale"),
        },
        {
            "kind": "resource",
            "available": True,
            "host": {"name": "主 Bot", "status": "online"},
            "system": current["system"],
            "history": _normalize_resource_history(make_resource_history()),
            "range": "24h",
            "meta": meta(),
        },
        {
            "kind": "messages",
            "available": True,
            "messages": _normalize_messages(make_messages()),
            "range": "24h",
            "meta": meta(),
        },
        {
            "kind": "incidents",
            "available": True,
            "incidents": _normalize_incidents(make_incidents()),
            "incident_status": "all",
            "node_names": {item["id"]: item["name"] for item in full["nodes"]},
            "meta": meta(),
        },
        {
            "kind": "owner",
            "available": True,
            "owner_type": "edge",
            "history_only": False,
            "detail": full["edges"][0],
            "history": _normalize_history(make_history()),
            "incidents": _normalize_incidents(make_incidents()),
            "node_names": {item["id"]: item["name"] for item in full["nodes"]},
            "range": "24h",
            "meta": meta(),
        },
        {
            "kind": "overview",
            "available": False,
            "error": "QWeb 请求超时",
            "meta": {"source": "local"},
        },
        {"kind": "local", "available": False, "meta": {"source": "local"}},
    ]


@pytest.mark.parametrize("view", all_views(), ids=lambda item: item["kind"])
def test_default_dashboard_renders_every_view_without_sensitive_fields(view):
    async def render():
        template = ENVIRONMENT.get_template("index.html.jinja")
        return await template.render_async(d=local_data(view), config=SimpleNamespace(
            ps_default_additional_css=[],
            ps_default_additional_script=[],
        ))

    html = asyncio.run(render())
    assert "<!DOCTYPE html>" in html
    assert "private.invalid" not in html
    assert "10.0.0.8" not in html
    assert "abcdef1234567890" not in html


def test_stale_and_cache_views_have_explicit_freshness_labels():
    async def render(view):
        template = ENVIRONMENT.get_template("index.html.jinja")
        return await template.render_async(d=local_data(view), config=SimpleNamespace(
            ps_default_additional_css=[],
            ps_default_additional_script=[],
        ))

    views = all_views()
    cached_html = asyncio.run(render(views[1]))
    stale_html = asyncio.run(render(views[4]))

    assert "短时缓存" in cached_html
    assert "缓存数据" in cached_html
    assert "过期降级数据" in stale_html
    assert "不能代表节点仍在线" in stale_html


def test_unavailable_overview_keeps_complete_local_dashboard():
    view = all_views()[-2]

    async def render():
        template = ENVIRONMENT.get_template("index.html.jinja")
        return await template.render_async(d=local_data(view), config=SimpleNamespace(
            ps_default_additional_css=[],
            ps_default_additional_script=[],
        ))

    html = asyncio.run(render())
    assert "本机运行状态" in html
    assert "磁盘、挂载与吞吐" in html
    assert "网络吞吐" in html
    assert "QWeb 请求超时" in html


def test_default_picture_format_reaches_browser_screenshot(monkeypatch):
    from nonebot_plugin_picstatus_ng.bg_provider import BgBytesData
    from nonebot_plugin_picstatus_ng.templates import default as default_module

    captured = {}

    class Element:
        async def screenshot(self, **kwargs):
            captured.update(kwargs)
            return b"image"

    class Page:
        async def goto(self, _url):
            return None

        async def wait_for_selector(self, _selector):
            return None

        async def query_selector(self, _selector):
            return Element()

    class PageContext:
        async def __aenter__(self):
            return Page()

        async def __aexit__(self, *_args):
            return None

    class RouterGroup:
        def copy(self):
            return self

        async def apply(self, _page):
            return None

    monkeypatch.setattr(default_module, "get_new_page", PageContext)
    monkeypatch.setattr(default_module, "template_router_group", RouterGroup())
    monkeypatch.setattr(default_module, "add_root_router", lambda *_args: None)
    monkeypatch.setattr(default_module, "add_background_router", lambda *_args: None)
    monkeypatch.setattr(template_config, "ps_default_pic_format", "png")
    renderer = loaded_templates["default"].renderer

    result = asyncio.run(renderer(
        collected=local_data(all_views()[0]),
        bg=BgBytesData(None, "application/octet-stream"),
    ))
    assert result == b"image"
    assert captured["type"] == "png"
