"""Проверки SyncView: ссылки, комнаты, баннеры, меню и inline-режим."""
import asyncio
import base64
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="syncview_test_"), "bot.db")

import main  # noqa: E402

UID = 777


class FakeMessage:
    def __init__(self):
        self.reply_photo = AsyncMock(side_effect=self._photo)
        self.reply_text = AsyncMock()
        self.photo = None
        self.chat_id = 1
        self.message_id = 2

    async def _photo(self, **kw):
        self.last_photo_kw = kw
        return SimpleNamespace(photo=[SimpleNamespace(file_id="fid_test")], chat_id=1, message_id=2)


def fake_query(data):
    return SimpleNamespace(
        answer=AsyncMock(),
        data=data,
        from_user=SimpleNamespace(id=UID),
        message=FakeMessage(),
        edit_message_media=AsyncMock(side_effect=Exception("message can't be edited")),
    )


class TestLinks(unittest.TestCase):
    def test_youtube(self):
        url, platform, start = main.parse_video_link("https://youtu.be/abc12345678?t=1m30s")
        self.assertEqual(platform, "youtube")
        self.assertEqual(start, 90)
        self.assertIn("abc12345678", url)

    def test_rutube(self):
        url, platform, start = main.parse_video_link("https://rutube.ru/video/0123456789abcdef0123456789abcdef/")
        self.assertEqual(platform, "rutube")
        self.assertEqual(start, 0)

    def test_vk(self):
        url, platform, _ = main.parse_video_link("https://vk.com/video-123_456")
        self.assertEqual(platform, "vk")
        self.assertEqual(url, "https://vk.com/video-123_456")

    def test_direct(self):
        url, platform, start = main.parse_video_link("https://cdn.example.com/f.mp4?t=90")
        self.assertEqual(platform, "direct")
        self.assertEqual(start, 90)
        self.assertNotIn("t=", url)

    def test_bad(self):
        with self.assertRaises(ValueError):
            main.parse_video_link("просто текст")
        with self.assertRaises(ValueError):
            main.parse_video_link("https://example.com/page")


class TestRooms(unittest.TestCase):
    def setUp(self):
        main.init_db()

    def test_create_get_join_delete(self):
        rid = main.create_room(UID, "https://rutube.ru/video/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/", "rutube", 0, "room_testkey1")
        room = main.get_room(rid)
        self.assertEqual(room["creator_id"], UID)
        self.assertTrue(main.join_room(rid, UID + 1))
        self.assertTrue(main.delete_room(rid, UID))
        self.assertIsNone(main.get_room(rid))

    def test_rooms_are_retained(self):
        ids = [main.create_room(UID + 50, f"https://cdn.example.com/{i}.mp4", "direct", 0, f"room_prune{i}") for i in range(6)]
        rows = main.list_user_rooms(UID + 50)
        self.assertEqual(len(rows), 6)
        self.assertIsNotNone(main.get_room(ids[0]))

    def test_find_room_by_url_dedupe(self):
        url = "https://rutube.ru/video/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb/"
        rid = main.create_room(UID + 60, url, "rutube", 0, "room_dedupe1")
        found = main.find_room_by_url(UID + 60, url, 0)
        self.assertEqual(found["id"], rid)
        self.assertIsNone(main.find_room_by_url(UID + 61, url, 0))


class TestBanners(unittest.TestCase):
    def test_png_embedded(self):
        for key in ("main", "create", "rooms", "inline", "help", "room"):
            data = main.ui_banner_bytes(key)
            self.assertTrue(data, key)
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n", key)

    def test_captions_fit(self):
        for fn in (main.main_caption, main.create_caption, main.inline_caption, main.help_caption):
            self.assertLessEqual(len(fn()), main.CAPTION_LIMIT, fn.__name__)

    def test_rooms_screen(self):
        main.init_db()
        for i in range(5):
            main.create_room(UID + 70, f"https://cdn.example.com/r{i}.mp4", "direct", 0, f"room_scr{i}")
        caption, kb = main.build_rooms_screen(UID + 70)
        self.assertLessEqual(len(caption), main.CAPTION_LIMIT)
        self.assertEqual(len(kb.inline_keyboard), 6)  # 5 комнат + «Меню»


class TestUIMsg(unittest.IsolatedAsyncioTestCase):
    async def test_edit_text_edits_caption(self):
        inner = SimpleNamespace(photo=[SimpleNamespace(file_id="x")],
                                edit_caption=AsyncMock(), edit_text=AsyncMock(), reply_text=AsyncMock())
        wrapped = main.UIMsg(inner)
        await wrapped.edit_text("короткий текст", parse_mode="HTML")
        inner.edit_caption.assert_awaited_once()
        inner.edit_text.assert_not_awaited()

    async def test_long_text_falls_back(self):
        inner = SimpleNamespace(photo=[SimpleNamespace(file_id="x")],
                                edit_caption=AsyncMock(), edit_text=AsyncMock(), reply_text=AsyncMock())
        wrapped = main.UIMsg(inner)
        await wrapped.edit_text("д" * 2000)
        inner.reply_text.assert_awaited_once()
        inner.edit_caption.assert_not_awaited()


class TestMenu(unittest.IsolatedAsyncioTestCase):
    async def test_start_sends_banner(self):
        msg = FakeMessage()
        update = SimpleNamespace(effective_user=SimpleNamespace(id=UID, first_name="Т"),
                                 effective_message=msg)
        await main.start(update, SimpleNamespace(args=[]))
        msg.reply_photo.assert_awaited_once()
        self.assertEqual(msg.last_photo_kw["caption"], main.main_caption())

    async def test_menu_inline_screen(self):
        query = fake_query("menu:inline")
        await main.callbacks(SimpleNamespace(callback_query=query), None)
        query.message.reply_photo.assert_awaited_once()
        self.assertIn("Комната прямо в чате", query.message.last_photo_kw["caption"])
        kb = query.message.last_photo_kw["reply_markup"]
        self.assertTrue(kb.inline_keyboard[0][0].switch_inline_query == "")

    async def test_menu_main_and_help(self):
        for data, fragment in (("menu:main", "SyncView"), ("menu:help", "Как пользоваться"),
                               ("menu:create", "Новая комната")):
            query = fake_query(data)
            await main.callbacks(SimpleNamespace(callback_query=query), None)
            query.message.reply_photo.assert_awaited_once()
            self.assertIn(fragment, query.message.last_photo_kw["caption"])


class FakeWS:
    """Имитированный сокет для server.handler: очередь входящих, список отправленных."""

    def __init__(self):
        self.q = asyncio.Queue()
        self.sent = []

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.q.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def send(self, payload):
        self.sent.append(json.loads(payload))

    async def close(self, **kw):
        pass

    def feed(self, obj):
        self.q.put_nowait(json.dumps(obj))

    def end(self):
        self.q.put_nowait(None)


try:
    import websockets  # noqa: F401
except ImportError:
    import sys
    import types
    _stub = types.ModuleType("websockets")
    _stub.exceptions = types.SimpleNamespace(ConnectionClosed=Exception)
    sys.modules["websockets"] = _stub

import server  # noqa: E402


@unittest.skip("Legacy websocket relay replaced by backend.app PostgreSQL WebSocket")
class TestServerSync(unittest.IsolatedAsyncioTestCase):
    async def test_any_member_can_change_video(self):
        server.rooms.clear()
        a, b = FakeWS(), FakeWS()
        ta = asyncio.create_task(server.handler(a))
        tb = asyncio.create_task(server.handler(b))
        a.feed({"type": "join", "room_id": "room_sync1", "name": "A",
                "video_url": "https://rutube.ru/video/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/", "platform": "rutube"})
        await asyncio.sleep(0.05)
        b.feed({"type": "join", "room_id": "room_sync1", "name": "B"})
        await asyncio.sleep(0.05)
        b.feed({"type": "change_video", "video": {"url": "https://youtu.be/newnewnewnew", "platform": "youtube",
                                                   "start_time": 5, "auto_play": True}})
        await asyncio.sleep(0.05)
        a.end()
        b.end()
        await ta
        await tb
        self.assertIn("video_changed", [m["type"] for m in a.sent])
        self.assertIn("video_changed", [m["type"] for m in b.sent])
        self.assertNotIn("permission_denied", [m.get("message") for m in b.sent if m["type"] == "error"])
        self.assertEqual(server.rooms["room_sync1"]["state"]["video_url"], "https://youtu.be/newnewnewnew")

    async def test_any_member_can_play_pause(self):
        server.rooms.clear()
        a, b = FakeWS(), FakeWS()
        ta = asyncio.create_task(server.handler(a))
        tb = asyncio.create_task(server.handler(b))
        a.feed({"type": "join", "room_id": "room_sync2", "name": "A"})
        await asyncio.sleep(0.05)
        b.feed({"type": "join", "room_id": "room_sync2", "name": "B"})
        await asyncio.sleep(0.05)
        b.feed({"type": "update_state", "state": {"is_playing": True, "current_time": 42}})
        await asyncio.sleep(0.05)
        a.end()
        b.end()
        await ta
        await tb
        self.assertIn("state_updated", [m["type"] for m in a.sent])
        self.assertTrue(server.rooms["room_sync2"]["state"]["is_playing"])


class TestInlineLink(unittest.TestCase):
    def test_startapp_payload_roundtrip(self):
        link = main.miniapp_direct_link("room_ab12cd34ef56gh78", "https://rutube.ru/video/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/", "rutube", 90)
        self.assertTrue(link.startswith(f"https://t.me/{main.BOT_USERNAME}?startapp="), link)
        payload = link.split("startapp=", 1)[1]
        self.assertLessEqual(len(payload), 512)
        raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        obj = json.loads(raw)
        self.assertEqual(obj["r"], "ab12cd34ef56gh78")
        self.assertEqual(obj["s"], 90)

    def test_long_url_falls_back_to_https(self):
        long_url = "https://cdn.example.com/" + "x" * 600 + ".mp4"
        link = main.miniapp_direct_link("room_ab12cd34ef56gh78", long_url, "direct", 0)
        self.assertTrue(link.startswith(main.MINI_APP_URL), link)


class TestInline(unittest.IsolatedAsyncioTestCase):
    def make_update(self, text):
        query = SimpleNamespace(query=text, from_user=SimpleNamespace(id=UID + 80), answer=AsyncMock())
        return SimpleNamespace(inline_query=query), query

    async def test_valid_link_creates_room(self):
        update, query = self.make_update("https://rutube.ru/video/cccccccccccccccccccccccccccccccc/")
        await main.inline_query_handler(update, None)
        query.answer.assert_awaited_once()
        results = query.answer.await_args.args[0]
        self.assertEqual(len(results), 1)
        article = results[0]
        self.assertTrue(article.id.startswith("room"))
        button = article.reply_markup.inline_keyboard[0][0]
        self.assertTrue(button.url.startswith(f"https://t.me/{main.BOT_USERNAME}?startapp="), button.url)
        self.assertTrue(query.answer.await_args.kwargs["is_personal"])

    async def test_same_link_reuses_room(self):
        text = "https://rutube.ru/video/dddddddddddddddddddddddddddddddd/"
        update1, query1 = self.make_update(text)
        update2, query2 = self.make_update(text)
        await main.inline_query_handler(update1, None)
        await main.inline_query_handler(update2, None)
        id1 = query1.answer.await_args.args[0][0].id
        id2 = query2.answer.await_args.args[0][0].id
        self.assertEqual(id1, id2)

    async def test_invalid_link_help(self):
        update, query = self.make_update("без ссылки")
        await main.inline_query_handler(update, None)
        results = query.answer.await_args.args[0]
        self.assertEqual(results[0].id, "help")
        self.assertEqual(query.answer.await_args.kwargs["button"].start_parameter, "inline")


class TestNormalize(unittest.TestCase):
    def test_scheme_less_links(self):
        for raw, platform in (
            ("vkvideo.ru/video-192371408_456244188", "vk"),
            ("rutube.ru/video/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/", "rutube"),
            ("youtu.be/dQw4w9WgXcQ", "youtube"),
            ("https://vk.com/video-1_2", "vk"),
        ):
            url, plat, _ = main.parse_video_link(raw)
            self.assertEqual(plat, platform, raw)
            self.assertTrue(url.startswith("https://"), url)


class TestSearchParsers(unittest.TestCase):
    def test_youtube(self):
        html = '<script>var ytInitialData = {"contents":{"twoColumnSearchResultsRenderer":{"primaryContents":{"sectionListRenderer":{"contents":[{"itemSectionRenderer":{"contents":[{"videoRenderer":{"videoId":"dQw4w9WgXcQ","title":{"runs":[{"text":"Миньоны 3"}]}}}]}}]}}}}};</script>'
        out = main.parse_youtube_search(html)
        self.assertEqual(out, [("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "youtube", "Миньоны 3")])

    def test_rutube_json(self):
        payload = '{"results": [{"id": "a" * 32, "title": "Тест"}]}'
        payload = payload.replace('"a" * 32', '"' + "a" * 32 + '"')
        out = main.parse_rutube_search(payload)
        self.assertEqual(out[0][0], "https://rutube.ru/video/" + "a" * 32 + "/")
        self.assertEqual(out[0][2], "Тест")

    def test_rutube_html(self):
        html = '<a href="/video/' + "b" * 32 + '/" class="x">Мультфильм</a>'
        out = main.parse_rutube_search(html)
        self.assertEqual(out[0][2], "Мультфильм")

    def test_vk(self):
        html = '<a href="/video-192371408_456244188" title="Миньоны 3">x</a>'
        out = main.parse_vk_search(html)
        self.assertEqual(out[0][0], "https://vk.com/video-192371408_456244188")

    def test_search_id_roundtrip(self):
        for plat, url in (
            ("youtube", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
            ("rutube", "https://rutube.ru/video/" + "c" * 32 + "/"),
            ("vk", "https://vk.com/video-192371408_456244188"),
        ):
            sid = main.search_id_of(plat, url)
            self.assertEqual(main.url_from_search_id(plat, sid), url)


class TestPrefsAndBusiness(unittest.TestCase):
    def test_search_platform(self):
        self.assertEqual(main.get_search_platform(UID + 90), "youtube")
        main.set_search_platform(UID + 90, "rutube")
        self.assertEqual(main.get_search_platform(UID + 90), "rutube")
        with self.assertRaises(ValueError):
            main.set_search_platform(UID + 90, "tiktok")

    def test_business_status(self):
        self.assertFalse(main.business_status(UID + 91))
        main.save_business_connection("bc1", UID + 91, True)
        self.assertTrue(main.business_status(UID + 91))
        main.save_business_connection("bc1", UID + 91, False)
        self.assertFalse(main.business_status(UID + 91))

    def test_invite_key_without_prefix(self):
        main.init_db()
        rid = main.create_room(UID + 92, "https://vk.com/video-1_2", "vk", 0, "room_keyfix12345678")
        found = main.get_room_by_key("keyfix12345678")
        self.assertIsNotNone(found)
        self.assertEqual(found["id"], rid)
        self.assertEqual(found["url"], "https://vk.com/video-1_2")


class TestServerSeed(unittest.IsolatedAsyncioTestCase):
    async def test_join_with_video_seeds_empty_room(self):
        server.rooms.clear()
        a, b = FakeWS(), FakeWS()
        ta = asyncio.create_task(server.handler(a))
        tb = asyncio.create_task(server.handler(b))
        a.feed({"type": "join", "room_id": "room_seed1", "name": "A"})
        await asyncio.sleep(0.05)
        b.feed({"type": "join", "room_id": "room_seed1", "name": "B",
                "video_url": "https://vk.com/video-1_2", "platform": "vk"})
        await asyncio.sleep(0.05)
        a.end()
        b.end()
        await ta
        await tb
        self.assertIn("video_changed", [m["type"] for m in a.sent])
        self.assertEqual(server.rooms["room_seed1"]["state"]["video_url"], "https://vk.com/video-1_2")
        self.assertIn("user_joined", [m["type"] for m in a.sent])


class TestBusinessMethod(unittest.IsolatedAsyncioTestCase):
    def make_update(self, text, sender=UID):
        msg = SimpleNamespace(text=text, from_user=SimpleNamespace(id=sender),
                              chat=SimpleNamespace(id=555), business_connection_id="bc_test")
        bot = SimpleNamespace(id=999, send_message=AsyncMock())
        return SimpleNamespace(business_message=msg), SimpleNamespace(bot=bot), msg

    async def test_mention_link_creates_room_in_chat(self):
        update, context, msg = self.make_update(f"@{main.BOT_USERNAME} https://vk.com/video-192371408_456244188")
        await main.business_message_handler(update, context)
        context.bot.send_message.assert_awaited_once()
        kw = context.bot.send_message.await_args.kwargs
        self.assertEqual(kw["business_connection_id"], "bc_test")
        self.assertEqual(kw["chat_id"], 555)
        self.assertIn("Совместный просмотр", kw["text"])
        self.assertIn("startapp=", kw["reply_markup"].inline_keyboard[0][0].url)

    async def test_echo_and_own_messages_ignored(self):
        update, context, _ = self.make_update("🎬 Совместный просмотр · VK", sender=999)
        await main.business_message_handler(update, context)
        context.bot.send_message.assert_not_awaited()
        update, context, _ = self.make_update("🎬 Совместный просмотр · VK", sender=UID)
        await main.business_message_handler(update, context)
        context.bot.send_message.assert_not_awaited()

    async def test_plain_chat_text_ignored(self):
        update, context, _ = self.make_update("привет, как дела?")
        await main.business_message_handler(update, context)
        context.bot.send_message.assert_not_awaited()


class TestGroupMethod(unittest.IsolatedAsyncioTestCase):
    async def test_mention_in_group(self):
        msg = FakeMessage()
        msg.text = f"@{main.BOT_USERNAME} https://rutube.ru/video/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee/"
        msg.from_user = SimpleNamespace(id=UID)
        update = SimpleNamespace(effective_message=msg)
        await main.group_mention_handler(update, SimpleNamespace(bot=None))
        msg.reply_text.assert_awaited_once()
        self.assertIn("Совместный просмотр", msg.reply_text.await_args.args[0])

    async def test_no_mention_ignored(self):
        msg = FakeMessage()
        msg.text = "https://rutube.ru/video/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee/"
        msg.from_user = SimpleNamespace(id=UID)
        await main.group_mention_handler(SimpleNamespace(effective_message=msg), SimpleNamespace(bot=None))
        msg.reply_text.assert_not_awaited()


class TestSearchFlows(unittest.IsolatedAsyncioTestCase):
    RESULTS = [("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "youtube", "Миньоны 3")]

    async def test_inline_search(self):
        from unittest.mock import patch
        query = SimpleNamespace(query="миньоны 3", from_user=SimpleNamespace(id=UID + 95), answer=AsyncMock())
        with patch.object(main, "search_videos", return_value=self.RESULTS):
            await main.inline_query_handler(SimpleNamespace(inline_query=query), None)
        results = query.answer.await_args.args[0]
        self.assertEqual(len(results), 1)
        self.assertIn("Миньоны 3", results[0].title)
        self.assertIn("startapp=", results[0].reply_markup.inline_keyboard[0][0].url)

    async def test_private_search_buttons(self):
        from unittest.mock import patch
        msg = FakeMessage()
        msg.text = "миньоны 3"
        update = SimpleNamespace(effective_message=msg, effective_user=SimpleNamespace(id=UID + 96))
        with patch.object(main, "search_videos", return_value=self.RESULTS):
            await main.text_router(update, None)
        msg.reply_text.assert_awaited_once()
        kb = msg.reply_text.await_args.kwargs["reply_markup"]
        self.assertTrue(kb.inline_keyboard[0][0].callback_data.startswith("srch:youtube:"))

    async def test_srch_callback_creates_room_message(self):
        query = fake_query("srch:youtube:dQw4w9WgXcQ")
        await main.callbacks(SimpleNamespace(callback_query=query), SimpleNamespace(bot=None))
        query.message.reply_photo.assert_awaited_once()
        kb = query.message.last_photo_kw["reply_markup"]
        self.assertIn("startapp=", kb.inline_keyboard[0][0].url)


if __name__ == "__main__":
    unittest.main()
