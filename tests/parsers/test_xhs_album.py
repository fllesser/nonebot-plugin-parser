"""验证小红书两种页面的媒体解析和 OneBot 消息顺序。"""

from pathlib import Path

import respx
import pytest
from nonebot import require, get_adapter
from nonebot.matcher import current_bot
from nonebot.adapters.onebot.v11 import Bot, Adapter

NOTE_ID = "6b35e64f00000000160096dd"
MEDIA = "https://media.example.com"
VIDEO = '"video":{"media":{"stream":{"h264":[{"masterUrl":"https://media.example.com/video.mp4","duration":100009}]}}}'


def note_html(*, mobile: bool, video: bool, count: int) -> str:
    """构造包含不同封面地址的网页或移动端分享页。"""
    images = ",".join(f'{{"url":"{MEDIA}/{i}.jpg","urlDefault":"{MEDIA}/{i}.jpg"}}' for i in range(count))
    note = (
        '{"title":"穿搭总结","desc":"分享","time":1000,"lastUpdateTime":1000,'
        f'"user":{{"nickname":"作者","nickName":"作者","avatar":"{MEDIA}/avatar.jpg"}},'
        f'"imageList":[{images}],' + (f'"type":"video",{VIDEO}' if video else '"type":"normal"') + "}"
    )
    if mobile:
        preload = f'{{"title":"","desc":"","imagesList":[{{"url":"{MEDIA}/cover.jpg"}}]}}'
        state = f'{{"noteData":{{"data":{{"noteData":{note}}},"normalNotePreloadData":{preload}}}}}'
    else:
        state = f'{{"note":{{"noteDetailMap":{{"{NOTE_ID}":{{"note":{note}}}}}}}}}'
    return f"<script>window.__INITIAL_STATE__={state}</script>"


@pytest.mark.parametrize("mobile", [False, True], ids=["explore", "discovery"])
@pytest.mark.parametrize(("video", "count"), [(True, 51), (True, 2), (True, 1), (False, 3)])
async def test_note_delivery(
    mobile: bool,
    video: bool,
    count: int,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
) -> None:
    """验证封面只用于总览，视频独立发送，所有附图按原顺序转发。"""
    plugin = require("nonebot_plugin_parser")
    parser = plugin.parsers.XiaoHongShuParser()
    monkeypatch.setattr(parser.downloader, "cache_dir", tmp_path)
    monkeypatch.setattr(plugin.pconfig, "parser_use_base64", False)
    monkeypatch.setattr(plugin.pconfig, "parser_need_forward_contents", not video)
    url = f"https://www.xiaohongshu.com/discovery/item/{NOTE_ID}?source=share"
    page = url.replace("discovery/item", "explore")
    if mobile:
        respx_mock.get(page).respond(302)
        page = url
    respx_mock.get(page).respond(text=note_html(mobile=mobile, video=video, count=count))
    respx_mock.get(host="media.example.com").respond(content=b"media")

    result = await parser.parse(*parser.search_url(url))
    await result.ensure_downloads_complete(suppress_errors=False)
    bot = Bot(get_adapter(Adapter), "123456")
    token = current_bot.set(bot)
    try:
        renderer = plugin.renders.DefaultRenderer(result)
        summary, *messages = [await msg.export(bot=bot) async for msg in renderer.render_messages()]
    finally:
        current_bot.reset(token)

    def image_uri(name: str) -> str:
        """返回下载器为指定测试图片生成的本地 URI。"""
        return (tmp_path / plugin.utils.generate_file_name(f"{MEDIA}/{name}.jpg")).as_uri()

    if video:
        assert result.video is not None
        assert [seg.data["file"] for seg in summary if seg.type == "image"] == [image_uri("cover" if mobile else "0")]
        assert [seg.type for seg in messages.pop(0)] == ["video"]

    expected = [image_uri(str(i)) for i in range(1 if video else 0, count)]
    if not expected:
        assert not messages
        return

    (album,) = messages
    assert all(node.type == "node" for node in album)
    assert [[seg.data["file"] for seg in node.data["content"]] for node in album] == [[uri] for uri in expected]
