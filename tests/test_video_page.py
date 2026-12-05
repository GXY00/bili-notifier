import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import requests
from PySide6.QtCore import QBuffer, QIODevice, QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

with patch("crash_logging.install_crash_logging"):
    import gui

from config_store import normalise_config
from video_cover import MAX_COVER_BYTES, fetch_cover


class CoverFetchTests(unittest.TestCase):
    @patch("video_cover.requests.get")
    def test_fetch_and_limit(self, get):
        response = get.return_value.__enter__.return_value
        response.iter_content.return_value = [b"image"]
        self.assertEqual(fetch_cover("https://example.com/image"), b"image")
        get.assert_called_once_with("https://example.com/image", stream=True, timeout=(5, 15))
        response.iter_content.return_value = [b"x" * (MAX_COVER_BYTES + 1)]
        with self.assertRaisesRegex(ValueError, "10 MB"):
            fetch_cover("https://example.com/image")

    @patch("video_cover.requests.get", side_effect=requests.Timeout())
    def test_timeout(self, get):
        with self.assertRaisesRegex(ValueError, "超时"):
            fetch_cover("https://example.com/image")
        with self.assertRaisesRegex(ValueError, "地址"):
            fetch_cover(None)


class VideoPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.patches = [patch.object(gui, "load_config", return_value=normalise_config({})),
                        patch.object(gui, "BilibiliClient"), patch.object(gui, "is_startup_enabled", return_value=False),
                        patch.object(gui.QTimer, "singleShot")]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.window = gui.BilibiliMonitorApp()
        self.window.event_timer.stop()
        self.addCleanup(self.dispose)

    def dispose(self):
        self.window.closed = True
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def image_bytes(self):
        image = QImage(10, 10, QImage.Format.Format_RGB32)
        image.fill(0xff0000)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        self.assertTrue(image.save(buffer, "PNG"))
        return bytes(buffer.data())

    def test_info_cover_save_and_cancel(self):
        self.window.show_video_info({"bvid": "BV1", "title": "test", "owner": {"name": "UP"},
                                     "stat": {"view": 0}, "pages": [{"page": 1, "part": "first"}]})
        self.assertEqual(self.window.video_fields["views"].text(), "0")
        self.assertEqual(self.window.video_fields["owner"].text(), "UP")
        self.assertEqual(self.window.video_fields["duration"].text(), "暂无")
        self.assertTrue(self.window.video_pages_section.isHidden())
        data = self.image_bytes()
        self.window.show_video_cover(data)
        self.assertTrue(self.window.cover_save_button.isEnabled())
        with patch.object(gui.QFileDialog, "getSaveFileName", return_value=("", "")):
            self.window.save_video_cover()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cover.png"
            with patch.object(gui.QFileDialog, "getSaveFileName", return_value=(str(path), "")):
                self.window.save_video_cover()
            self.assertEqual(path.read_bytes(), data)
            with patch.object(gui.QFileDialog, "getSaveFileName", return_value=(directory, "")):
                self.window.save_video_cover()
            self.assertIn("保存封面失败", self.window.video_status.text())

    def test_invalid_image_and_failing_cover_preserve_info(self):
        self.window.show_video_info({"owner": {"name": "UP"}})
        self.window.show_video_cover(b"not an image")
        self.assertFalse(self.window.cover_save_button.isEnabled())
        self.assertIn("不是可识别的图片", self.window.video_status.text())
        self.window.events.put(("video_cover_error", "超时"))
        self.window.process_events()
        self.assertIn("超时", self.window.video_status.text())
        self.assertEqual(self.window.video_fields["owner"].text(), "UP")

    def test_query_state_and_worker(self):
        self.window.show_video_info({"owner": {"name": "old"}, "desc": "old"})
        self.window.show_video_cover(self.image_bytes())
        self.window.video_input.setText("123")
        with patch.object(self.window, "start_thread") as start:
            self.window.start_video_query()
            self.assertEqual(start.call_args.args[1], "123")
            self.assertFalse(self.window.video_query_button.isEnabled())
            self.assertEqual(self.window.video_fields["owner"].text(), "暂无")
            self.assertEqual(self.window.video_description.text(), "暂无")
            self.assertFalse(self.window.cover_save_button.isEnabled())
            self.window.start_video_query()
            start.assert_called_once()
        with patch.object(gui, "get_video_info", return_value={"bvid": "BV1", "pic": "https://example.com"}) as query, \
             patch.object(gui, "fetch_cover", return_value=self.image_bytes()):
            self.window.video_query_worker("123")
            query.assert_called_once_with(aid="123")
            self.window.process_events()
            self.assertTrue(self.window.video_query_button.isEnabled())
            self.assertTrue(self.window.cover_save_button.isEnabled())
        with patch.object(gui, "get_video_info", side_effect=ValueError("查询失败")) as query:
            self.window.video_query_worker("BV1")
            query.assert_called_once_with(bvid="BV1")
            self.window.process_events()
            self.assertIn("查询失败", self.window.video_status.text())

    def test_fields_durations_pages_and_scrolling(self):
        self.window.switch_page(3)
        self.window.resize(self.window.minimumSize())
        self.window.show()
        pages = [{"page": i, "part": f"part {i}", "duration": i} for i in range(1, 41)]
        self.window.show_video_info({"owner": {"name": "UP"}, "pubdate": 0,
                                     "duration": 100 * 3600 + 62, "stat": {"view": 0},
                                     "desc": "长简介 " * 500, "pages": pages})
        self.app.processEvents()
        self.assertEqual(self.window.video_fields["duration"].text(), "100:01:02")
        self.assertEqual(self.window.video_fields["views"].text(), "0")
        self.assertEqual(self.window.video_fields["published"].text(), time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(0)))
        self.assertFalse(self.window.video_pages_section.isHidden())
        self.assertIn("P1  part 1  ·  00:00:01", self.window.video_pages_layout.itemAt(1).widget().text())
        self.assertGreater(self.window.video_scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(self.window.video_scroll.horizontalScrollBar().maximum(), 0)
        cover_position = self.window.cover_label.mapTo(self.window, self.window.cover_label.rect().topLeft())
        self.window.video_scroll.verticalScrollBar().setValue(self.window.video_scroll.verticalScrollBar().maximum())
        self.app.processEvents()
        self.assertEqual(self.window.cover_label.mapTo(self.window, self.window.cover_label.rect().topLeft()), cover_position)
        self.window.show_video_info({"duration": -1, "pages": [{"page": 1}, None]})
        self.assertTrue(self.window.video_pages_section.isHidden())
        self.assertEqual(self.window.video_fields["duration"].text(), "暂无")
        self.assertEqual(self.window.video_fields["views"].text(), "暂无")
        self.assertEqual(self.window.video_description.text(), "暂无")
        for invalid in (None, True, 1.5, "10", -1):
            self.assertEqual(gui.BilibiliMonitorApp.format_video_duration(invalid), "暂无")

    def test_cover_and_text_layout_when_resizing(self):
        self.window.switch_page(3)
        self.window.show()
        self.window.show_video_info({"desc": "简介", "owner": {"name": "UP"}})
        self.window.show_video_cover(self.image_bytes())
        for width, height in ((1300, 800), (960, 660)):
            self.window.resize(width, height)
            self.app.processEvents()
            cover = self.window.cover_label
            description = self.window.video_description
            cover_right = cover.mapTo(self.window, cover.rect().topRight()).x()
            description_left = description.mapTo(self.window, description.rect().topLeft()).x()
            self.assertLess(cover_right, description_left)
            self.assertGreater(cover.width(), description.width())
            self.assertLessEqual(abs(cover.width() - 2 * self.window.video_scroll.width()), 2)
            self.assertEqual(cover.height(), self.window.video_scroll.height())
            self.assertEqual(cover.height(), self.window.video_result.height() - 8)
            self.assertLessEqual(cover.pixmap().width(), cover.width())
            self.assertLessEqual(cover.pixmap().height(), cover.height())
            self.assertEqual(self.window.video_scroll.horizontalScrollBar().maximum(), 0)

    def test_background_query_does_not_block_gui(self):
        entered = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        def query(**_kwargs):
            entered.set()
            try:
                release.wait(5)
                return {"bvid": "BV1"}
            finally:
                finished.set()
        self.window.video_input.setText("BV1")
        try:
            with patch.object(gui, "get_video_info", side_effect=query), patch.object(gui, "fetch_cover", side_effect=ValueError("无封面")):
                self.window.start_video_query()
                self.assertTrue(entered.wait(2))
                tick = Mock()
                timer = QTimer()
                timer.setSingleShot(True)
                timer.timeout.connect(tick)
                timer.start(0)
                self.app.processEvents()
                tick.assert_called_once()
                release.set()
                self.assertTrue(finished.wait(2))
        finally:
            release.set()


if __name__ == "__main__":
    unittest.main()
