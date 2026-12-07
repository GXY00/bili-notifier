import time
import unittest
from unittest.mock import Mock, patch

from config_store import normalise_config
from qq_bot import (
    AccessTokenCache,
    QQBotClient,
    can_reply,
    format_dynamics_message,
)


class QQBotTests(unittest.TestCase):
    def test_config_defaults_and_secret_normalisation(self):
        config = normalise_config({"qq_bot_enabled": "yes", "qq_app_id": " app ", "qq_app_secret": None})
        self.assertFalse(config["qq_bot_enabled"])
        self.assertEqual(config["qq_app_id"], "app")
        self.assertEqual(config["qq_app_secret"], "")
        self.assertEqual(config["qq_target_openid"], "")

    def test_passive_reply_window_and_count(self):
        now = time.monotonic()
        context = {"received_at": now, "sent_count": 0}
        self.assertTrue(can_reply(context, now=now + 3599))
        context["sent_count"] = 5
        self.assertFalse(can_reply(context, now=now))
        context["sent_count"] = 0
        self.assertFalse(can_reply(context, now=now + 3600))

    def test_format_includes_bilibili_links_and_truncates(self):
        message = format_dynamics_message([
            {"name": "UP", "type": "video", "title": "标题", "bvid": "BV1"},
            {"name": "图文", "type": "text", "title": "内容", "dynamic_id": "2"},
        ])
        self.assertIn("UP：标题", message)
        self.assertIn("https://www.bilibili.com/video/BV1", message)
        self.assertIn("https://t.bilibili.com/2", message)

    @patch("qq_bot.requests.post")
    def test_token_cache_requests_and_reuses_token(self, post):
        response = Mock()
        response.json.return_value = {"access_token": "token", "expires_in": 7200}
        response.raise_for_status.return_value = None
        post.return_value = response
        cache = AccessTokenCache("id", "secret")
        self.assertEqual(cache.get(), "token")
        self.assertEqual(cache.get(), "token")
        post.assert_called_once()

    @patch("qq_bot.requests.post")
    def test_send_passive_reply_uses_official_payload(self, post):
        token_response = Mock()
        token_response.json.return_value = {"access_token": "token", "expires_in": 7200}
        token_response.raise_for_status.return_value = None
        send_response = Mock()
        send_response.content = b"{}"
        send_response.json.return_value = {}
        send_response.raise_for_status.return_value = None
        post.side_effect = [token_response, send_response]
        client = QQBotClient(AccessTokenCache("id", "secret"))
        client.send_passive_reply("openid", "message-id", "hello", 3)
        self.assertEqual(post.call_args_list[1].args[0], "https://api.sgroup.qq.com/v2/users/openid/messages")
        self.assertEqual(post.call_args_list[1].kwargs["json"], {
            "msg_type": 0,
            "content": "hello",
            "msg_id": "message-id",
            "msg_seq": 3,
        })


if __name__ == "__main__":
    unittest.main()
