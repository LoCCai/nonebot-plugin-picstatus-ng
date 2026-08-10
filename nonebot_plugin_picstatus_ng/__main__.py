import asyncio

from cookit.loguru import warning_suppress
from cookit.nonebot.alconna import extract_reply_msg
from nonebot import logger, on_command
from nonebot.adapters import Bot as BaseBot
from nonebot.adapters import Event as BaseEvent
from nonebot.adapters import Message as BaseMessage
from nonebot.matcher import current_bot, current_event, current_matcher
from nonebot.params import CommandArg
from nonebot.permission import SUPERUSER
from nonebot.rule import to_me
from nonebot.typing import T_State
from nonebot_plugin_alconna.uniseg import Image, OriginalUniMsg, UniMessage, image_fetch

from .bg_provider import BgBytesData, bg_preloader
from .collectors import collect_all
from .commands import HELP_TEXT, CommandParseError, parse_status_request
from .config import config
from .misc_statistics import bot_avatar_cache, bot_info_cache, cache_bot_avatar
from .qweb import SelectorError, build_qweb_view
from .templates import render_current_template

_cmd, *_alias = config.ps_command
stat_matcher = on_command(
    _cmd,
    aliases=set(_alias),
    rule=to_me() if config.ps_need_at else None,
    permission=SUPERUSER if config.ps_only_su else None,
)


async def get_pic_from_msg(msg: UniMessage) -> BgBytesData | None:
    msg = r if ((r := extract_reply_msg(msg)) and Image in r) else msg
    if Image not in msg:
        return None
    img = msg[Image, 0]
    data = await image_fetch(
        current_event.get(),
        current_bot.get(),
        current_matcher.get().state,
        img,
    )
    if not data:
        return None
    return BgBytesData(data=data, mime=img.mimetype or "image")


@stat_matcher.handle()
async def _(
    bot: BaseBot,
    event: BaseEvent,
    state: T_State,
    msg: OriginalUniMsg,
    arg: BaseMessage = CommandArg(),  # noqa: B008 - NoneBot dependency marker
):
    try:
        request = parse_status_request(arg.extract_plain_text())
    except CommandParseError as exc:
        await UniMessage(str(exc)).send(reply_to=config.ps_reply_target)
        return
    if request.view == "help":
        await UniMessage(HELP_TEXT).send(reply_to=config.ps_reply_target)
        return

    if (
        (bot.self_id not in bot_avatar_cache)
        and (info := bot_info_cache.get(bot.self_id))
        and info.avatar
    ):
        await cache_bot_avatar(info.avatar, bot, event, state)

    async def get_bg():
        with warning_suppress("Failed to fetch image from user message"):
            if bg := await get_pic_from_msg(msg):
                return bg
        return await bg_preloader.get()

    try:
        bg, collected, qweb_view = await asyncio.gather(
            get_bg(),
            collect_all(),
            build_qweb_view(request),
        )
        collected["qweb_view"] = qweb_view
        collected["status_request"] = request
        ret = await render_current_template(collected=collected, bg=bg)
    except SelectorError as exc:
        await UniMessage(str(exc)).send(reply_to=config.ps_reply_target)
        return
    except Exception:  # noqa: BLE001 - matcher must convert render failures to a reply
        logger.exception("获取运行状态图失败")
        await UniMessage("获取运行状态图片失败，请检查后台输出").send(
            reply_to=config.ps_reply_target,
        )
    else:
        await UniMessage.image(raw=ret).send(reply_to=config.ps_reply_target)
