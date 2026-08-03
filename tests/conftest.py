import nonebot

nonebot.init(driver="~fastapi")
assert nonebot.load_plugin("nonebot_plugin_picstatus_ng")
