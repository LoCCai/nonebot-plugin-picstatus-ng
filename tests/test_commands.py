import pytest

from nonebot_plugin_picstatus_ng.commands import (
    CommandParseError,
    StatusRequest,
    parse_status_request,
)


@pytest.mark.parametrize(
    ("argument", "expected"),
    [
        ("", StatusRequest()),
        ("总览", StatusRequest()),
        ("本机", StatusRequest(view="local")),
        ("拓扑", StatusRequest(view="topology")),
        ("拓扑 全部", StatusRequest(view="topology", topology_scope="all")),
        ("拓扑 Bot 应用", StatusRequest(view="topology", topology_scope="Bot 应用")),
        (
            "节点 七七 7d",
            StatusRequest(view="owner", selector="七七", range_name="7d"),
        ),
        (
            "心跳 node:01 30d",
            StatusRequest(
                view="owner",
                selector="node:01",
                range_name="30d",
                history_only=True,
            ),
        ),
        (
            "链路 七七 -> NapCat 90d",
            StatusRequest(
                view="owner",
                selector="七七",
                peer_selector="NapCat",
                range_name="90d",
                owner_type="edge",
            ),
        ),
        (
            "链路 edge:01",
            StatusRequest(view="owner", selector="edge:01", owner_type="edge"),
        ),
        (
            "资源 公开宿主 7d",
            StatusRequest(view="resource", selector="公开宿主", range_name="7d"),
        ),
        ("消息 30d", StatusRequest(view="messages", range_name="30d")),
        (
            "事故 已恢复",
            StatusRequest(view="incidents", incident_status="resolved"),
        ),
        ("事故 全部", StatusRequest(view="incidents", incident_status="all")),
        ("帮助", StatusRequest(view="help")),
    ],
)
def test_parse_status_request(argument, expected):
    assert parse_status_request(argument) == expected


@pytest.mark.parametrize(
    "argument",
    [
        "未知参数",
        "节点",
        "链路 七七 ->",
        "消息 七七",
        "事故 不知道",
        "本机 多余",
    ],
)
def test_parse_status_request_rejects_invalid_syntax(argument):
    with pytest.raises(CommandParseError, match="PicStatus 运行状态参数"):
        parse_status_request(argument)
