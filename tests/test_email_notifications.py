import os
import tempfile
import unittest
from pathlib import Path
from queue import Queue
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from config_store import load_config, normalise_config, save_config
from email_notifier import build_email_message, send_email

with patch("crash_logging.install_crash_logging"):
    import gui

from PySide6.QtWidgets import QApplication


SMTP_CONFIG = {
    "smtp_host": "smtp.example.com",
    "smtp_port": 465,
    "smtp_security": "ssl",
    "smtp_username": "sender@example.com",
    "smtp_app_password": "secret",
    "email_recipient": "recipient@example.com",
}


class EmailNotifierTests(unittest.TestCase):
    def test_old_config_defaults_to_disabled_and_new_fields_round_trip(self):
        old_config = normalise_config({"qq_app_id": "app"})
        self.assertFalse(old_config["email_enabled"])
        self.assertEqual(old_config["smtp_port"], 465)
        self.assertEqual(old_config["smtp_security"], "ssl")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            config = normalise_config({**old_config, **SMTP_CONFIG, "email_enabled": True})
            save_config(path, config)
            restored = load_config(path)
        for key, value in {**SMTP_CONFIG, "email_enabled": True}.items():
            self.assertEqual(restored[key], value)

    def test_dynamic_email_contains_authors_titles_and_links(self):
        message = build_email_message(SMTP_CONFIG, [
            {"name": "UP A", "type": "video", "title": "视频标题", "bvid": "BV123"},
            {"name": "UP B", "type": "text", "title": "图文标题", "dynamic_id": "456"},
        ])
        body = message.get_content()
        self.assertEqual(message["Subject"], "B站关注动态：2 条新动态")
        self.assertIn("UP A：视频标题", body)
        self.assertIn("https://www.bilibili.com/video/BV123", body)
        self.assertIn("UP B：图文标题", body)
        self.assertIn("https://t.bilibili.com/456", body)

    def test_test_email_contains_no_real_dynamic(self):
        message = build_email_message(SMTP_CONFIG, [
            {"name": "真实 UP", "type": "video", "title": "真实标题", "bvid": "BV1"},
        ], test=True)
        self.assertEqual(message["Subject"], "B站关注动态提醒测试")
        self.assertIn("测试邮件", message.get_content())
        self.assertNotIn("真实标题", message.get_content())

    @patch("email_notifier.smtplib.SMTP_SSL")
    def test_send_uses_ssl_smtp(self, smtp_ssl):
        server = smtp_ssl.return_value.__enter__.return_value
        send_email(SMTP_CONFIG, [{"name": "UP", "type": "video", "title": "标题", "bvid": "BV1"}])
        self.assertEqual(smtp_ssl.call_args.args, ("smtp.example.com", 465))
        server.login.assert_called_once_with("sender@example.com", "secret")
        server.send_message.assert_called_once()

    @patch("email_notifier.smtplib.SMTP")
    def test_send_uses_starttls_when_selected(self, smtp):
        server = smtp.return_value.__enter__.return_value
        config = {**SMTP_CONFIG, "smtp_port": 587, "smtp_security": "starttls"}
        send_email(config, test=True)
        self.assertEqual(smtp.call_args.args, ("smtp.example.com", 587))
        self.assertEqual([call[0] for call in server.method_calls], ["ehlo", "starttls", "ehlo", "login", "send_message"])


class EmailGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.config_patcher = patch.object(gui, "load_config", return_value=normalise_config({}))
        self.config_patcher.start()
        self.addCleanup(self.config_patcher.stop)
        self.client_patcher = patch.object(gui, "BilibiliClient")
        self.client_patcher.start()
        self.addCleanup(self.client_patcher.stop)
        self.startup_patcher = patch.object(gui, "is_startup_enabled", return_value=False)
        self.startup_patcher.start()
        self.addCleanup(self.startup_patcher.stop)
        self.single_shot_patcher = patch.object(gui.QTimer, "singleShot")
        self.single_shot_patcher.start()
        self.addCleanup(self.single_shot_patcher.stop)
        self.window = self._new_window()

    def tearDown(self):
        self._dispose(self.window)

    def _new_window(self):
        window = gui.BilibiliMonitorApp()
        window.event_timer.stop()
        return window

    def _dispose(self, window):
        window.closed = True
        for timer in (window.check_timer, window.event_timer, window.flash_timer,
                      window.sound_status_timer, window.saved_feedback_timer):
            timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_settings_save_and_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with patch.object(gui, "save_config", side_effect=lambda config: save_config(path, config)):
                self.window.email_enabled_check.setChecked(True)
                self.window.smtp_host_edit.setText("smtp.example.com")
                self.window.smtp_port_spin.setValue(587)
                self.window.smtp_security_combo.setCurrentIndex(self.window.smtp_security_combo.findData("starttls"))
                self.window.smtp_username_edit.setText("sender@example.com")
                self.window.smtp_app_password_edit.setText("secret")
                self.window.email_recipient_edit.setText("recipient@example.com")
                self.assertTrue(self.window.save_settings(show_message=False))

            self.config_patcher.stop()
            self.config_patcher = patch.object(gui, "load_config", side_effect=lambda: load_config(path))
            self.config_patcher.start()
            self.addCleanup(self.config_patcher.stop)
            restored = self._new_window()
            self.addCleanup(self._dispose, restored)
            self.assertTrue(restored.email_enabled_check.isChecked())
            self.assertEqual(restored.smtp_port_spin.value(), 587)
            self.assertEqual(restored.smtp_security_combo.currentData(), "starttls")
            self.assertEqual(restored.smtp_username_edit.text(), "sender@example.com")
            self.assertEqual(restored.email_recipient_edit.text(), "recipient@example.com")

    def test_enabled_email_settings_require_smtp_values(self):
        self.window.email_enabled_check.setChecked(True)
        with patch.object(gui.QMessageBox, "warning"), patch.object(gui, "save_config") as save:
            self.assertFalse(self.window.save_settings(show_message=False))
        save.assert_not_called()
        self.assertIn("SMTP 服务器", self.window.save_feedback_label.text())

    def test_one_result_batch_triggers_one_email_notification(self):
        dynamics = [{"name": "UP", "title": "A"}, {"name": "UP", "title": "B"}]
        self.window.events.put(("result", dynamics))
        with patch.object(self.window, "show_results"), \
             patch.object(self.window, "play_notification_sound"), \
             patch.object(self.window, "notify_qq"), \
             patch.object(self.window, "notify_email") as notify_email:
            self.window.process_events()
        notify_email.assert_called_once_with(dynamics)

    def test_email_worker_retries_once_then_reports_success(self):
        self.window.events = Queue()
        with patch.object(gui, "send_email", side_effect=[RuntimeError("temporary"), None]) as send, \
             patch.object(gui.time, "sleep") as sleep:
            gui.BilibiliMonitorApp._email_send_worker(self.window, SMTP_CONFIG, [{"title": "标题"}])
        self.assertEqual(send.call_count, 2)
        sleep.assert_called_once_with(3)
        self.assertEqual(self.window.events.get_nowait(), ("email_send_result", "邮件提醒已发送"))

    def test_email_worker_logs_failure_after_second_attempt(self):
        self.window.events = Queue()
        with patch.object(gui, "send_email", side_effect=RuntimeError("rejected")), \
             patch.object(gui.time, "sleep"):
            gui.BilibiliMonitorApp._email_send_worker(self.window, SMTP_CONFIG, [])
        self.assertEqual(self.window.events.get_nowait(), ("email_send_result", "邮件提醒发送失败：rejected"))

    def test_test_email_requires_saved_and_enabled_settings(self):
        self.window.config = {**normalise_config({}), **SMTP_CONFIG, "email_enabled": True}
        self.window.email_enabled_check.setChecked(True)
        self.window.smtp_host_edit.setText(SMTP_CONFIG["smtp_host"])
        self.window.smtp_port_spin.setValue(SMTP_CONFIG["smtp_port"])
        self.window.smtp_username_edit.setText(SMTP_CONFIG["smtp_username"])
        self.window.smtp_app_password_edit.setText(SMTP_CONFIG["smtp_app_password"])
        self.window.email_recipient_edit.setText(SMTP_CONFIG["email_recipient"])
        self.window.saved_settings = self.window.settings_snapshot(self.window.config)
        with patch.object(self.window, "start_thread") as start:
            self.window.test_email_notification()
        start.assert_called_once()
        self.assertEqual(start.call_args.args[1], self.window.config)
        self.assertEqual(start.call_args.args[2:], (None, True, "测试邮件"))


if __name__ == "__main__":
    unittest.main()
