import time
import unittest
from queue import Queue
from unittest.mock import Mock, patch

from config_store import normalise_config
from qq_bot import (
    AccessTokenCache,
    QQBotClient,
    can_reply,
    format_dynamics_message,
)

with patch("crash_logging.install_crash_logging"):
    import gui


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

    def test_test_notification_builds_explicit_fake_dynamic(self):
        window = Mock()
        window.has_unsaved_settings.return_value = False
        window.config = {"qq_bot_enabled": True}
        window.qq_token_cache = object()
        window.qq_gateway_ready = True
        window.qq_reply_context = {
            "received_at": time.monotonic(),
            "sent_count": 0,
        }

        gui.BilibiliMonitorApp.test_qq_notification(window)

        window.notify_qq.assert_called_once()
        dynamics, = window.notify_qq.call_args.args
        self.assertEqual(dynamics, [{
            "name": "QQ Bot 测试",
            "type": "video",
            "title": "QQ Bot 测试动态（非真实更新）",
            "bvid": "BV_TEST_ONLY",
        }])
        self.assertEqual(window.notify_qq.call_args.kwargs, {"result_prefix": "QQ 测试通知"})

    def test_test_notification_requires_gateway_authentication(self):
        window = Mock()
        window._report_qq_test_failure.side_effect = lambda message: gui.BilibiliMonitorApp._report_qq_test_failure(window, message)
        window.has_unsaved_settings.return_value = False
        window.config = {"qq_bot_enabled": True}
        window.qq_token_cache = object()
        window.qq_gateway_ready = False
        window.qq_reply_context = {"received_at": time.monotonic(), "sent_count": 0}

        gui.BilibiliMonitorApp.test_qq_notification(window)

        window.notify_qq.assert_not_called()
        window.write_log.assert_called_once_with("QQ 测试通知未发送：QQ Bot 尚未完成 Gateway 鉴权")

    def test_test_notification_rejects_unsaved_settings(self):
        window = Mock()
        window._report_qq_test_failure.side_effect = lambda message: gui.BilibiliMonitorApp._report_qq_test_failure(window, message)
        window.has_unsaved_settings.return_value = True

        gui.BilibiliMonitorApp.test_qq_notification(window)

        window.show_settings_error.assert_called_once_with("QQ 测试通知未发送：请先保存 QQ Bot 设置")
        window.write_log.assert_called_once_with("QQ 测试通知未发送：请先保存 QQ Bot 设置")
        window.notify_qq.assert_not_called()

    def test_test_notification_requires_enabled_bot_and_live_reply_context(self):
        window = Mock()
        window._report_qq_test_failure.side_effect = lambda message: gui.BilibiliMonitorApp._report_qq_test_failure(window, message)
        window.has_unsaved_settings.return_value = False
        window.config = {"qq_bot_enabled": False}

        gui.BilibiliMonitorApp.test_qq_notification(window)

        window.notify_qq.assert_not_called()
        window.write_log.assert_called_once_with("QQ 测试通知未发送：请先启用 QQ Bot")

        window.reset_mock()
        window.has_unsaved_settings.return_value = False
        window.config = {"qq_bot_enabled": True}
        window.qq_token_cache = object()
        window.qq_gateway_ready = True
        window.qq_reply_context = {
            "received_at": time.monotonic() - 3600,
            "sent_count": 0,
        }

        gui.BilibiliMonitorApp.test_qq_notification(window)

        window.notify_qq.assert_not_called()
        window.write_log.assert_called_once_with(
            "QQ 测试通知未发送：请先在 QQ 中私聊机器人，确保回复窗口仍有效",
        )

    def test_labeled_send_worker_reports_test_result(self):
        window = Mock()
        window.events = Queue()
        client = Mock()

        gui.BilibiliMonitorApp._qq_send_worker(
            window, client, "openid", "message-id", 1, "content", "QQ 测试通知",
        )
        self.assertEqual(window.events.get_nowait(), ("qq_send_result", "QQ 测试通知已发送"))

        client.send_passive_reply.side_effect = RuntimeError("rejected")
        gui.BilibiliMonitorApp._qq_send_worker(
            window, client, "openid", "message-id", 2, "content", "QQ 测试通知",
        )
        self.assertEqual(window.events.get_nowait(), ("qq_send_result", "QQ 测试通知发送失败：rejected"))


if __name__ == "__main__":
    unittest.main()
