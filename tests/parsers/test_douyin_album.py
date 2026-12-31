"""抖音分享文本到 OneBot 合并转发的离线回归测试。"""

from pathlib import Path

import httpx
import respx
import pytest
from msgspec import json
from nonebot import require, get_adapter
from nonebot.matcher import current_bot
from nonebot.adapters.onebot.v11 import Bot, Adapter


@pytest.mark.parametrize(
    ("clip_types", "expected"),
    [
        ((5, 5, 5, 5), ["video"] * 4),
        ((5, 2, 5, None), ["video", "image", "video", "image"]),
        ((5,), ["video"]),
    ],
)
async def test_douyin_album_delivery(
    clip_types: tuple[int | None, ...],
    expected: list[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
) -> None:
    """每张实况只贡献一个预览和一个合集中可播放的视频节点。"""
    plugin = require("nonebot_plugin_parser")
    parser = plugin.parsers.DouyinParser()
    fixture = Path(__file__).with_name("douyin_live_photo.json")
    response = plugin.parsers.douyin.decoder.decode(fixture.read_bytes())
    aweme = response.aweme_detail
    assert aweme.images
    aweme.images = aweme.images[: len(clip_types)]
    for image, clip_type in zip(aweme.images, clip_types, strict=True):
        image.clip_type = clip_type

    monkeypatch.setattr(parser.downloader, "cache_dir", tmp_path)
    respx_mock.get("https://v.douyin.com/7YgZCm2p2PE").respond(
        302, headers={"Location": f"https://www.iesdouyin.com/share/slides/{aweme.aweme_id}/"}
    )
    respx_mock.get("https://www.douyin.com/aweme/v1/web/aweme/detail/").mock(
        return_value=httpx.Response(200, content=json.encode(response))
    )
    respx_mock.get(host="example.com").respond(content=b"image")
    respx_mock.get(host="aweme.snssdk.com").respond(content=b"video")

    share = r"0.25 这组照片看起来矮嘟嘟的  https\://v.douyin.com/7YgZCm2p2PE/ 复制此链接，打开抖音搜索"
    result = await parser.parse(*parser.search_url(share))
    await result.ensure_downloads_complete(suppress_errors=False)
    assert len(result.all_grid_images) == len(expected)
    assert result.video is None

    bot = Bot(get_adapter(Adapter), "123456")
    token = current_bot.set(bot)
    try:
        renderer = plugin.renders.DefaultRenderer(result)
        summary, album = [await message.export(bot=bot) async for message in renderer.render_messages()]
    finally:
        current_bot.reset(token)

    assert summary
    assert all(node.type == "node" for node in album)
    assert [[seg.type for seg in node.data["content"]] for node in album] == [[kind] for kind in expected]


async def test_missing_live_video_keeps_static_images_in_order(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
) -> None:
    """跳过缺少视频的实况项，关闭合并转发时按原顺序直接发送前后两张静态图。"""
    plugin = require("nonebot_plugin_parser")
    parser = plugin.parsers.DouyinParser()
    fixture = Path(__file__).with_name("douyin_live_photo.json")
    response = plugin.parsers.douyin.decoder.decode(fixture.read_bytes())
    aweme = response.aweme_detail
    assert aweme.images
    aweme.images = aweme.images[:3]
    first, incomplete, last = aweme.images
    first.clip_type = last.clip_type = 2
    incomplete.clip_type = 5
    incomplete.video = None

    monkeypatch.setattr(parser.downloader, "cache_dir", tmp_path)
    monkeypatch.setattr(plugin.pconfig, "parser_need_forward_contents", False)
    monkeypatch.setattr(plugin.pconfig, "parser_use_base64", False)
    respx_mock.get("https://www.douyin.com/aweme/v1/web/aweme/detail/").respond(content=json.encode(response))
    respx_mock.get(host="example.com").respond(content=b"image")

    result = await parser.parse_aweme(aweme.aweme_id)
    await result.ensure_downloads_complete(suppress_errors=False)
    renderer = plugin.renders.DefaultRenderer(result)
    bot = Bot(get_adapter(Adapter), "123456")
    (message,) = [await msg.export(bot=bot) async for msg in renderer.render_contents()]

    expected = [(tmp_path / plugin.utils.generate_file_name(img.url_list[-1])).as_uri() for img in (first, last)]
    assert [seg.type for seg in message] == ["image", "image"]
    assert [seg.data["file"] for seg in message] == expected
