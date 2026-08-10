from __future__ import annotations

import argparse
import asyncio
import sys
from copy import deepcopy
from pathlib import Path

import nonebot

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
nonebot.init(driver="~fastapi", render_backend="playwright")
assert nonebot.load_plugin("nonebot_plugin_picstatus_ng")

from nonebot_plugin_picstatus_ng.bg_provider import BgBytesData
from nonebot_plugin_picstatus_ng.config import DEFAULT_BG_PATH
from nonebot_plugin_picstatus_ng.templates import (
    load_builtin_templates,
    loaded_templates,
)
from nonebot_plugin_picstatus_ng.templates.default import (
    template_config,
)
from tests.test_templates import all_views, local_data, meta


def preview_views() -> dict[str, dict]:
    views = all_views()
    unknown = deepcopy(views[0])
    for node in unknown["graph"]["nodes"]:
        node["status"] = "unknown"
        for probe in node["probes"]:
            probe["status"] = "unknown"
            probe["latency_ms"] = None
    for edge in unknown["graph"]["edges"]:
        edge["status"] = "unknown"
    unknown["graph"]["summary"] = {
        **unknown["graph"]["summary"],
        "status": "unknown",
        "online": 0,
        "degraded": 0,
        "offline": 0,
        "unknown": len(unknown["graph"]["nodes"]),
    }
    unknown["meta"] = meta()
    return {
        "overview-compact-34": views[0],
        "topology-compact-34": views[1],
        "topology-full-68": views[2],
        "node-history-stale": views[4],
        "resources-24h": views[5],
        "messages-24h": views[6],
        "incidents-all": views[7],
        "edge-detail": views[8],
        "overview-all-unknown": unknown,
        "qweb-timeout-local-fallback": views[-2],
    }


async def render(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    load_builtin_templates()
    renderer = loaded_templates["default"].renderer
    template_config.ps_default_pic_format = "jpeg"
    background = BgBytesData(DEFAULT_BG_PATH.read_bytes(), "image/webp")
    for name, view in preview_views().items():
        image = await renderer(collected=local_data(view), bg=background)
        target = output / f"{name}.jpg"
        target.write_bytes(image)
        print(f"{target} ({len(image)} bytes)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Render sanitized QWeb card previews")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("previews/qweb"),
        help="preview output directory",
    )
    args = parser.parse_args()
    asyncio.run(render(args.output))


if __name__ == "__main__":
    main()
