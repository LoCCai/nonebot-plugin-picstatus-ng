import asyncio

import httpx
import pytest

from nonebot_plugin_picstatus_ng import qweb as qweb_module
from nonebot_plugin_picstatus_ng.commands import StatusRequest
from nonebot_plugin_picstatus_ng.config import config
from nonebot_plugin_picstatus_ng.qweb import (
    QWebClient,
    QWebUnavailable,
    SelectorError,
    _filter_graph_group,
    _normalize_current,
    _normalize_messages,
    _select_edge,
    _select_named,
    build_qweb_view,
    normalize_graph,
)
from tests.qweb_fixtures import (
    POLICY_ITEMS,
    make_current,
    make_graph,
    make_history,
    make_incidents,
    make_messages,
    make_owner_detail,
    make_resource_history,
)


def _set_qweb_config(monkeypatch, *, cache_ttl=10.0, stale_ttl=300.0):
    monkeypatch.setattr(config, "ps_qweb_api_url", "http://qweb/qweb/api/v1")
    monkeypatch.setattr(config, "ps_qweb_status_url", None)
    monkeypatch.setattr(config, "ps_qweb_cache_ttl", cache_ttl)
    monkeypatch.setattr(config, "ps_qweb_stale_ttl", stale_ttl)


def test_normalize_v3_graph_filters_private_and_sensitive_fields():
    payload = make_graph(4, 4)
    payload["nodes"].append({
        **payload["nodes"][0],
        "id": "node:private",
        "name": "内部节点",
        "visibility_role": "authenticated",
    })
    payload["edges"].append({
        **payload["edges"][0],
        "id": "edge:hidden",
        "display_mode": "hidden",
    })
    graph = normalize_graph(payload)

    assert len(graph["nodes"]) == 4
    assert len(graph["edges"]) == 4
    node = graph["nodes"][0]
    assert "endpoints" not in node
    assert "dashboard_url" not in node
    assert "dashboard_url" not in node["metadata"]
    assert "container_id" not in node["metadata"]
    assert node["attributes"] == [{"label": "版本", "category": "运行", "value": "2.3"}]
    assert "10.0.0.8" not in node["probes"][0]["message"]
    assert "abcdef1234567890" not in node["probes"][0]["message"]
    assert node["probes"][0]["metrics"] == {
        "messages_received": 1001,
        "messages_sent": 501,
    }
    assert graph["display_policy"]["items"]["notifications"] is False


def test_normalize_v3_requires_schema_and_denies_missing_display_policy():
    with pytest.raises(QWebUnavailable, match="版本过旧"):
        normalize_graph({"schema_version": 2})

    payload = make_graph(1, 0)
    payload.pop("display_policy")
    graph = normalize_graph(payload)
    assert not any(graph["display_policy"]["items"].values())


def test_normalize_probe_preserves_zero_latency():
    payload = make_graph(1, 0)
    payload["nodes"][0]["probes"][0]["latency_ms"] = 0
    assert normalize_graph(payload)["nodes"][0]["probes"][0]["latency_ms"] == 0


def test_group_filter_contains_only_selected_group():
    graph = normalize_graph(make_graph(12, 16))
    selected = _filter_graph_group(graph, "Bot 应用")

    assert selected["selected_group"]["name"] == "Bot 应用"
    assert selected["nodes"]
    assert {item["group_id"] for item in selected["nodes"]} == {"group:5"}
    node_ids = {item["id"] for item in selected["nodes"]}
    assert all({item["source"], item["target"]} <= node_ids for item in selected["edges"])


def test_selector_resolution_prefers_id_and_reports_at_most_eight_candidates():
    rows = normalize_graph(make_graph(34, 40))["nodes"]
    assert _select_named(rows, "node:01", "节点")["id"] == "node:01"
    assert _select_named(rows, "运行节点 01", "节点")["id"] == "node:01"

    with pytest.raises(SelectorError) as caught:
        _select_named(rows, "运行节点", "节点")
    assert str(caught.value).count("\n-") == 8


def test_edge_selector_respects_direction_and_bidirectional_links():
    graph = normalize_graph(make_graph(4, 4))
    forward = StatusRequest(
        view="owner",
        owner_type="edge",
        selector="node:01",
        peer_selector="node:02",
    )
    assert _select_edge(graph, forward)["id"] == "edge:01"

    reverse = StatusRequest(
        view="owner",
        owner_type="edge",
        selector="node:02",
        peer_selector="node:01",
    )
    assert _select_edge(graph, reverse)["id"] == "edge:01"

    directed_reverse = StatusRequest(
        view="owner",
        owner_type="edge",
        selector="node:03",
        peer_selector="node:02",
    )
    with pytest.raises(SelectorError, match="没有公开链路"):
        _select_edge(graph, directed_reverse)


def test_message_period_delta_handles_counter_resets():
    payload = make_messages()
    payload["agents"][0]["received"] = [100, 120, 4, 10]
    result = _normalize_messages(payload)

    assert result["summary"]["delta_received"] == 146
    assert result["summary"]["delta_sent"] == 110


def test_client_coalesces_requests_and_marks_cache(monkeypatch):
    async def run():
        _set_qweb_config(monkeypatch)
        calls = 0

        async def handler(_request: httpx.Request):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.02)
            return httpx.Response(200, json=make_graph())

        client = QWebClient()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            results = await asyncio.gather(*(client.graph("compact") for _ in range(6)))
            cached = await client.graph("compact")
        finally:
            await client.close()
        return calls, results, cached

    calls, results, cached = asyncio.run(run())
    assert calls == 1
    assert sum(item.freshness == "live" for item in results) == 1
    assert sum(item.freshness == "cache" for item in results) == 5
    assert cached.freshness == "cache"


def test_history_endpoint_uses_sixty_second_cache(monkeypatch):
    async def run():
        _set_qweb_config(monkeypatch, cache_ttl=0)
        calls = 0

        async def handler(_request: httpx.Request):
            nonlocal calls
            calls += 1
            return httpx.Response(200, json=make_history())

        client = QWebClient()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            first = await client.endpoint(
                "public/runtime/history",
                {"node_id": "node:01", "range": "24h"},
                history=True,
            )
            second = await client.endpoint(
                "public/runtime/history",
                {"node_id": "node:01", "range": "24h"},
                history=True,
            )
        finally:
            await client.close()
        return calls, first, second

    calls, first, second = asyncio.run(run())
    assert calls == 1
    assert first.freshness == "live"
    assert second.freshness == "cache"


def test_client_uses_valid_cache_as_explicit_stale_fallback(monkeypatch):
    async def run():
        _set_qweb_config(monkeypatch, cache_ttl=0)
        calls = 0

        async def handler(request: httpx.Request):
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(200, json=make_graph())
            if calls == 2:
                return httpx.Response(200, json={"schema_version": 2})
            raise httpx.ReadTimeout("timeout", request=request)

        client = QWebClient()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            live = await client.graph("compact")
            invalid_fallback = await client.graph("compact")
            timeout_fallback = await client.graph("compact")
        finally:
            await client.close()
        return live, invalid_fallback, timeout_fallback

    live, invalid_fallback, timeout_fallback = asyncio.run(run())
    assert live.freshness == "live"
    assert invalid_fallback.freshness == "stale"
    assert timeout_fallback.freshness == "stale"
    assert len(timeout_fallback.data["nodes"]) == 34


def test_client_separates_raw_and_normalized_cache_entries(monkeypatch):
    async def run():
        _set_qweb_config(monkeypatch)
        calls = 0

        async def handler(_request: httpx.Request):
            nonlocal calls
            calls += 1
            return httpx.Response(200, json=make_current())

        client = QWebClient()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            raw = await client.endpoint("public/status/current")
            normalized = await client.endpoint(
                "public/status/current",
                normalizer=_normalize_current,
            )
            normalized_again = await client.endpoint(
                "public/status/current",
                normalizer=_normalize_current,
            )
        finally:
            await client.close()
        return calls, raw, normalized, normalized_again

    calls, raw, normalized, normalized_again = asyncio.run(run())
    assert calls == 2
    assert "snapshot" in raw.data
    assert "system" in normalized.data
    assert normalized_again.freshness == "cache"


def test_client_refuses_cache_beyond_stale_ttl(monkeypatch):
    async def run():
        _set_qweb_config(monkeypatch, cache_ttl=0, stale_ttl=0)
        calls = 0

        async def handler(request: httpx.Request):
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(200, json=make_graph())
            raise httpx.ReadTimeout("timeout", request=request)

        client = QWebClient()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            await client.graph("compact")
            with pytest.raises(QWebUnavailable, match="超时"):
                await client.graph("compact")
        finally:
            await client.close()

    asyncio.run(run())


def test_client_does_not_inherit_process_proxy(monkeypatch):
    captured = {}

    class Client:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(qweb_module.httpx, "AsyncClient", Client)
    monkeypatch.setattr(config, "ps_qweb_proxy", "http://explicit-proxy:7890")
    client = QWebClient()
    assert isinstance(client._http(), Client)
    assert captured["trust_env"] is False
    assert captured["proxy"] == "http://explicit-proxy:7890"


def test_client_derives_api_root_from_legacy_url(monkeypatch):
    monkeypatch.setattr(config, "ps_qweb_api_url", None)
    monkeypatch.setattr(
        config,
        "ps_qweb_status_url",
        "https://example.invalid/qweb/api/v1/public/status",
    )
    client = QWebClient()
    assert client.api_url == "https://example.invalid/qweb/api/v1"
    assert client.legacy_url == "https://example.invalid/qweb/api/v1/public/status"


def test_all_qweb_views_build_from_public_endpoints(monkeypatch):
    async def run():
        _set_qweb_config(monkeypatch)
        compact = make_graph()
        full = make_graph(68, 78)

        async def handler(request: httpx.Request):
            path = request.url.path
            if path.endswith("/public/runtime/snapshot"):
                payload = full if request.url.params.get("mode") == "full" else compact
            elif "/public/runtime/nodes/" in path or "/public/runtime/edges/" in path:
                payload = make_owner_detail(full)
            elif path.endswith("/public/runtime/history"):
                payload = make_history()
            elif path.endswith("/public/status/current"):
                payload = make_current()
            elif path.endswith("/public/status/resources/history"):
                payload = make_resource_history()
            elif path.endswith("/public/status/messages/history"):
                payload = make_messages()
            elif path.endswith("/public/runtime/incidents"):
                payload = make_incidents()
            else:
                return httpx.Response(404)
            return httpx.Response(200, json=payload)

        client = QWebClient()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(qweb_module, "qweb_client", client)
        requests = [
            StatusRequest(),
            StatusRequest(view="topology"),
            StatusRequest(view="topology", topology_scope="all"),
            StatusRequest(view="topology", topology_scope="Bot 应用"),
            StatusRequest(view="owner", selector="node:01"),
            StatusRequest(
                view="owner",
                selector="node:01",
                history_only=True,
            ),
            StatusRequest(
                view="owner",
                owner_type="edge",
                selector="node:01",
                peer_selector="node:02",
            ),
            StatusRequest(view="resource"),
            StatusRequest(view="resource", selector="公开宿主"),
            StatusRequest(view="messages"),
            StatusRequest(view="incidents", incident_status="all"),
        ]
        try:
            return [await build_qweb_view(item) for item in requests]
        finally:
            await client.close()

    views = asyncio.run(run())
    assert all(view["available"] for view in views)
    assert len(views[0]["graph"]["nodes"]) == 34
    assert len(views[2]["graph"]["nodes"]) == 68
    assert views[3]["graph"]["selected_group"]["name"] == "Bot 应用"
    assert views[4]["detail"]["id"] == "node:01"
    assert views[5]["history_only"] is True
    assert views[6]["owner_type"] == "edge"
    assert views[7]["host"]["name"] == "主 Bot"
    assert views[8]["host"]["name"] == "公开宿主"
    assert views[9]["messages"]["summary"]["delta_received"] == 200
    assert len(views[10]["incidents"]) == 2


def test_overview_uses_legacy_then_local_fallback(monkeypatch):
    async def run(legacy_payload):
        _set_qweb_config(monkeypatch, cache_ttl=0, stale_ttl=0)

        async def handler(request: httpx.Request):
            if request.url.path.endswith("/public/runtime/snapshot"):
                return httpx.Response(200, json={"schema_version": 2})
            return httpx.Response(200, json=legacy_payload)

        client = QWebClient()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(qweb_module, "qweb_client", client)
        try:
            return await build_qweb_view(StatusRequest())
        finally:
            await client.close()

    legacy = asyncio.run(run({"groups": [], "snapshot": {"system": {"disks": []}}}))
    assert legacy["available"] is True
    assert legacy["meta"]["source"] == "qweb-legacy"

    unavailable = asyncio.run(run(["invalid"]))
    assert unavailable["available"] is False
    assert unavailable["kind"] == "overview"


def test_display_policy_denial_degrades_to_local_card(monkeypatch):
    async def run():
        _set_qweb_config(monkeypatch)
        payload = make_graph()
        payload["display_policy"]["items"] = {
            **POLICY_ITEMS,
            "overview_runtime": False,
            "summary_nodes": False,
        }

        async def handler(_request: httpx.Request):
            return httpx.Response(200, json=payload)

        client = QWebClient()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(qweb_module, "qweb_client", client)
        try:
            return await build_qweb_view(StatusRequest())
        finally:
            await client.close()

    view = asyncio.run(run())
    assert view["available"] is False
    assert "公开策略" in view["error"]
