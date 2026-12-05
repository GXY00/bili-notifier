"""Duration filtering, checked-history, and settings integration regressions."""

from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from config_store import load_config, normalise_config, save_config
from dynamic_monitor import matches_video_duration, parse_video_duration

with patch("crash_logging.install_crash_logging"):
    import bilibili_followed_dynamics as backend
    import gui

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel


ALL_TYPES = ["DYNAMIC_TYPE_AV", "DYNAMIC_TYPE_DRAW", "DYNAMIC_TYPE_FORWARD"]


def video_item(identity, **duration):
    return {
        "type": "DYNAMIC_TYPE_AV", "id_str": identity,
        "modules": {
            "module_author": {"mid": 123, "name": "UP", "pub_ts": 1700000000},
            "module_dynamic": {"major": {"archive": {
                "bvid": "BV" + identity, "title": identity, **duration,
            }}},
        },
    }


def text_item(identity):
    item = video_item(identity)
    item["type"] = "DYNAMIC_TYPE_DRAW"
    item["modules"]["module_dynamic"] = {"major": {"opus": {"summary": {"text": "text"}}}}
    return item


def forward_item(original):
    item = video_item("forward-" + original["id_str"])
    item["type"] = "DYNAMIC_TYPE_FORWARD"
    item["orig"] = original
    return item


@contextmanager
def isolated_client():
    with ExitStack() as stack:
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        history = directory / "old_bvid.json"
        stack.enter_context(patch.multiple(backend, DATA_DIR=directory,
                                          JSON_FILE=directory / "feed.json", OLD_BVID_FILE=history))
        stack.enter_context(patch.object(backend.BilibiliClient, "_load_cookies"))
        client = backend.BilibiliClient()
        stack.callback(client.session.close)
        client._fetch_dynamic_feed = Mock(return_value={"items": []})
        yield client, history


class DurationTests(unittest.TestCase):
    def test_valid_seconds_and_time_formats(self):
        for value, expected in (
            (0, 0), (209, 209), (210, 210), (211, 211), ("210", 210),
            ("03:29", 209), ("03:30", 210), (" 03:31 ", 211),
            ("01:00:00", 3600), ("100:01:02", 360062), ("61:00", 3660),
        ):
            with self.subTest(value=value):
                self.assertEqual(parse_video_duration(value), expected)

    def test_invalid_or_missing_duration_is_unknown(self):
        for value in (None, True, False, -1, 1.5, float("nan"), {}, [], "", " ",
                      "-1", "3.5", "03:60", "01:60:00", "1:2:3:4", "3:",
                      "03:xx", "3: 30", "３:３０", "NaN"):
            with self.subTest(value=value):
                self.assertIsNone(parse_video_duration(value))

    def test_boundary_and_unknown_push_results_in_all_modes(self):
        for mode, expected in (("all", [True, True, True, True]),
                               ("long", [False, False, True, True]),
                               ("short", [True, True, False, True])):
            with self.subTest(mode=mode):
                self.assertEqual([
                    matches_video_duration({"type": "video", "duration_seconds": duration}, mode)
                    for duration in (209, 210, 211, None)
                ], expected)
        self.assertTrue(matches_video_duration({"type": "video"}, "long"))

    def test_other_dynamic_types_bypass_duration_filter(self):
        for kind in ("text", "forward_video", "forward_text"):
            for mode in ("all", "long", "short"):
                with self.subTest(kind=kind, mode=mode):
                    self.assertTrue(matches_video_duration({"type": kind, "duration_seconds": 210}, mode))

    def test_old_invalid_and_persisted_configuration(self):
        self.assertEqual(normalise_config({})["video_duration_filter"], "all")
        for invalid in (None, "", "LONG", "invalid", 210, True, [], {}):
            with self.subTest(invalid=invalid):
                self.assertEqual(normalise_config({"video_duration_filter": invalid})["video_duration_filter"], "all")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            for mode in ("all", "long", "short"):
                with self.subTest(mode=mode):
                    save_config(path, {"video_duration_filter": mode})
                    self.assertEqual(load_config(path)["video_duration_filter"], mode)


class DurationFeedTests(unittest.TestCase):
    def test_mixed_feed_modes_record_filtered_items_and_preserve_order(self):
        items = [video_item("209", duration=209), video_item("210", duration_text="03:30"),
                 video_item("211", duration_text="03:31"), video_item("hour", duration_text="01:00:00"),
                 video_item("missing"), video_item("invalid", duration=-1, duration_text="03:60"),
                 text_item("text"), forward_item(video_item("short", duration_text="00:10")),
                 forward_item(video_item("long", duration_text="10:00")), forward_item(text_item("draw"))]
        always = {"missing", "invalid", "text", "forward-short", "forward-long", "forward-draw"}
        for mode, videos in (("all", {"209", "210", "211", "hour"}),
                             ("long", {"211", "hour"}), ("short", {"209", "210"})):
            with self.subTest(mode=mode), isolated_client() as (client, history):
                client._fetch_dynamic_feed.return_value = {"items": items}
                status = Mock()
                results = client.get_followed_dynamics(["123"], ALL_TYPES, status, video_duration_filter=mode)
                expected = always | videos
                self.assertEqual([item["dynamic_id"] for item in results],
                                 [item["id_str"] for item in reversed(items) if item["id_str"] in expected])
                self.assertEqual(set(json.loads(history.read_text(encoding="utf-8"))),
                                 {"dynamic_" + item["id_str"] for item in items})
                status.assert_called_once_with(f"发现 {len(expected)} 个新动态")

    def test_numeric_duration_and_text_fallback_are_extracted(self):
        items = [video_item("numeric", duration=211, duration_text="03:29"),
                 video_item("fallback", duration=False, duration_text="03:30"),
                 video_item("seconds", duration_text="209"), video_item("unknown")]
        with isolated_client() as (client, _history):
            client._fetch_dynamic_feed.return_value = {"items": items}
            results = client.get_followed_dynamics(["123"], ALL_TYPES)
        self.assertEqual({item["dynamic_id"]: item["duration_seconds"] for item in results},
                         {"numeric": 211, "fallback": 210, "seconds": 209, "unknown": None})

    def test_filter_changes_never_replay_checked_videos(self):
        with isolated_client() as (client, history):
            short = video_item("short", duration=210)
            long = video_item("long", duration=211)
            client._fetch_dynamic_feed.return_value = {"items": [short, long]}
            first = client.get_followed_dynamics(["123"], ALL_TYPES, video_duration_filter="long")
            self.assertEqual([item["dynamic_id"] for item in first], ["long"])
            for mode in ("short", "all", "long"):
                self.assertEqual(client.get_followed_dynamics(["123"], ALL_TYPES,
                                                              video_duration_filter=mode), [])
            client._fetch_dynamic_feed.return_value = {"items": [video_item("new", duration=209), short, long]}
            self.assertEqual([item["dynamic_id"] for item in client.get_followed_dynamics(
                ["123"], ALL_TYPES, video_duration_filter="short")], ["new"])
            self.assertEqual(set(json.loads(history.read_text(encoding="utf-8"))),
                             {"dynamic_short", "dynamic_long", "dynamic_new"})

    def test_selected_authors_types_and_legacy_history_still_apply(self):
        with isolated_client() as (client, history):
            history.write_text(json.dumps(["video_BVseen"]), encoding="utf-8")
            other_author = video_item("other", duration=211)
            other_author["modules"]["module_author"]["mid"] = 456
            client._fetch_dynamic_feed.return_value = {"items": [
                video_item("seen", duration=211), other_author, text_item("text"), video_item("new", duration=211),
            ]}
            results = client.get_followed_dynamics(["123"], ["DYNAMIC_TYPE_AV"], video_duration_filter="long")
            self.assertEqual([item["dynamic_id"] for item in results], ["new"])

    def test_console_passes_saved_filter(self):
        config = normalise_config({"followed_mids": ["123"], "video_duration_filter": "short"})
        with patch.object(backend, "load_config", return_value=config), \
             patch.object(backend, "BilibiliClient") as client_class, \
             patch.object(backend.time, "sleep", side_effect=KeyboardInterrupt), patch("builtins.print"):
            client = client_class.return_value
            client.get_followed_dynamics.return_value = []
            backend.run_console()
        self.assertEqual(client.get_followed_dynamics.call_args.kwargs, {"video_duration_filter": "short"})
        self.assertEqual(client.get_followed_dynamics.call_args.args[:2], (["123"], config["followed_dynamic_types"]))


class DurationGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.loader = self.stack.enter_context(patch.object(gui, "load_config", side_effect=lambda: normalise_config({})))
        self.stack.enter_context(patch.object(gui, "BilibiliClient"))
        self.stack.enter_context(patch.object(gui, "is_startup_enabled", return_value=False))
        self.stack.enter_context(patch.object(gui.QTimer, "singleShot"))
        self.window = self.new_window()

    def new_window(self):
        window = gui.BilibiliMonitorApp()
        window.event_timer.stop()
        self.addCleanup(self.dispose, window)
        return window

    def dispose(self, window):
        window.closed = True
        for timer in (window.check_timer, window.event_timer, window.flash_timer,
                      window.sound_status_timer, window.saved_feedback_timer):
            timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_filter_defaults_dirty_state_save_and_restart_restore(self):
        self.assertEqual(self.window.duration_combo.currentData(), "all")
        self.assertEqual(self.window.duration_combo.count(), 3)
        self.window.duration_combo.setCurrentIndex(1)
        self.assertEqual(self.window.save_feedback_label.text(), "有未保存的更改")
        self.window.duration_combo.setCurrentIndex(0)
        self.assertEqual(self.window.save_feedback_label.text(), "")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with patch.object(gui, "save_config", side_effect=lambda config: save_config(path, config)):
                for mode in ("long", "short", "all"):
                    with self.subTest(mode=mode):
                        self.window.duration_combo.setCurrentIndex(self.window.duration_combo.findData(mode))
                        self.assertTrue(self.window.save_settings())
                        self.assertFalse(self.window.has_unsaved_settings())
                        self.assertEqual(self.window.save_feedback_label.text(), "已保存")
                        self.loader.side_effect = lambda: load_config(path)
                        restored = self.new_window()
                        self.assertEqual(restored.duration_combo.currentData(), mode)
                        self.assertFalse(restored.has_unsaved_settings())

    def test_check_worker_uses_filter_snapshot(self):
        self.window.logged_in = True
        self.window.config.update(followed_mids=["123"], video_duration_filter="long")
        with patch.object(self.window, "start_thread") as start:
            self.window.perform_check()
        worker, mids, types, mode = start.call_args.args
        self.window.config.update(followed_mids=["456"], video_duration_filter="short")
        self.window.client.get_followed_dynamics.return_value = []
        worker(mids, types, mode)
        args = self.window.client.get_followed_dynamics.call_args
        self.assertEqual(args.args[:2], (["123"], self.window.config["followed_dynamic_types"]))
        self.assertTrue(callable(args.args[2]))
        self.assertEqual(args.kwargs, {"video_duration_filter": "long"})

    def test_filtered_round_and_filter_changes_never_show_or_notify(self):
        with isolated_client() as (client, _history), \
             patch.object(self.window, "play_notification_sound") as sound, \
             patch.object(self.window, "notify_tray") as tray:
            self.window.client = client
            self.window.hidden = True
            client._fetch_dynamic_feed.return_value = {"items": [video_item("short", duration=210)]}
            for mode in ("long", "short", "all"):
                self.window.check_worker(["123"], ALL_TYPES, mode)
                self.window.process_events()
                self.assertEqual(self.window.result_layout.count(), 1)
                sound.assert_not_called()
                tray.assert_not_called()
            client._fetch_dynamic_feed.return_value = {"items": [video_item("new", duration=211)]}
            self.window.check_worker(["123"], ALL_TYPES, "long")
            self.window.process_events()
            self.assertEqual(self.window.result_layout.count(), 2)
            sound.assert_called_once()
            tray.assert_called_once()

    def test_version_labels_and_keyboard_navigation(self):
        title = "Bilibili 关注动态监控 v1.3"
        self.assertEqual(gui.APP_VERSION, "1.3")
        self.assertEqual(self.window.windowTitle(), title)
        self.assertIn(title, [label.text() for label in self.window.findChildren(QLabel)])
        self.window.show()
        first, settings = self.window.nav_buttons[:2]
        first.setFocus(Qt.FocusReason.TabFocusReason)
        self.app.processEvents()
        self.assertTrue(first.hasFocus())
        QTest.keyClick(first, Qt.Key.Key_Tab)
        self.assertTrue(settings.hasFocus())
        QTest.keyClick(settings, Qt.Key.Key_Space)
        self.assertEqual(self.window.pages.currentIndex(), 1)
        self.assertTrue(settings.isChecked())


if __name__ == "__main__":
    unittest.main()
