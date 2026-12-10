"""Regression checks for sound configuration, controls, and notification routing."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from config_store import load_config, normalise_config, normalise_sound_files, save_config

# Importing the backend normally installs process-wide exception hooks.
with patch("crash_logging.install_crash_logging"):
    import gui

from PySide6.QtCore import QPoint, QPointF, QTimer, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QStyle, QStyleOptionButton


class SoundConfigTests(unittest.TestCase):
    def test_legacy_file_migrates_and_is_saved_without_old_key(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"sound_file": " C:/声音/提示.wav "}), encoding="utf-8")
            config = load_config(path)
            self.assertEqual(config["sound_files"], ["C:/声音/提示.wav"])
            self.assertNotIn("sound_file", config)
            save_config(path, config)
            self.assertEqual(load_config(path)["sound_files"], config["sound_files"])
            self.assertNotIn("sound_file", json.loads(path.read_text(encoding="utf-8")))

    def test_explicit_empty_list_does_not_restore_legacy_file(self):
        config = normalise_config({"sound_files": [], "sound_file": "old.wav"})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            save_config(path, config)
            self.assertEqual(load_config(path)["sound_files"], [])

    def test_windows_path_deduplication_preserves_order_and_distinct_directories(self):
        paths = [" C:/声音/提示.wav ", "c:\\声音\\提示.WAV", "C:/声音/./提示.wav",
                 "D:/声音/提示.wav", None, "", 42]
        self.assertEqual(normalise_sound_files(paths), ["C:/声音/提示.wav", "D:/声音/提示.wav"])

    def test_invalid_lists_and_empty_legacy_values_are_normalised(self):
        for value in (None, "one.wav", 42, {}, [None, "", "  ", 42]):
            with self.subTest(value=value):
                self.assertEqual(normalise_config({"sound_files": value, "sound_file": "old.wav"})["sound_files"], [])
        self.assertEqual(normalise_config({})["sound_files"], [])


class SoundGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.directory = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.files = []
        for relative in ("声音/提示.wav", "另一个目录/提示二.WAV"):
            path = self.directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(path), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(8000)
                audio.writeframes(b"\0\0" * 80)
            self.files.append(str(path))
        self.stack.enter_context(patch.object(gui, "load_config", side_effect=lambda: normalise_config({})))
        self.stack.enter_context(patch.object(gui, "BilibiliClient"))
        self.stack.enter_context(patch.object(gui, "is_startup_enabled", return_value=False))
        self.stack.enter_context(patch.object(gui.QTimer, "singleShot"))
        self.audio = SimpleNamespace(
            PlaySound=Mock(), MessageBeep=Mock(), SND_FILENAME=0x20000,
            SND_ASYNC=1, SND_NODEFAULT=2, MB_ICONASTERISK=64,
            MB_ICONEXCLAMATION=48, MB_ICONQUESTION=32, MB_ICONHAND=16,
        )
        self.stack.enter_context(patch.object(gui, "winsound", self.audio))
        self.window = gui.BilibiliMonitorApp()
        self.window.event_timer.stop()
        self.window.sound_mode_combo.setCurrentIndex(1)
        self.addCleanup(self.dispose_window)

    def dispose_window(self):
        self.window.closed = True
        self.window.check_timer.stop()
        self.window.event_timer.stop()
        self.window.flash_timer.stop()
        self.window.sound_status_timer.stop()
        self.window.saved_feedback_timer.stop()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def config(self, **overrides):
        return normalise_config({"sound_mode": "wav", "sound_files": self.files, **overrides})

    def assert_wav_played(self, path):
        self.audio.PlaySound.assert_called_with(
            path, self.audio.SND_FILENAME | self.audio.SND_ASYNC | self.audio.SND_NODEFAULT,
        )
        self.audio.MessageBeep.assert_not_called()

    def test_multiselect_append_deduplicate_and_remove_without_deleting(self):
        with patch.object(gui.QFileDialog, "getOpenFileNames", return_value=(self.files, "")):
            self.window.sound_browse_button.click()
        self.window.add_sound_files([self.files[0].upper(), str(self.directory / "extra.wav")])
        self.assertEqual(self.window.sound_files_from_ui(), self.files + [str(self.directory / "extra.wav")])
        self.assertEqual(self.window.config["sound_files"], [])
        item = self.window.sound_file_list.item(1)
        self.assertEqual(item.toolTip(), self.files[1])
        buttons = self.window.sound_file_list.itemWidget(item).findChildren(QPushButton)
        buttons[1].click()
        self.assertTrue(Path(self.files[1]).is_file())
        self.assertEqual(self.window.sound_files_from_ui(), [self.files[0], str(self.directory / "extra.wav")])

    def test_cancel_add_preserves_list_and_removing_last_disables_random(self):
        self.assertFalse(self.window.random_sound_test_button.isEnabled())
        self.window.add_sound_files(self.files[:1])
        with patch.object(gui.QFileDialog, "getOpenFileNames", return_value=([], "")):
            self.window.sound_browse_button.click()
        self.assertEqual(self.window.sound_files_from_ui(), self.files[:1])
        self.assertTrue(self.window.random_sound_test_button.isEnabled())
        self.window.remove_sound_file(self.window.sound_file_list.item(0))
        self.assertFalse(self.window.random_sound_test_button.isEnabled())

    def row_status(self, index):
        item = self.window.sound_file_list.item(index)
        return self.window.sound_file_list.itemWidget(item).findChild(QLabel, "soundFileStatus")

    def test_names_are_unique_across_batch_directories_and_case(self):
        duplicate = str(self.directory / "其他目录" / "提示.WAV")
        with patch.object(gui.QMessageBox, "warning") as warning:
            self.window.add_sound_files([self.files[0], duplicate, self.files[1]])
            warning.assert_called_once()
            self.assertIn("提示.WAV", warning.call_args.args[2])
        self.assertEqual(self.window.sound_files_from_ui(), self.files)
        with patch.object(gui.QMessageBox, "warning") as warning:
            self.window.add_sound_files([self.files[0].upper()])
            warning.assert_not_called()
            self.window.add_sound_files([duplicate])
            warning.assert_called_once()
        self.assertEqual(self.window.sound_files_from_ui(), self.files)

    def test_missing_entry_reserves_its_name_until_removed(self):
        missing = str(self.directory / "missing" / "提示.wav")
        self.window.add_sound_files([missing])
        with patch.object(gui.QMessageBox, "warning") as warning:
            self.window.add_sound_files(self.files[:1])
            warning.assert_called_once()
        self.assertEqual(self.window.sound_files_from_ui(), [missing])
        self.window.remove_sound_file(self.window.sound_file_list.item(0))
        self.window.add_sound_files(self.files[:1])
        self.assertEqual(self.window.sound_files_from_ui(), self.files[:1])

    def test_legacy_duplicate_names_are_preserved_and_block_saving(self):
        duplicate = str(self.directory / "other" / "提示.WAV")
        config = self.config(sound_files=[self.files[0], duplicate])
        with patch.object(gui, "load_config", return_value=config), patch.object(gui.QMessageBox, "warning") as warning:
            legacy_window = gui.BilibiliMonitorApp()
        original_window = self.window
        self.window = legacy_window
        try:
            warning.assert_not_called()
            self.assertEqual(self.window.sound_files_from_ui(), config["sound_files"])
            self.assertIn("文件名重复", self.row_status(0).text())
            self.assertIn("文件名重复", self.row_status(1).text())
            with patch.object(gui, "save_config") as save:
                self.assertFalse(self.window.save_settings(show_message=False))
                save.assert_not_called()
                self.assertIn("文件名重复", self.window.save_feedback_label.text())
                self.window.remove_sound_file(self.window.sound_file_list.item(1))
                self.assertTrue(self.window.save_settings(show_message=False))
        finally:
            self.dispose_window()
            self.window = original_window

    def test_file_count_and_status_refresh_on_delete_restore_and_preview(self):
        missing = str(self.directory / "missing.wav")
        not_wav = self.directory / "invalid.mp3"
        not_wav.touch()
        self.window.add_sound_files(self.files + [missing, str(not_wav)])
        self.assertEqual(self.window.sound_count_label.text(), "已添加 4 个，可用 2 个")
        self.assertEqual(self.row_status(2).text(), "文件不存在")
        self.assertEqual(self.row_status(3).text(), "非 WAV 文件")
        with patch.object(gui, "save_config"):
            self.window.save_settings(show_message=False)
        Path(self.files[0]).unlink()
        self.window.test_random_sound()
        self.assertEqual(self.window.sound_count_label.text(), "已添加 4 个，可用 1 个")
        self.assertEqual(self.row_status(0).text(), "文件不存在")
        self.assertFalse(self.window.has_unsaved_settings())
        Path(self.files[0]).touch()
        self.window.switch_page(1)
        self.assertEqual(self.row_status(0).text(), "")
        self.assertEqual(self.window.sound_count_label.text(), "已添加 4 个，可用 2 个")
        self.window.remove_sound_file(self.window.sound_file_list.item(2))
        self.assertEqual(self.window.sound_count_label.text(), "已添加 3 个，可用 2 个")

    def test_visible_settings_refresh_periodically_without_dirtying_settings(self):
        self.window.add_sound_files(self.files)
        with patch.object(gui, "save_config"):
            self.window.save_settings(show_message=False)
        self.window.switch_page(1)
        self.window.show()
        self.app.processEvents()
        self.assertEqual(self.window.sound_status_timer.interval(), 2000)
        self.window.sound_status_timer.setInterval(10)
        Path(self.files[0]).unlink()
        QTest.qWait(150)
        self.assertEqual(self.row_status(0).text(), "文件不存在")
        self.assertFalse(self.window.has_unsaved_settings())
        self.window.switch_page(0)
        with patch.object(self.window, "refresh_sound_status") as refresh:
            QTest.qWait(150)
            refresh.assert_not_called()

    def test_setting_changes_and_reverts_update_dirty_feedback(self):
        # Reset the mode change made by setUp to the saved initial value.
        self.window.sound_mode_combo.setCurrentIndex(0)
        self.assertEqual(self.window.save_feedback_label.text(), "")
        widgets = [self.window.interval_spin, self.window.close_combo,
                   self.window.sound_mode_combo, self.window.system_sound_combo]
        for widget in widgets:
            with self.subTest(widget=widget):
                if widget is self.window.interval_spin:
                    value = widget.value()
                    widget.setValue(value + 1)
                else:
                    value = widget.currentIndex()
                    widget.setCurrentIndex((value + 1) % widget.count())
                self.assertEqual(self.window.save_feedback_label.text(), "有未保存的更改")
                if widget is self.window.interval_spin:
                    widget.setValue(value)
                else:
                    widget.setCurrentIndex(value)
                self.assertEqual(self.window.save_feedback_label.text(), "")
        for check in (*self.window.type_checks.values(), self.window.startup_check, self.window.sound_enabled_check):
            with self.subTest(check=check.text()):
                value = check.isChecked()
                check.setChecked(not value)
                self.assertEqual(self.window.save_feedback_label.text(), "有未保存的更改")
                check.setChecked(value)
                self.assertEqual(self.window.save_feedback_label.text(), "")
        self.window.add_sound_files(self.files[:1])
        self.assertEqual(self.window.save_feedback_label.text(), "有未保存的更改")
        self.window.remove_sound_file(self.window.sound_file_list.item(0))
        self.assertEqual(self.window.save_feedback_label.text(), "")
        self.window.test_sound()
        self.window.switch_page(1)
        self.assertEqual(self.window.save_feedback_label.text(), "")

    def test_following_selection_tracks_changes_independently_of_mutable_config(self):
        self.window.sound_mode_combo.setCurrentIndex(0)
        self.window.update_followings([{"mid": "123", "name": "测试"}, {"mid": "456", "name": "另一个"}])
        self.assertFalse(self.window.has_unsaved_settings())
        self.window.follow_list.item(0).setCheckState(Qt.CheckState.Checked)
        self.assertEqual(self.window.config["followed_mids"], ["123"])
        self.assertEqual(self.window.saved_settings["followed_mids"], [])
        self.assertTrue(self.window.has_unsaved_settings())
        self.window.set_all_selection(False)
        self.assertFalse(self.window.has_unsaved_settings())
        self.window.set_all_selection(True)
        with patch.object(gui, "save_config"):
            self.window.save_settings(show_message=False)
        self.window.update_followings([{"mid": "456", "name": "另一个"}, {"mid": "123", "name": "测试"}])
        self.assertFalse(self.window.has_unsaved_settings())

    def test_saved_feedback_expires_and_changes_cancel_old_timer(self):
        with patch.object(gui, "save_config"):
            self.assertTrue(self.window.save_settings(show_message=False))
            self.assertEqual(self.window.save_feedback_label.text(), "已保存")
            self.assertEqual(self.window.saved_feedback_timer.interval(), 3000)
            self.window.saved_feedback_timer.start(10)
            QTest.qWait(150)
            self.assertEqual(self.window.save_feedback_label.text(), "")
            self.window.save_settings(show_message=False)
            self.window.save_settings(show_message=False)
            self.assertEqual(self.window.save_feedback_label.text(), "已保存")
            self.window.interval_spin.setValue(self.window.interval_spin.value() + 1)
            self.assertFalse(self.window.saved_feedback_timer.isActive())
            QTest.qWait(50)
            self.assertEqual(self.window.save_feedback_label.text(), "有未保存的更改")

    def test_failed_save_preserves_saved_config_and_pending_changes(self):
        original = dict(self.window.config)
        with patch.object(gui, "save_config", side_effect=OSError("disk full")):
            self.assertFalse(self.window.save_settings(show_message=False))
        self.assertEqual(self.window.config, original)
        self.assertEqual(self.window.config["sound_mode"], "system")
        self.assertEqual(self.window.sound_mode_combo.currentIndex(), 1)
        self.assertIn("配置保存失败", self.window.save_feedback_label.text())
        self.assertIn("有未保存的更改", self.window.save_feedback_label.text())
        self.assertFalse(self.window.saved_feedback_timer.isActive())

    def test_type_validation_and_startup_failure_are_visible(self):
        for check in self.window.type_checks.values():
            check.setChecked(False)
        with patch.object(gui.QMessageBox, "warning"), patch.object(gui, "save_config") as save:
            self.assertFalse(self.window.save_settings())
            save.assert_not_called()
        self.assertIn("至少选择一种动态类型", self.window.save_feedback_label.text())
        next(iter(self.window.type_checks.values())).setChecked(True)
        self.window.startup_check.setChecked(True)
        with patch.object(gui, "set_startup_enabled", side_effect=OSError("access denied")), patch.object(gui, "save_config") as save:
            self.window.save_settings()
            save.assert_called_once()
        self.assertTrue(self.window.startup_check.isChecked())
        self.assertFalse(self.window.saved_startup_enabled)
        self.assertIn("开机自启设置失败", self.window.save_feedback_label.text())
        self.assertIn("有未保存的更改", self.window.save_feedback_label.text())
        self.assertFalse(self.window.saved_feedback_timer.isActive())

    def test_automatic_save_does_not_mark_pending_startup_as_saved(self):
        self.window.startup_check.setChecked(True)
        with patch.object(gui, "save_config"), patch.object(gui, "set_startup_enabled") as startup:
            self.window.save_settings(show_message=False)
            startup.assert_not_called()
        self.assertEqual(self.window.save_feedback_label.text(), "有未保存的更改")
        self.assertEqual(self.window.config["sound_mode"], "wav")
        with patch.object(gui, "save_config"), patch.object(gui, "set_startup_enabled") as startup:
            self.assertTrue(self.window.save_settings())
            startup.assert_called_once_with(True)
        self.assertEqual(self.window.save_feedback_label.text(), "已保存")

    def test_save_button_applies_startup_and_reports_success(self):
        self.window.startup_check.setChecked(True)
        button = next(button for button in self.window.pages.widget(1).findChildren(QPushButton)
                      if button.text() == "保存设置")
        with patch.object(gui, "save_config"), patch.object(gui, "set_startup_enabled") as startup:
            button.click()
            startup.assert_called_once_with(True)
        self.assertEqual(self.window.save_feedback_label.text(), "已保存")

    def test_type_order_in_saved_config_is_not_a_change(self):
        self.window.sound_mode_combo.setCurrentIndex(0)
        self.window.saved_settings["followed_dynamic_types"].reverse()
        self.assertFalse(self.window.has_unsaved_settings())

    def test_startup_success_is_recorded_even_if_config_write_fails(self):
        self.window.sound_mode_combo.setCurrentIndex(0)
        self.window.startup_check.setChecked(True)
        with patch.object(gui, "set_startup_enabled"), patch.object(gui, "save_config", side_effect=OSError("disk full")):
            self.assertFalse(self.window.save_settings())
        self.assertTrue(self.window.saved_startup_enabled)
        self.assertFalse(self.window.has_unsaved_settings())
        self.assertIn("配置保存失败", self.window.save_feedback_label.text())

    def test_tray_close_persistence_does_not_clear_other_pending_settings(self):
        self.window.update_followings([{"mid": "123", "name": "测试"}])
        self.window.set_all_selection(True)
        with patch.object(gui, "save_config"), patch.object(self.window, "hide_to_tray", return_value=True):
            self.assertTrue(self.window.handle_window_close())
        self.assertEqual(self.window.saved_settings["followed_mids"], ["123"])
        self.assertEqual(self.window.saved_settings["sound_mode"], "system")
        self.assertEqual(self.window.save_feedback_label.text(), "有未保存的更改")

    def test_row_play_uses_its_file_while_muted_and_unsaved(self):
        self.window.add_sound_files(self.files)
        self.window.sound_enabled_check.setChecked(False)
        for index, path in enumerate(self.files):
            item = self.window.sound_file_list.item(index)
            self.window.sound_file_list.itemWidget(item).findChildren(QPushButton)[0].click()
            self.assert_wav_played(path)
        self.assertEqual(self.window.config["sound_files"], [])

    def test_random_preview_uses_unsaved_list_even_when_muted(self):
        self.window.add_sound_files(self.files)
        self.window.sound_enabled_check.setChecked(False)
        with patch.object(gui.random, "choice", return_value=self.files[1]) as choose:
            self.window.random_sound_test_button.click()
        choose.assert_called_once_with(self.files)
        self.assert_wav_played(self.files[1])
        self.assertEqual(self.window.config["sound_files"], [])

    def test_system_mode_controls_and_test_sound(self):
        self.window.add_sound_files(self.files)
        self.window.sound_mode_combo.setCurrentIndex(0)
        self.assertFalse(self.window.sound_file_list.isEnabled())
        self.assertFalse(self.window.sound_browse_button.isEnabled())
        self.assertFalse(self.window.random_sound_test_button.isEnabled())
        self.assertTrue(self.window.system_sound_test_button.isEnabled())
        self.window.sound_enabled_check.setChecked(False)
        self.window.system_sound_combo.setCurrentText(gui.SYSTEM_SOUND_LABELS["question"])
        self.window.system_sound_test_button.click()
        self.audio.PlaySound.assert_called_once_with(None, 0)
        self.audio.MessageBeep.assert_called_once_with(self.audio.MB_ICONQUESTION)
        self.window.sound_mode_combo.setCurrentIndex(1)
        self.assertFalse(self.window.system_sound_test_button.isEnabled())
        self.assertTrue(self.window.random_sound_test_button.isEnabled())

    def test_random_filters_missing_files_and_other_formats_and_allows_repeats(self):
        non_wav = self.directory / "not-a-wave.mp3"
        non_wav.touch()
        config = self.config(sound_files=[self.files[0], str(non_wav), str(self.directory / "missing.wav"), self.files[1]])
        with patch.object(gui.random, "choice", return_value=self.files[0]) as choose:
            self.window.play_notification_sound(config)
            self.window.play_notification_sound(config)
        self.assertEqual(choose.call_count, 2)
        for args in choose.call_args_list:
            self.assertEqual(args.args[0], self.files)
        self.assertEqual(self.audio.PlaySound.call_count, 2)
        self.assert_wav_played(self.files[0])

    def test_one_file_random_works(self):
        self.window.play_notification_sound(self.config(sound_files=self.files[:1]))
        self.assert_wav_played(self.files[0])

    def test_empty_or_all_missing_falls_back_and_keeps_list_entries(self):
        missing = str(self.directory / "missing.wav")
        self.window.add_sound_files([missing])
        for files in ([], [missing]):
            with self.subTest(files=files):
                self.audio.MessageBeep.reset_mock()
                self.window.play_notification_sound(self.config(sound_files=files, system_sound="hand"))
                self.audio.MessageBeep.assert_called_once_with(self.audio.MB_ICONASTERISK)
        self.assertEqual(self.window.sound_files_from_ui(), [missing])
        self.assertIn("没有可用的 WAV", self.window.log_text.toPlainText())

    def test_missing_single_file_does_not_choose_another(self):
        missing = str(self.directory / "missing.wav")
        with patch.object(gui.random, "choice") as choose:
            self.window.play_notification_sound(self.config(), sound_file=missing)
        choose.assert_not_called()
        self.audio.MessageBeep.assert_called_once_with(self.audio.MB_ICONASTERISK)
        self.assertIn(missing, self.window.log_text.toPlainText())

    def test_failed_playback_logs_path_and_falls_back(self):
        def fail_file(path, flags):
            if path is not None:
                raise RuntimeError("invalid WAV")
        self.audio.PlaySound.side_effect = fail_file
        self.window.play_notification_sound(self.config(), sound_file=self.files[0])
        self.audio.MessageBeep.assert_called_once_with(self.audio.MB_ICONASTERISK)
        self.assertIn(self.files[0], self.window.log_text.toPlainText())

    def test_disabled_notification_is_silent(self):
        self.window.play_notification_sound(self.config(sound_enabled=False))
        self.audio.PlaySound.assert_not_called()
        self.audio.MessageBeep.assert_not_called()

    def test_save_reload_restores_files_then_persists_clear(self):
        path = self.directory / "config.json"
        self.window.add_sound_files(self.files)
        with patch.object(gui, "save_config", side_effect=lambda config: save_config(path, config)):
            self.assertTrue(self.window.save_settings(show_message=False))
            loaded = load_config(path)
            self.assertEqual(loaded["sound_files"], self.files)
            self.assertEqual(loaded["sound_mode"], "wav")
            while self.window.sound_file_list.count():
                self.window.remove_sound_file(self.window.sound_file_list.item(0))
            self.assertTrue(self.window.save_settings(show_message=False))
        self.assertEqual(load_config(path)["sound_files"], [])

    def test_one_random_sound_per_nonempty_round_visible_or_hidden(self):
        self.window.config = self.config()
        with patch.object(self.window, "show_results"), patch.object(self.window, "notify_tray") as notify:
            for hidden in (False, True):
                with self.subTest(hidden=hidden):
                    self.audio.PlaySound.reset_mock()
                    notify.reset_mock()
                    self.window.hidden = hidden
                    self.window.events.put(("result", [{}, {}, {}]))
                    self.window.events.put(("result", []))
                    self.window.process_events()
                    self.audio.PlaySound.assert_called_once()
                    self.assertIn(self.audio.PlaySound.call_args.args[0], self.files)
                    self.assertEqual(notify.call_count, int(hidden))

    def test_saved_sound_buttons_have_room_for_text_after_loading(self):
        config = self.config(sound_files=self.files + [str(self.directory / "missing.wav")])
        with patch.object(gui, "load_config", return_value=config):
            loaded_window = gui.BilibiliMonitorApp()
        original_window = self.window
        self.window = loaded_window
        try:
            self.window.resize(960, 660)
            self.window.switch_page(1)
            self.window.show()
            self.app.processEvents()
            for index in range(self.window.sound_file_list.count()):
                item = self.window.sound_file_list.item(index)
                row = self.window.sound_file_list.itemWidget(item)
                self.assertGreaterEqual(row.height(), row.sizeHint().height())
                for button in row.findChildren(QPushButton):
                    option = QStyleOptionButton()
                    button.initStyleOption(option)
                    content = button.style().subElementRect(
                        QStyle.SubElement.SE_PushButtonContents, option, button,
                    )
                    self.assertGreaterEqual(content.height(), button.fontMetrics().height())
                    self.assertGreaterEqual(content.width(), button.fontMetrics().horizontalAdvance(button.text()))
                    self.assertTrue(row.rect().contains(button.geometry()))
        finally:
            self.dispose_window()
            self.window = original_window

    def test_many_files_scroll_and_save_stays_visible_at_minimum_size(self):
        self.window.add_sound_files([str(self.directory / f"提示音{index}.wav") for index in range(30)])
        self.window.resize(960, 660)
        self.window.switch_page(1)
        self.window.show()
        self.app.processEvents()
        settings_scroll = self.window.pages.widget(1).findChild(gui.QScrollArea)
        for scroll_area in (settings_scroll, self.window.sound_file_list):
            bar = scroll_area.verticalScrollBar()
            self.assertGreater(bar.maximum(), 0)
            self.assertEqual(
                scroll_area.verticalScrollBarPolicy(),
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
            )
            old_value = bar.value()
            viewport = scroll_area.viewport()
            point = viewport.rect().center()
            wheel = QWheelEvent(
                QPointF(point), QPointF(viewport.mapToGlobal(point)),
                QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.ScrollUpdate, False,
            )
            self.app.sendEvent(viewport, wheel)
            self.assertNotEqual(bar.value(), old_value)
        self.assertFalse(settings_scroll.verticalScrollBar().isVisible())
        self.assertFalse(self.window.sound_file_list.verticalScrollBar().isVisible())
        item = self.window.sound_file_list.item(0)
        row = self.window.sound_file_list.itemWidget(item)
        for button in row.findChildren(QPushButton):
            self.assertGreaterEqual(button.height(), button.sizeHint().height())
            self.assertTrue(row.rect().contains(button.geometry()))
        save = next(button for button in self.window.pages.widget(1).findChildren(QPushButton)
                    if button.text() == "保存设置")
        self.assertTrue(save.isVisible())
        self.assertTrue(self.window.rect().contains(save.mapTo(self.window, save.rect().bottomRight())))
        feedback = self.window.save_feedback_label
        self.assertTrue(feedback.isVisible())
        self.assertTrue(self.window.rect().contains(feedback.mapTo(self.window, feedback.rect().bottomRight())))
        # Asynchronous playback must not stop Qt from handling the next event.
        tick = Mock()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(tick)
        timer.start(0)
        for _ in range(5):
            self.window.test_sound_file(self.files[0])
        self.app.processEvents()
        tick.assert_called_once()


if __name__ == "__main__":
    unittest.main()
