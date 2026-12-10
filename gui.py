"""PySide6 desktop interface for Bilibili followed-dynamics monitoring."""

from collections import Counter
import json
import ntpath
import queue
import random
import re
import sys
import threading
import time
import webbrowser
try:
    import winsound
except ImportError:
    winsound = None
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QMetaObject, QThread, QTimer, Qt, QUrl
from PySide6.QtGui import QAction, QColor, QDesktopServices, QIcon, QImageReader, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
    QSizePolicy, QSpinBox, QStackedWidget, QSystemTrayIcon, QVBoxLayout,
    QWidget, QMenu,
)

from bilibili_followed_dynamics import (
    BilibiliClient, CookieExpiredError, TaskCancelledError,
    load_config, save_config,
)
from dynamic_monitor import format_dynamic_result
from config_store import normalise_sound_files
from startup_manager import is_startup_enabled, set_startup_enabled
from uapi_bilibili_videoinfo import get_video_info
from video_cover import fetch_cover
from qq_bot import (
    AccessTokenCache, QQBotClient, QQGatewayWorker, can_reply,
    format_dynamics_message,
)
from email_notifier import send_email, validate_email_config


APP_VERSION = "1.3"

SYSTEM_SOUND_LABELS = {
    "asterisk": "默认提示音",
    "exclamation": "感叹提示音",
    "question": "询问提示音",
    "hand": "错误提示音",
}
SYSTEM_SOUND_KEYS = {label: key for key, label in SYSTEM_SOUND_LABELS.items()}


def resource_path(filename):
    candidates = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / filename)
        bundle_dir = getattr(sys, "_MEIPASS", None)
        if bundle_dir:
            candidates.append(Path(bundle_dir) / filename)
    candidates.append(Path(__file__).resolve().parent / filename)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


APP_STYLE = """
QMainWindow, QWidget { font-family: 'Segoe UI'; font-size: 10pt; color: #1f2937; }
QMainWindow { background: #f3f6fa; }
QFrame#header, QFrame#panel, QGroupBox#settingsGroup { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; }
QFrame#header { border: none; border-bottom: 1px solid #dbe3ed; border-radius: 0; }
QFrame#nav { background: #eef3f8; border-right: 1px solid #dbe3ed; }
QPushButton { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 6px; padding: 7px 14px; }
QPushButton:hover { background: #f1f5f9; border-color: #94a3b8; }
QPushButton:pressed { background: #e2e8f0; }
QPushButton#primaryButton { color: #ffffff; background: #2563eb; border-color: #2563eb; font-weight: 600; }
QPushButton#primaryButton:hover { background: #1d4ed8; }
QPushButton#navButton { text-align: left; border: 1px solid transparent; background: transparent; padding: 9px 13px; outline: none; }
QPushButton#navButton:checked { color: #1d4ed8; background: #dbeafe; font-weight: 600; }
QPushButton#navButton:focus { border-color: #2563eb; }
QLineEdit, QComboBox, QSpinBox { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 6px; padding: 6px 8px; min-height: 18px; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border-color: #2563eb; }
QListWidget, QPlainTextEdit, QScrollArea { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; }
QListWidget { outline: none; padding: 4px; }
QListWidget::item { padding: 9px 8px; border-radius: 6px; }
QListWidget::item:hover { background: #f1f5f9; }
QGroupBox#settingsGroup { font-weight: 600; margin-top: 1ex; padding: 18px 12px 12px; }
QGroupBox#settingsGroup::title { subcontrol-origin: margin; subcontrol-position: top left; left: 12px; padding: 0 5px; background: #ffffff; }
QCheckBox { spacing: 8px; }
QLabel#muted { color: #64748b; }
QLabel#pageTitle { font-size: 16pt; font-weight: 700; color: #0f172a; }
QLabel#accountLabel { font-size: 13pt; font-weight: 700; color: #0f172a; }
QLabel#statusLabel { color: #475569; }
QPushButton#linkButton { color: #2563eb; background: transparent; border: none; padding: 2px 0; text-align: left; text-decoration: underline; }
QPushButton#linkButton:hover { color: #1d4ed8; }
QFrame#dynamicCard { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; }
"""


class VideoCoverLabel(QLabel):
    def __init__(self):
        super().__init__("暂无封面")
        self.original_pixmap = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

    def set_image(self, image):
        self.original_pixmap = QPixmap.fromImage(image)
        self.update_pixmap()

    def clear_image(self):
        self.original_pixmap = None
        self.clear()
        self.setText("暂无封面")

    def update_pixmap(self):
        if self.original_pixmap is not None:
            self.setPixmap(self.original_pixmap.scaled(
                self.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_pixmap()


class DynamicCard(QFrame):
    def __init__(self, dynamic, open_link, parent=None):
        super().__init__(parent)
        self.setObjectName("dynamicCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 13, 16, 13)
        layout.setSpacing(5)
        body, link_text, url = format_dynamic_result(dynamic)
        for line in body.splitlines():
            label = QLabel(line)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            if line.startswith("UP主："):
                label.setStyleSheet("font-weight: 700; color: #0f172a;")
            elif line.startswith("更新时间："):
                label.setObjectName("muted")
            layout.addWidget(label)
        link = QPushButton(link_text)
        link.setObjectName("linkButton")
        link.setCursor(Qt.CursorShape.PointingHandCursor)
        link.clicked.connect(lambda: open_link(url))
        link.setToolTip(url)
        layout.addWidget(link, alignment=Qt.AlignmentFlag.AlignLeft)


class BilibiliMonitorApp(QMainWindow):
    def __init__(self, startup=False):
        super().__init__()
        self.startup_requested = startup
        self.setWindowTitle(f"Bilibili 关注动态监控 v{APP_VERSION}")
        self.setWindowIcon(QIcon(str(resource_path("app.ico"))))
        self.resize(1180, 780)
        self.setMinimumSize(960, 660)
        self.setStyleSheet(APP_STYLE)

        self.config = load_config()
        self.events = queue.Queue()
        self.cancel_event = threading.Event()
        self.client = BilibiliClient(self.post_status, cancel_event=self.cancel_event)
        self.followings = []
        self.monitoring = False
        self.busy = False
        self.closed = False
        self.hidden = False
        self.logged_in = False
        self.start_after_login = False
        self.next_check_at = None
        self.last_check_at = None
        self.refresh_selection_snapshot = None
        self.tray_icon = None
        self.tray_normal_icon = self.windowIcon()
        self.tray_alert_icon = self._make_alert_icon()
        self.flash_alert = False
        self.video_busy = False
        self.cover_data = None
        self.cover_format = None
        self.video_title = ""
        self.qq_gateway_thread = None
        self.qq_gateway_worker = None
        self.qq_token_cache = None
        self.qq_gateway_ready = False
        self.qq_reply_context = None

        self.saved_startup_enabled = is_startup_enabled()
        self.close_behavior_value = self.config.get("close_behavior") == "tray"

        self.check_timer = QTimer(self)
        self.check_timer.setSingleShot(True)
        self.check_timer.timeout.connect(self.auto_check)
        self.event_timer = QTimer(self)
        self.event_timer.timeout.connect(self.process_events)
        self.event_timer.start(100)
        self.flash_timer = QTimer(self)
        self.flash_timer.timeout.connect(self._flash_tray_icon)
        self.saved_feedback_timer = QTimer(self)
        self.saved_feedback_timer.setSingleShot(True)
        self.saved_feedback_timer.setInterval(3000)
        self.saved_feedback_timer.timeout.connect(self.update_settings_feedback)
        self.sound_status_timer = QTimer(self)
        self.sound_status_timer.setInterval(2000)
        self.sound_status_timer.timeout.connect(self.refresh_visible_sound_status)

        self.build_ui()
        self.start_qq_gateway()
        self.saved_settings = self.settings_snapshot(self.config)
        self.update_settings_feedback()
        self.sound_status_timer.start()
        QTimer.singleShot(500, self.start_login)

    def _make_alert_icon(self):
        pixmap = self.windowIcon().pixmap(64, 64)
        if pixmap.isNull():
            return QIcon()
        painter = QPainter(pixmap)
        painter.setBrush(QColor("#dc2626"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(43, 3, 18, 18)
        painter.end()
        return QIcon(pixmap)

    def build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        header = QFrame()
        header.setObjectName("header")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(24, 16, 24, 14)
        account_area = QVBoxLayout()
        self.account_label = QLabel("账号：未登录")
        self.account_label.setObjectName("accountLabel")
        account_area.addWidget(self.account_label)
        subtitle = QLabel(f"Bilibili 关注动态监控 v{APP_VERSION}")
        subtitle.setObjectName("muted")
        account_area.addWidget(subtitle)
        header_layout.addLayout(account_area)
        header_layout.addStretch()
        status_area = QVBoxLayout()
        self.monitor_state_label = QLabel("状态：未启动")
        self.check_time_label = QLabel("上次检查：未执行")
        self.status_label = QLabel("准备登录")
        for label in (self.monitor_state_label, self.check_time_label, self.status_label):
            label.setObjectName("statusLabel")
            label.setAlignment(Qt.AlignmentFlag.AlignRight)
            status_area.addWidget(label)
        header_layout.addLayout(status_area)
        root_layout.addWidget(header)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        root_layout.addLayout(body, 1)

        nav = QFrame()
        nav.setObjectName("nav")
        nav.setFixedWidth(170)
        nav_layout = QVBoxLayout(nav)
        nav_layout.setContentsMargins(12, 18, 12, 12)
        nav_layout.setSpacing(4)
        nav_caption = QLabel("工作区")
        nav_caption.setObjectName("muted")
        nav_layout.addWidget(nav_caption)
        self.nav_buttons = []
        for title, index in (("动态", 0), ("设置", 1), ("运行日志", 2), ("视频查询", 3)):
            button = QPushButton(title)
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.clicked.connect(lambda _checked, value=index: self.switch_page(value))
            nav_layout.addWidget(button)
            self.nav_buttons.append(button)
        nav_layout.addStretch()
        body.addWidget(nav)

        self.pages = QStackedWidget()
        body.addWidget(self.pages, 1)
        self.pages.addWidget(self.build_dynamic_page())
        self.pages.addWidget(self.build_settings_page())
        # Measure restored rows after the page inherits the window's styles.
        self.add_sound_files(self.config.get("sound_files", []), allow_duplicates=True)
        self.pages.addWidget(self.build_log_page())
        self.pages.addWidget(self.build_video_page())
        self.switch_page(0)

        footer = QFrame()
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(24, 10, 24, 12)
        self.monitor_button = QPushButton("开始监控")
        self.monitor_button.setObjectName("primaryButton")
        self.monitor_button.clicked.connect(self.toggle_monitoring)
        self.check_button = QPushButton("立即检查")
        self.check_button.clicked.connect(self.manual_check)
        exit_button = QPushButton("退出")
        exit_button.clicked.connect(self.exit_app)
        footer_layout.addWidget(self.monitor_button)
        footer_layout.addWidget(self.check_button)
        footer_layout.addStretch()
        footer_layout.addWidget(exit_button)
        root_layout.addWidget(footer)

    def build_dynamic_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 20, 22, 16)
        title = QLabel("动态")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        splitter = QHBoxLayout()
        splitter.setSpacing(16)
        layout.addLayout(splitter, 1)

        follow_panel = QFrame()
        follow_panel.setObjectName("panel")
        follow_layout = QVBoxLayout(follow_panel)
        follow_layout.setContentsMargins(14, 14, 14, 14)
        follow_layout.addWidget(QLabel("关注 UP 主"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索昵称或 MID")
        self.search_edit.textChanged.connect(self.filter_followings)
        follow_layout.addWidget(self.search_edit)
        actions = QHBoxLayout()
        all_button = QPushButton("全选")
        all_button.clicked.connect(lambda: self.set_all_selection(True))
        clear_button = QPushButton("清空")
        clear_button.clicked.connect(lambda: self.set_all_selection(False))
        refresh_button = QPushButton("刷新")
        refresh_button.clicked.connect(self.refresh_followings)
        actions.addWidget(all_button)
        actions.addWidget(clear_button)
        actions.addWidget(refresh_button)
        follow_layout.addLayout(actions)
        self.follow_count_label = QLabel("未加载关注列表")
        self.follow_count_label.setObjectName("muted")
        follow_layout.addWidget(self.follow_count_label)
        self.follow_list = QListWidget()
        self.follow_list.itemChanged.connect(self._selection_changed)
        follow_layout.addWidget(self.follow_list, 1)
        splitter.addWidget(follow_panel)

        result_panel = QFrame()
        result_panel.setObjectName("panel")
        result_layout = QVBoxLayout(result_panel)
        result_layout.setContentsMargins(14, 14, 14, 14)
        result_layout.addWidget(QLabel("动态结果"))
        self.result_stack = QStackedWidget()
        self.qr_page = self.build_qr_page()
        self.result_page = self.build_result_page()
        self.result_stack.addWidget(self.qr_page)
        self.result_stack.addWidget(self.result_page)
        result_layout.addWidget(self.result_stack, 1)
        splitter.addWidget(result_panel)
        splitter.setStretch(0, 1)
        splitter.setStretch(1, 2)
        return page

    def build_qr_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label = QLabel("等待二维码")
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setMinimumSize(300, 300)
        self.qr_label.setStyleSheet("background: #f8fafc; border: 1px dashed #cbd5e1; border-radius: 8px;")
        layout.addWidget(self.qr_label)
        self.qr_status_label = QLabel("正在准备登录")
        self.qr_status_label.setObjectName("muted")
        self.qr_status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.qr_status_label)
        login_button = QPushButton("重新登录")
        login_button.clicked.connect(lambda: self.start_login(force=True))
        layout.addWidget(login_button, alignment=Qt.AlignmentFlag.AlignCenter)
        return page

    def build_result_page(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        self.result_scroll = QScrollArea()
        self.result_scroll.setWidgetResizable(True)
        self.result_container = QWidget()
        self.result_layout = QVBoxLayout(self.result_container)
        self.result_layout.setContentsMargins(8, 8, 8, 8)
        self.result_layout.setSpacing(10)
        self.result_layout.addStretch()
        self.result_scroll.setWidget(self.result_container)
        outer.addWidget(self.result_scroll)
        return page

    def build_settings_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 20, 22, 16)
        title = QLabel("设置")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        settings_scroll = QScrollArea()
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        settings_content = QWidget()
        settings_layout = QVBoxLayout(settings_content)
        settings_layout.setContentsMargins(0, 0, 8, 0)
        settings_scroll.setWidget(settings_content)
        layout.addWidget(settings_scroll, 1)
        group = QGroupBox("监控设置")
        group.setObjectName("settingsGroup")
        form = QGridLayout(group)
        form.setHorizontalSpacing(20)
        form.setVerticalSpacing(12)
        form.addWidget(QLabel("检查间隔（分钟）"), 0, 0)
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(1, 10080)
        self.interval_spin.setValue(int(self.config.get("check_interval_minutes", 1)))
        form.addWidget(self.interval_spin, 0, 1)
        form.addWidget(QLabel("动态类型"), 1, 0, Qt.AlignmentFlag.AlignTop)
        type_area = QHBoxLayout()
        self.type_checks = {}
        for label, key in (("视频", "DYNAMIC_TYPE_AV"), ("图文", "DYNAMIC_TYPE_DRAW"), ("转发", "DYNAMIC_TYPE_FORWARD")):
            check = QCheckBox(label)
            check.setChecked(key in self.config["followed_dynamic_types"])
            self.type_checks[key] = check
            type_area.addWidget(check)
        type_area.addStretch()
        form.addLayout(type_area, 1, 1)
        form.addWidget(QLabel("视频时长"), 2, 0)
        self.duration_combo = QComboBox()
        for label, key in (("全部视频", "all"), ("仅长视频（> 3分30秒）", "long"), ("仅短视频（≤ 3分30秒）", "short")):
            self.duration_combo.addItem(label, key)
        self.duration_combo.setCurrentIndex(self.duration_combo.findData(self.config.get("video_duration_filter", "all")))
        self.duration_combo.setToolTip("仅筛选原创视频；转发和图文不受影响。时长未知的视频仍推送。")
        form.addWidget(self.duration_combo, 2, 1)
        form.addWidget(QLabel("关闭窗口"), 3, 0)
        self.close_combo = QComboBox()
        self.close_combo.addItems(("隐藏到系统托盘", "直接退出"))
        self.close_combo.setCurrentIndex(0 if self.close_behavior_value else 1)
        form.addWidget(self.close_combo, 3, 1)
        self.startup_check = QCheckBox("登录 Windows 后自动启动并隐藏到系统托盘")
        self.startup_check.setChecked(self.saved_startup_enabled)
        form.addWidget(self.startup_check, 4, 0, 1, 2)
        settings_layout.addWidget(group)

        sound_group = QGroupBox("声音提示")
        sound_group.setObjectName("settingsGroup")
        sound_layout = QGridLayout(sound_group)
        self.sound_enabled_check = QCheckBox("发现新动态时播放声音")
        self.sound_enabled_check.setChecked(self.config.get("sound_enabled", True))
        sound_layout.addWidget(self.sound_enabled_check, 0, 0, 1, 3)
        sound_layout.addWidget(QLabel("声音来源"), 1, 0)
        self.sound_mode_combo = QComboBox()
        self.sound_mode_combo.addItems(("系统音效", "自定义 WAV"))
        self.sound_mode_combo.setCurrentIndex(0 if self.config.get("sound_mode") == "system" else 1)
        self.sound_mode_combo.currentIndexChanged.connect(self.update_sound_controls)
        sound_layout.addWidget(self.sound_mode_combo, 1, 1)
        sound_layout.addWidget(QLabel("系统音效"), 2, 0)
        self.system_sound_combo = QComboBox()
        self.system_sound_combo.addItems(tuple(SYSTEM_SOUND_LABELS.values()))
        self.system_sound_combo.setCurrentText(SYSTEM_SOUND_LABELS.get(self.config.get("system_sound"), SYSTEM_SOUND_LABELS["asterisk"]))
        sound_layout.addWidget(self.system_sound_combo, 2, 1)
        self.system_sound_test_button = QPushButton("测试声音")
        self.system_sound_test_button.clicked.connect(self.test_sound)
        sound_layout.addWidget(self.system_sound_test_button, 2, 2)
        self.sound_file_list = QListWidget()
        self.sound_file_list.setStyleSheet("QListWidget::item { padding: 0; }")
        self.sound_file_list.setMinimumHeight(100)
        self.sound_file_list.setMaximumHeight(150)
        self.sound_file_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sound_file_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sound_browse_button = QPushButton("添加提示音")
        self.sound_browse_button.clicked.connect(self.select_sound_files)
        sound_layout.addWidget(QLabel("WAV 文件"), 3, 0)
        self.sound_count_label = QLabel()
        self.sound_count_label.setObjectName("muted")
        sound_layout.addWidget(self.sound_count_label, 3, 1, 1, 2)
        sound_layout.addWidget(self.sound_file_list, 4, 1, 1, 2)
        sound_layout.addWidget(self.sound_browse_button, 5, 1)
        self.random_sound_test_button = QPushButton("随机播放")
        self.random_sound_test_button.clicked.connect(self.test_random_sound)
        sound_layout.addWidget(self.random_sound_test_button, 5, 2)
        sound_note = QLabel("每轮随机播放一个，可连续重复；文件失效或播放失败时使用默认提示音。仅记录原路径，请保留原文件。")
        sound_note.setWordWrap(True)
        sound_note.setObjectName("muted")
        sound_layout.addWidget(sound_note, 6, 0, 1, 3)
        settings_layout.addWidget(sound_group)

        qq_group = QGroupBox("QQ Bot 通知")
        qq_group.setObjectName("settingsGroup")
        qq_layout = QGridLayout(qq_group)
        self.qq_enabled_check = QCheckBox("启用官方 QQ Bot 被动回复提醒")
        self.qq_enabled_check.setChecked(self.config.get("qq_bot_enabled", False))
        qq_layout.addWidget(self.qq_enabled_check, 0, 0, 1, 2)
        qq_layout.addWidget(QLabel("AppID"), 1, 0)
        self.qq_app_id_edit = QLineEdit(self.config.get("qq_app_id", ""))
        qq_layout.addWidget(self.qq_app_id_edit, 1, 1)
        qq_layout.addWidget(QLabel("AppSecret"), 2, 0)
        self.qq_app_secret_edit = QLineEdit(self.config.get("qq_app_secret", ""))
        self.qq_app_secret_edit.setEchoMode(QLineEdit.EchoMode.Password)
        qq_layout.addWidget(self.qq_app_secret_edit, 2, 1)
        qq_layout.addWidget(QLabel("目标 OpenID"), 3, 0)
        self.qq_target_label = QLabel(self.config.get("qq_target_openid") or "首次私聊机器人后自动绑定")
        self.qq_target_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        qq_layout.addWidget(self.qq_target_label, 3, 1)
        self.qq_status_label = QLabel("未连接")
        self.qq_status_label.setObjectName("muted")
        self.qq_status_label.setWordWrap(True)
        qq_layout.addWidget(self.qq_status_label, 4, 0, 1, 2)
        qq_note = QLabel("主动推送不可用。先私聊机器人发送一条消息；之后仅在该消息 60 分钟内最多回复 5 次。需在 QQ 开放平台配置消息 URL（bilibili.com、t.bilibili.com）。AppSecret 保存在本机 config.json。")
        qq_note.setObjectName("muted")
        qq_note.setWordWrap(True)
        qq_layout.addWidget(qq_note, 5, 0, 1, 2)
        self.qq_test_button = QPushButton("发送测试通知")
        self.qq_test_button.clicked.connect(self.test_qq_notification)
        qq_layout.addWidget(self.qq_test_button, 6, 0)
        self.qq_reconnect_button = QPushButton("保存后连接")
        self.qq_reconnect_button.clicked.connect(self.save_settings)
        qq_layout.addWidget(self.qq_reconnect_button, 6, 1)
        settings_layout.addWidget(qq_group)

        email_group = QGroupBox("邮件提醒")
        email_group.setObjectName("settingsGroup")
        email_layout = QGridLayout(email_group)
        self.email_enabled_check = QCheckBox("发现新动态时发送邮件")
        self.email_enabled_check.setChecked(self.config.get("email_enabled", False))
        email_layout.addWidget(self.email_enabled_check, 0, 0, 1, 2)
        email_layout.addWidget(QLabel("SMTP 服务器"), 1, 0)
        self.smtp_host_edit = QLineEdit(self.config.get("smtp_host", ""))
        self.smtp_host_edit.setPlaceholderText("例如 smtp.example.com")
        email_layout.addWidget(self.smtp_host_edit, 1, 1, 1, 2)
        email_layout.addWidget(QLabel("端口"), 2, 0)
        self.smtp_port_spin = QSpinBox()
        self.smtp_port_spin.setRange(1, 65535)
        self.smtp_port_spin.setValue(int(self.config.get("smtp_port", 465)))
        email_layout.addWidget(self.smtp_port_spin, 2, 1)
        email_layout.addWidget(QLabel("加密方式"), 2, 2)
        self.smtp_security_combo = QComboBox()
        self.smtp_security_combo.addItem("SSL/TLS", "ssl")
        self.smtp_security_combo.addItem("STARTTLS", "starttls")
        self.smtp_security_combo.setCurrentIndex(self.smtp_security_combo.findData(self.config.get("smtp_security", "ssl")))
        email_layout.addWidget(self.smtp_security_combo, 2, 3)
        email_layout.addWidget(QLabel("发件邮箱"), 3, 0)
        self.smtp_username_edit = QLineEdit(self.config.get("smtp_username", ""))
        self.smtp_username_edit.setPlaceholderText("同时作为 SMTP 登录账号")
        email_layout.addWidget(self.smtp_username_edit, 3, 1, 1, 3)
        email_layout.addWidget(QLabel("邮箱授权码"), 4, 0)
        self.smtp_app_password_edit = QLineEdit(self.config.get("smtp_app_password", ""))
        self.smtp_app_password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        email_layout.addWidget(self.smtp_app_password_edit, 4, 1, 1, 3)
        email_layout.addWidget(QLabel("收件邮箱"), 5, 0)
        self.email_recipient_edit = QLineEdit(self.config.get("email_recipient", ""))
        email_layout.addWidget(self.email_recipient_edit, 5, 1, 1, 3)
        email_note = QLabel("请按邮箱服务商提供的 SMTP 地址、端口和授权码填写。常见端口：SSL/TLS 465、STARTTLS 587。授权码保存在本机 config.json 中。")
        email_note.setObjectName("muted")
        email_note.setWordWrap(True)
        email_layout.addWidget(email_note, 6, 0, 1, 4)
        self.email_test_button = QPushButton("发送测试邮件")
        self.email_test_button.clicked.connect(self.test_email_notification)
        email_layout.addWidget(self.email_test_button, 7, 0)
        settings_layout.addWidget(email_group)
        settings_layout.addStretch()
        save_button = QPushButton("保存设置")
        save_button.setObjectName("primaryButton")
        save_button.clicked.connect(lambda: self.save_settings())
        save_row = QHBoxLayout()
        save_row.addWidget(save_button)
        self.save_feedback_label = QLabel()
        self.save_feedback_label.setTextFormat(Qt.TextFormat.PlainText)
        self.save_feedback_label.setWordWrap(True)
        save_row.addWidget(self.save_feedback_label, 1)
        layout.addLayout(save_row)
        self.interval_spin.valueChanged.connect(self.update_settings_feedback)
        for check in (*self.type_checks.values(), self.startup_check, self.sound_enabled_check,
                      self.qq_enabled_check, self.email_enabled_check):
            check.toggled.connect(self.update_settings_feedback)
        for combo in (self.duration_combo, self.close_combo, self.sound_mode_combo, self.system_sound_combo):
            combo.currentIndexChanged.connect(self.update_settings_feedback)
        self.update_sound_controls()
        self.qq_app_id_edit.textChanged.connect(self.update_settings_feedback)
        self.qq_app_secret_edit.textChanged.connect(self.update_settings_feedback)
        for edit in (self.smtp_host_edit, self.smtp_username_edit, self.smtp_app_password_edit,
                     self.email_recipient_edit):
            edit.textChanged.connect(self.update_settings_feedback)
        self.smtp_port_spin.valueChanged.connect(self.update_settings_feedback)
        self.smtp_security_combo.currentIndexChanged.connect(self.update_settings_feedback)
        return page

    def build_log_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 20, 22, 16)
        title = QLabel("运行日志")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        self.log_text = QPlainTextEdit()
        self.log_text.setReadOnly(True)
        layout.addWidget(self.log_text)
        return page

    def build_video_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 20, 22, 16)
        title = QLabel("视频查询")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        controls = QHBoxLayout()
        self.video_input = QLineEdit()
        self.video_input.setPlaceholderText("输入 BV 号或纯数字 AV 号")
        self.video_input.returnPressed.connect(self.start_video_query)
        controls.addWidget(self.video_input, 1)
        self.video_query_button = QPushButton("查询")
        self.video_query_button.clicked.connect(self.start_video_query)
        controls.addWidget(self.video_query_button)
        self.cover_save_button = QPushButton("下载封面")
        self.cover_save_button.setEnabled(False)
        self.cover_save_button.clicked.connect(self.save_video_cover)
        controls.addWidget(self.cover_save_button)
        layout.addLayout(controls)
        self.video_status = QLabel("")
        self.video_status.setWordWrap(True)
        layout.addWidget(self.video_status)
        self.video_result = QWidget()
        content_layout = QHBoxLayout(self.video_result)
        content_layout.setContentsMargins(0, 8, 0, 0)
        content_layout.setSpacing(0)
        self.cover_label = VideoCoverLabel()
        content_layout.addWidget(self.cover_label, 2)
        self.video_scroll = QScrollArea()
        self.video_scroll.setWidgetResizable(True)
        self.video_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.video_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.video_scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.video_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        info_widget = QWidget()
        info_layout = QVBoxLayout(info_widget)
        info_layout.setContentsMargins(20, 0, 8, 0)
        info_layout.setSpacing(16)
        details = QGridLayout()
        details.setHorizontalSpacing(14)
        details.setVerticalSpacing(12)
        self.video_fields = {}
        for row, (key, label) in enumerate((("owner", "UP 主"), ("published", "发布时间"),
                                             ("duration", "时长"), ("views", "播放量"))):
            caption = QLabel(label)
            caption.setObjectName("muted")
            value = QLabel("暂无")
            value.setTextFormat(Qt.TextFormat.PlainText)
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            details.addWidget(caption, row, 0, alignment=Qt.AlignmentFlag.AlignTop)
            details.addWidget(value, row, 1)
            self.video_fields[key] = value
        details.setColumnStretch(1, 1)
        info_layout.addLayout(details)
        description_title = QLabel("简介")
        description_title.setStyleSheet("font-weight: 600;")
        info_layout.addWidget(description_title)
        self.video_description = QLabel("暂无")
        self.video_description.setTextFormat(Qt.TextFormat.PlainText)
        self.video_description.setWordWrap(True)
        self.video_description.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info_layout.addWidget(self.video_description)
        self.video_pages_section = QWidget()
        self.video_pages_layout = QVBoxLayout(self.video_pages_section)
        self.video_pages_layout.setContentsMargins(0, 0, 0, 0)
        self.video_pages_layout.setSpacing(8)
        self.video_pages_section.hide()
        info_layout.addWidget(self.video_pages_section)
        info_layout.addStretch()
        self.video_scroll.setWidget(info_widget)
        self.video_scroll.viewport().setAutoFillBackground(False)
        info_widget.setAutoFillBackground(False)
        content_layout.addWidget(self.video_scroll, 1)
        layout.addWidget(self.video_result, 1)
        return page

    def start_video_query(self):
        if self.video_busy or self.closed:
            return
        value = self.video_input.text().strip()
        if not value or not (re.fullmatch(r"[0-9]+", value) or re.fullmatch(r"BV[0-9A-Za-z]+", value)):
            self.video_status.setText("请输入 BV 号或纯数字 AV 号")
            return
        self.video_busy = True
        self.video_query_button.setEnabled(False)
        self.cover_save_button.setEnabled(False)
        self.cover_data = None
        self.cover_format = None
        self.video_title = ""
        self.cover_label.clear_image()
        self.clear_video_info()
        self.video_status.setText("正在查询视频信息")
        self.start_thread(self.video_query_worker, value)

    def video_query_worker(self, value):
        try:
            info = get_video_info(aid=value) if value.isascii() and value.isdigit() else get_video_info(bvid=value)
            self.events.put(("video_info", info))
            try:
                self.events.put(("video_cover", fetch_cover(info.get("pic"))))
            except (ValueError, OSError) as error:
                self.events.put(("video_cover_error", str(error)))
        except Exception as error:
            self.events.put(("video_error", str(error)))
        finally:
            self.events.put(("video_idle", None))

    def clear_video_info(self):
        for label in self.video_fields.values():
            label.setText("暂无")
        self.video_description.setText("暂无")
        while self.video_pages_layout.count():
            item = self.video_pages_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.video_pages_section.hide()
        self.video_scroll.verticalScrollBar().setValue(0)

    @staticmethod
    def format_video_duration(value):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return "暂无"
        hours, remainder = divmod(value, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"

    def show_video_info(self, info):
        self.video_title = str(info.get("title") or "封面")
        self.clear_video_info()
        def display(value):
            return str(value) if value is not None and value != "" else "暂无"
        owner = info.get("owner") if isinstance(info.get("owner"), dict) else {}
        stat = info.get("stat") if isinstance(info.get("stat"), dict) else {}
        pubdate = info.get("pubdate")
        try:
            published = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(pubdate)) if pubdate is not None else "暂无"
        except (TypeError, ValueError, OverflowError, OSError):
            published = "暂无"
        self.video_fields["owner"].setText(display(owner.get("name")))
        self.video_fields["published"].setText(published)
        self.video_fields["duration"].setText(self.format_video_duration(info.get("duration")))
        self.video_fields["views"].setText(display(stat.get("view")))
        self.video_description.setText(display(info.get("desc")))
        pages = info.get("pages")
        pages = [p for p in pages if isinstance(p, dict) and p] if isinstance(pages, list) else []
        if len(pages) > 1:
            heading = QLabel("分 P")
            heading.setStyleSheet("font-weight: 600;")
            self.video_pages_layout.addWidget(heading)
            for page in pages:
                label = QLabel(f"P{display(page.get('page'))}  {display(page.get('part'))}  ·  {self.format_video_duration(page.get('duration'))}")
                label.setTextFormat(Qt.TextFormat.PlainText)
                label.setWordWrap(True)
                label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                self.video_pages_layout.addWidget(label)
            self.video_pages_section.show()
        self.video_status.setText("视频信息已加载，正在读取封面")

    def show_video_cover(self, data):
        buffer = QBuffer()
        buffer.setData(QByteArray(data))
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(buffer)
        reader.canRead()
        image_format = bytes(reader.format()).decode("ascii", errors="ignore").lower()
        image = reader.read()
        if image.isNull() or not image_format:
            self.video_status.setText("封面加载失败：返回内容不是可识别的图片")
            return
        self.cover_data = data
        self.cover_format = "jpg" if image_format == "jpeg" else image_format
        self.cover_label.set_image(image)
        self.cover_save_button.setEnabled(True)
        self.video_status.setText("视频信息和封面已加载")

    def save_video_cover(self):
        if self.cover_data is None:
            return
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", self.video_title).strip(" .")[:100] or "封面"
        path, _ = QFileDialog.getSaveFileName(self, "保存封面", f"{name}.{self.cover_format}",
                                               f"图片 (*.{self.cover_format});;所有文件 (*)")
        if not path:
            return
        try:
            Path(path).write_bytes(self.cover_data)
        except OSError as error:
            self.video_status.setText(f"保存封面失败：{error}")
        else:
            self.video_status.setText(f"封面已保存：{path}")

    def switch_page(self, index):
        self.pages.setCurrentIndex(index)
        if index == 1:
            self.refresh_sound_status()
        for position, button in enumerate(self.nav_buttons):
            button.setChecked(position == index)

    def post_status(self, message):
        self.events.put(("status", message))

    def post_qr(self, path):
        self.events.put(("qr", str(path)))

    def start_thread(self, target, *args):
        threading.Thread(target=target, args=args, daemon=True).start()

    def stop_qq_gateway(self):
        self.qq_gateway_ready = False
        if not self.qq_gateway_thread:
            return
        if self.qq_gateway_thread.isRunning():
            QMetaObject.invokeMethod(self.qq_gateway_worker, "stop", Qt.ConnectionType.QueuedConnection)
            if not self.qq_gateway_thread.wait(2000):
                self.qq_gateway_thread.quit()
                self.qq_gateway_thread.wait(1000)
        self.qq_gateway_worker = None
        self.qq_gateway_thread = None

    def start_qq_gateway(self):
        self.stop_qq_gateway()
        self.qq_reply_context = None
        self.qq_token_cache = None
        self.qq_gateway_ready = False
        if not self.config.get("qq_bot_enabled"):
            if hasattr(self, "qq_status_label"):
                self.qq_status_label.setText("未启用")
            return
        app_id = self.config.get("qq_app_id", "")
        app_secret = self.config.get("qq_app_secret", "")
        if not app_id or not app_secret:
            self.events.put(("qq_status", "请填写 QQ Bot AppID 和 AppSecret 并保存"))
            return
        self.qq_token_cache = AccessTokenCache(app_id, app_secret)
        self.qq_gateway_thread = QThread(self)
        self.qq_gateway_worker = QQGatewayWorker(
            self.qq_token_cache, self.config.get("qq_target_openid", ""))
        self.qq_gateway_worker.moveToThread(self.qq_gateway_thread)
        self.qq_gateway_thread.started.connect(self.qq_gateway_worker.start)
        self.qq_gateway_worker.status.connect(lambda message: self.events.put(("qq_status", message)))
        self.qq_gateway_worker.message_context.connect(lambda context: self.events.put(("qq_context", context)))
        self.qq_gateway_worker.stopped.connect(self.qq_gateway_thread.quit)
        self.qq_gateway_thread.start()

    def notify_qq(self, dynamics, result_prefix=None):
        if not self.config.get("qq_bot_enabled"):
            if result_prefix:
                self.write_log(f"{result_prefix}未发送：QQ Bot 未启用")
            return
        if not self.qq_token_cache:
            if result_prefix:
                self.write_log(f"{result_prefix}未发送：QQ Bot 尚未连接")
            return
        context = self.qq_reply_context
        if not can_reply(context):
            message = "请先在 QQ 中私聊机器人；回复窗口过期或次数用完后需重新发消息"
            self.write_log(f"{result_prefix}未发送：{message}" if result_prefix else f"QQ 未发送：{message}")
            return
        context["sent_count"] += 1
        content = format_dynamics_message(dynamics)
        client = QQBotClient(self.qq_token_cache)
        self.start_thread(self._qq_send_worker, client, context["openid"], context["message_id"],
                          context["sent_count"], content, result_prefix)

    def _qq_send_worker(self, client, openid, message_id, message_sequence, content, result_prefix=None):
        try:
            client.send_passive_reply(openid, message_id, content, message_sequence)
            message = f"{result_prefix}已发送" if result_prefix else "QQ 被动回复已发送"
            self.events.put(("qq_send_result", message))
        except Exception as error:
            message = f"{result_prefix}发送失败：{error}" if result_prefix else f"QQ 通知发送失败：{error}"
            self.events.put(("qq_send_result", message))

    def notify_email(self, dynamics, result_prefix=None):
        if not self.config.get("email_enabled"):
            if result_prefix:
                self.write_log(f"{result_prefix}未发送：邮件提醒未启用")
            return
        self.start_thread(self._email_send_worker, dict(self.config), list(dynamics), False, result_prefix)

    def _email_send_worker(self, config, dynamics=None, test=False, result_prefix=None):
        for attempt in range(2):
            try:
                send_email(config, dynamics, test=test)
                message = f"{result_prefix}已发送" if result_prefix else "邮件提醒已发送"
                self.events.put(("email_send_result", message))
                return
            except Exception as error:
                if attempt == 0:
                    time.sleep(3)
                    continue
                message = f"{result_prefix}发送失败：{error}" if result_prefix else f"邮件提醒发送失败：{error}"
                self.events.put(("email_send_result", message))

    def test_email_notification(self):
        if self.has_unsaved_settings():
            self._report_email_test_failure("测试邮件未发送：请先保存邮件设置")
            return
        if not self.config.get("email_enabled"):
            self._report_email_test_failure("测试邮件未发送：请先启用邮件提醒")
            return
        config = dict(self.config)
        try:
            validate_email_config(config)
        except ValueError as error:
            self._report_email_test_failure(f"测试邮件未发送：{error}")
            return
        self.start_thread(self._email_send_worker, config, None, True, "测试邮件")

    def _report_email_test_failure(self, message):
        self.show_settings_error(message)
        self.write_log(message)

    def test_qq_notification(self):
        if self.has_unsaved_settings():
            self._report_qq_test_failure("QQ 测试通知未发送：请先保存 QQ Bot 设置")
            return
        if not self.config.get("qq_bot_enabled"):
            self._report_qq_test_failure("QQ 测试通知未发送：请先启用 QQ Bot")
            return
        if not self.qq_token_cache or not self.qq_gateway_ready:
            self._report_qq_test_failure("QQ 测试通知未发送：QQ Bot 尚未完成 Gateway 鉴权")
            return
        if not can_reply(self.qq_reply_context):
            self._report_qq_test_failure("QQ 测试通知未发送：请先在 QQ 中私聊机器人，确保回复窗口仍有效")
            return
        self.notify_qq([{
            "name": "QQ Bot 测试",
            "type": "video",
            "title": "QQ Bot 测试动态（非真实更新）",
            "bvid": "BV_TEST_ONLY",
        }], result_prefix="QQ 测试通知")

    def _report_qq_test_failure(self, message):
        self.show_settings_error(message)
        self.write_log(message)

    def start_login(self, force=False):
        if self.busy or self.closed:
            return
        self.start_after_login = True
        self.pause_monitoring(cancel=False)
        self.logged_in = False
        self.busy = True
        self.cancel_event.clear()
        self.status_label.setText("正在登录")
        self.show_qr_area()
        if force:
            self.client.account = None
        self.start_thread(self.login_worker, force)

    def login_worker(self, force=False):
        try:
            account = self.client.login(self.post_status, self.post_qr, force=force)
            self.events.put(("account", account))
            self.events.put(("login_success", None))
            self.events.put(("followings", self.client.get_followings()))
        except TaskCancelledError:
            self.events.put(("status", "登录任务已取消"))
        except CookieExpiredError as error:
            self.events.put(("cookie_expired", str(error)))
        except Exception as error:
            self.events.put(("error", f"登录或读取关注列表失败：{error}"))
        finally:
            self.events.put(("idle", None))

    def refresh_followings(self):
        if self.busy or not self.client.account:
            self.post_status("请先完成登录")
            return
        self.busy = True
        self.cancel_event.clear()
        self.refresh_selection_snapshot = set(self.selected_mids())
        self.start_thread(self.refresh_followings_worker)

    def refresh_followings_worker(self):
        try:
            self.events.put(("followings", self.client.get_followings()))
        except TaskCancelledError:
            self.events.put(("status", "刷新关注列表已取消"))
        except CookieExpiredError as error:
            self.events.put(("cookie_expired", str(error)))
        except Exception as error:
            self.events.put(("error", f"刷新关注列表失败：{error}"))
        finally:
            self.events.put(("idle", None))

    def selected_mids(self):
        return [self.follow_list.item(index).data(Qt.ItemDataRole.UserRole)
                for index in range(self.follow_list.count())
                if self.follow_list.item(index).checkState() == Qt.CheckState.Checked]

    def filter_followings(self, text):
        keyword = text.strip().lower()
        visible = 0
        for index in range(self.follow_list.count()):
            item = self.follow_list.item(index)
            user = item.data(Qt.ItemDataRole.UserRole + 1)
            matches = not keyword or keyword in user["name"].lower() or keyword in user["mid"]
            item.setHidden(not matches)
            visible += int(matches)
        self.follow_count_label.setText(f"显示 {visible} / 共 {len(self.followings)}")

    def _selection_changed(self, _item):
        self.config["followed_mids"] = self.selected_mids()
        self.update_settings_feedback()

    def update_sound_controls(self):
        custom = self.sound_mode_combo.currentIndex() == 1
        self.system_sound_combo.setEnabled(not custom)
        self.system_sound_test_button.setEnabled(not custom)
        self.sound_file_list.setEnabled(custom)
        self.sound_browse_button.setEnabled(custom)
        self.random_sound_test_button.setEnabled(custom and self.sound_file_list.count() > 0)

    def select_sound_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "添加提示音", "", "WAV 音频 (*.wav)")
        self.add_sound_files([str(Path(path).resolve()) for path in paths])

    def sound_files_from_ui(self):
        return [self.sound_file_list.item(index).data(Qt.ItemDataRole.UserRole)
                for index in range(self.sound_file_list.count())]

    def add_sound_files(self, paths, allow_duplicates=False):
        current = self.sound_files_from_ui()
        names = {ntpath.basename(path).lower() for path in current}
        rejected = []
        for path in normalise_sound_files(current + paths)[len(current):]:
            filename = ntpath.basename(path)
            if not allow_duplicates and filename.lower() in names:
                rejected.append(filename)
                continue
            names.add(filename.lower())
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setToolTip(path)
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(4, 2, 4, 2)
            name = QLabel(filename)
            name.setTextFormat(Qt.TextFormat.PlainText)
            name.setToolTip(path)
            name.setMinimumWidth(0)
            name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            row_layout.addWidget(name, 1)
            status = QLabel()
            status.setObjectName("soundFileStatus")
            status.setStyleSheet("color: #dc2626;")
            row_layout.addWidget(status)
            play_button = QPushButton("播放")
            play_button.clicked.connect(lambda _checked=False, file=path: self.test_sound_file(file))
            row_layout.addWidget(play_button)
            remove_button = QPushButton("移除")
            remove_button.clicked.connect(lambda _checked=False, entry=item: self.remove_sound_file(entry))
            row_layout.addWidget(remove_button)
            self.sound_file_list.addItem(item)
            self.sound_file_list.setItemWidget(item, row)
            row.ensurePolished()
            item.setSizeHint(row.sizeHint())
        self.update_sound_controls()
        self.refresh_sound_status()
        self.update_settings_feedback()
        if rejected:
            QMessageBox.warning(self, "提示音文件重名", "已跳过以下重名文件，请先重命名或移除列表中的同名项：\n" + "\n".join(dict.fromkeys(rejected)))

    def remove_sound_file(self, item):
        self.sound_file_list.takeItem(self.sound_file_list.row(item))
        self.update_sound_controls()
        self.refresh_sound_status()
        self.update_settings_feedback()

    def refresh_visible_sound_status(self):
        if not self.closed and self.pages.widget(1).isVisible():
            self.refresh_sound_status()

    def refresh_sound_status(self):
        paths = self.sound_files_from_ui()
        names = Counter(ntpath.basename(path).lower() for path in paths)
        available = 0
        for index, path in enumerate(paths):
            exists = Path(path).is_file()
            wav = Path(path).suffix.lower() == ".wav"
            available += int(exists and wav)
            errors = []
            if not exists:
                errors.append("文件不存在")
            elif not wav:
                errors.append("非 WAV 文件")
            if names[ntpath.basename(path).lower()] > 1:
                errors.append("文件名重复")
            item = self.sound_file_list.item(index)
            status = self.sound_file_list.itemWidget(item).findChild(QLabel, "soundFileStatus")
            status.setText("；".join(errors))
            status.setVisible(bool(errors))
        self.sound_count_label.setText(f"已添加 {len(paths)} 个，可用 {available} 个")

    def settings_snapshot(self, config):
        return {
            key: list(value) if isinstance(value, list) else value
            for key, value in config.items()
            if key in {"check_interval_minutes", "followed_dynamic_types", "followed_mids", "video_duration_filter",
                       "close_behavior", "sound_enabled", "sound_mode", "system_sound", "sound_files",
                       "qq_bot_enabled", "qq_app_id", "qq_app_secret", "qq_target_openid",
                       "email_enabled", "smtp_host", "smtp_port", "smtp_security", "smtp_username",
                       "smtp_app_password", "email_recipient"}
        } | {"startup_enabled": self.saved_startup_enabled}

    def settings_from_ui(self):
        return {
            "check_interval_minutes": self.interval_spin.value(),
            "followed_dynamic_types": [key for key, check in self.type_checks.items() if check.isChecked()],
            "video_duration_filter": self.duration_combo.currentData(),
            "followed_mids": self.selected_mids() if self.followings else list(self.config["followed_mids"]),
            "close_behavior": "tray" if self.close_combo.currentIndex() == 0 else "exit",
            "qq_bot_enabled": self.qq_enabled_check.isChecked(),
            "qq_app_id": self.qq_app_id_edit.text().strip(),
            "qq_app_secret": self.qq_app_secret_edit.text().strip(),
            "qq_target_openid": self.config.get("qq_target_openid", ""),
            "email_enabled": self.email_enabled_check.isChecked(),
            "smtp_host": self.smtp_host_edit.text().strip(),
            "smtp_port": self.smtp_port_spin.value(),
            "smtp_security": self.smtp_security_combo.currentData(),
            "smtp_username": self.smtp_username_edit.text().strip(),
            "smtp_app_password": self.smtp_app_password_edit.text().strip(),
            "email_recipient": self.email_recipient_edit.text().strip(),
            **self._sound_config_from_ui(),
        }

    def has_unsaved_settings(self):
        current = self.settings_from_ui()
        current["startup_enabled"] = self.startup_check.isChecked()
        # Selection order does not change which accounts are monitored.
        current["followed_mids"] = sorted(current["followed_mids"])
        saved = dict(self.saved_settings)
        saved["followed_mids"] = sorted(saved["followed_mids"])
        current["followed_dynamic_types"] = sorted(current["followed_dynamic_types"])
        saved["followed_dynamic_types"] = sorted(saved["followed_dynamic_types"])
        return current != saved

    def update_settings_feedback(self, *_args):
        if not hasattr(self, "saved_settings"):
            return
        self.saved_feedback_timer.stop()
        self.save_feedback_label.setStyleSheet("color: #b45309;")
        self.save_feedback_label.setText("有未保存的更改" if self.has_unsaved_settings() else "")

    def show_settings_error(self, message):
        self.saved_feedback_timer.stop()
        self.save_feedback_label.setStyleSheet("color: #dc2626;")
        suffix = "；有未保存的更改" if self.has_unsaved_settings() else ""
        self.save_feedback_label.setText(message + suffix)
        self.post_status(message)

    def record_saved_settings(self, show_feedback=True):
        self.saved_settings = self.settings_snapshot(self.config)
        self.update_settings_feedback()
        if show_feedback and not self.has_unsaved_settings():
            self.save_feedback_label.setStyleSheet("color: #15803d;")
            self.save_feedback_label.setText("已保存")
            self.saved_feedback_timer.start()

    def validate_sound_names(self, paths):
        names = [ntpath.basename(path).lower() for path in paths]
        if len(names) != len(set(names)):
            self.show_settings_error("提示音文件名重复，请移除冲突项后保存")
            return False
        return True

    def persist_settings(self, candidate, show_feedback=True):
        if not self.validate_sound_names(candidate["sound_files"]):
            return False
        if candidate.get("email_enabled"):
            try:
                validate_email_config(candidate)
            except ValueError as error:
                self.show_settings_error(str(error))
                return False
        previous_qq_settings = tuple(
            self.config.get(key) for key in
            ("qq_bot_enabled", "qq_app_id", "qq_app_secret", "qq_target_openid")
        )
        next_qq_settings = tuple(
            candidate.get(key) for key in
            ("qq_bot_enabled", "qq_app_id", "qq_app_secret", "qq_target_openid")
        )
        try:
            save_config(candidate)
        except OSError as error:
            self.show_settings_error(f"配置保存失败：{error}")
            return False
        self.config = candidate
        self.record_saved_settings(show_feedback=show_feedback)
        if previous_qq_settings != next_qq_settings:
            self.start_qq_gateway()
        return True

    def _sound_config_from_ui(self):
        return {
            "sound_enabled": self.sound_enabled_check.isChecked(),
            "sound_mode": "wav" if self.sound_mode_combo.currentIndex() == 1 else "system",
            "system_sound": SYSTEM_SOUND_KEYS.get(self.system_sound_combo.currentText(), "asterisk"),
            "sound_files": self.sound_files_from_ui(),
        }

    def test_sound(self):
        self.refresh_sound_status()
        sound_config = self._sound_config_from_ui()
        sound_config["sound_enabled"] = True
        sound_config["sound_mode"] = "system"
        self.play_notification_sound(sound_config)

    def test_random_sound(self):
        self.refresh_sound_status()
        sound_config = self._sound_config_from_ui()
        sound_config.update(sound_enabled=True, sound_mode="wav")
        self.play_notification_sound(sound_config)

    def test_sound_file(self, path):
        self.refresh_sound_status()
        sound_config = self._sound_config_from_ui()
        sound_config.update(sound_enabled=True, sound_mode="wav")
        self.play_notification_sound(sound_config, sound_file=path)

    def play_notification_sound(self, sound_config=None, sound_file=None):
        sound_config = self.config if sound_config is None else sound_config
        if not sound_config.get("sound_enabled", True):
            return
        if winsound is None:
            QApplication.beep()
            self.write_log("当前系统不支持 Windows 声音接口，已使用 Qt 窗口提示音")
            return
        fallback_to_default = False
        if sound_config.get("sound_mode") == "wav":
            if sound_file is None:
                available = [path for path in sound_config.get("sound_files", [])
                             if Path(path).suffix.lower() == ".wav" and Path(path).is_file()]
                sound_file = random.choice(available) if available else ""
            if sound_file and Path(sound_file).suffix.lower() == ".wav" and Path(sound_file).is_file():
                try:
                    winsound.PlaySound(sound_file, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
                    return
                except (OSError, RuntimeError) as error:
                    self.write_log(f"自定义 WAV 播放失败（{sound_file}）：{error}，已回退到默认系统提示音")
                    fallback_to_default = True
            else:
                reason = f"自定义 WAV 文件不存在或格式不是 WAV：{sound_file}" if sound_file else "提示音列表为空或没有可用的 WAV 文件"
                self.write_log(f"{reason}，已回退到默认系统提示音")
                fallback_to_default = True
        sound_types = {
            "asterisk": winsound.MB_ICONASTERISK,
            "exclamation": winsound.MB_ICONEXCLAMATION,
            "question": winsound.MB_ICONQUESTION,
            "hand": winsound.MB_ICONHAND,
        }
        try:
            winsound.PlaySound(None, 0)
            system_sound = "asterisk" if fallback_to_default else sound_config.get("system_sound", "asterisk")
            winsound.MessageBeep(sound_types.get(system_sound, winsound.MB_ICONASTERISK))
        except (OSError, RuntimeError) as error:
            self.write_log(f"播放系统提示音失败：{error}")

    def save_settings(self, show_message=True):
        types = [key for key, check in self.type_checks.items() if check.isChecked()]
        if not types:
            self.show_settings_error("至少选择一种动态类型")
            QMessageBox.warning(self, "设置错误", "至少选择一种动态类型")
            return False
        self.refresh_sound_status()
        if not self.validate_sound_names(self.sound_files_from_ui()):
            return False
        candidate = {**self.config, **self.settings_from_ui()}
        if candidate.get("email_enabled"):
            try:
                validate_email_config(candidate)
            except ValueError as error:
                self.show_settings_error(str(error))
                return False
        startup_error = None
        if show_message:
            try:
                if self.startup_check.isChecked() or self.saved_startup_enabled:
                    set_startup_enabled(self.startup_check.isChecked())
                self.saved_startup_enabled = self.startup_check.isChecked()
                self.saved_settings["startup_enabled"] = self.saved_startup_enabled
            except (OSError, RuntimeError) as error:
                startup_error = f"开机自启设置失败：{error}，其他设置已保存"
        if not self.persist_settings(candidate, show_feedback=not startup_error):
            return False
        if startup_error:
            self.show_settings_error(startup_error)
        if show_message and self.monitoring and not self.busy:
            self.schedule_next_check()
        if show_message and not startup_error:
            self.post_status(f"设置已保存：{len(self.config['followed_mids'])} 个 UP 主，间隔 {self.interval_spin.value()} 分钟")
        return startup_error is None

    def set_all_selection(self, selected):
        self.follow_list.blockSignals(True)
        for index in range(self.follow_list.count()):
            self.follow_list.item(index).setCheckState(Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked)
        self.follow_list.blockSignals(False)
        self.config["followed_mids"] = self.selected_mids()
        self.update_settings_feedback()

    def update_followings(self, followings):
        prior = self.refresh_selection_snapshot if self.refresh_selection_snapshot is not None else set(self.config.get("followed_mids", []))
        self.refresh_selection_snapshot = None
        available = {user["mid"] for user in followings}
        self.followings = followings
        self.follow_list.blockSignals(True)
        self.follow_list.clear()
        for user in followings:
            item = QListWidgetItem(f"{user['name']}\nMID: {user['mid']}")
            item.setData(Qt.ItemDataRole.UserRole, user["mid"])
            item.setData(Qt.ItemDataRole.UserRole + 1, user)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if user["mid"] in prior else Qt.CheckState.Unchecked)
            self.follow_list.addItem(item)
        self.follow_list.blockSignals(False)
        removed = prior - available
        if removed:
            self.post_status(f"以下已选 MID 已不在关注列表中，已取消监控：{', '.join(sorted(removed))}")
        self.config["followed_mids"] = sorted(prior & available)
        self.update_settings_feedback()
        self.filter_followings(self.search_edit.text())

    def toggle_monitoring(self):
        if self.monitoring:
            self.pause_monitoring()
            self.post_status("自动监控已暂停")
            return
        if self.busy:
            self.post_status("已有任务正在执行，请稍候")
            return
        if not self.logged_in or not self.followings or not self.selected_mids():
            self.post_status("请先登录、加载关注列表并选择监控对象")
            return
        if not self.save_settings(show_message=False):
            return
        self.monitoring = True
        self.cancel_event.clear()
        self.monitor_button.setText("暂停监控")
        self.monitor_state_label.setText("状态：运行中")
        self.post_status("自动监控已启动")
        self.schedule_next_check(immediate=True)

    def pause_monitoring(self, cancel=True):
        self.monitoring = False
        if cancel:
            self.cancel_event.set()
        self.check_timer.stop()
        self.next_check_at = None
        self.monitor_button.setText("开始监控")
        self.monitor_state_label.setText("状态：已暂停")
        self.check_time_label.setText(self._check_time_text())

    def schedule_next_check(self, immediate=False):
        if self.closed or not self.monitoring:
            return
        delay = 0 if immediate else self.config["check_interval_minutes"] * 60 * 1000
        self.next_check_at = time.time() + delay / 1000
        self.check_time_label.setText(self._check_time_text())
        self.check_timer.start(delay)

    def auto_check(self):
        if self.monitoring:
            if self.busy:
                self.schedule_next_check()
            else:
                self.perform_check()

    def manual_check(self):
        if self.busy:
            self.post_status("已有任务正在执行，请稍候")
            return
        if not self.logged_in or not self.selected_mids():
            self.post_status("未选择监控对象，无法检查")
            return
        if self.save_settings(show_message=False):
            self.perform_check()

    def perform_check(self):
        if self.busy or not self.logged_in:
            return
        self.busy = True
        self.cancel_event.clear()
        self.check_button.setEnabled(False)
        self.post_status("正在检查动态")
        self.start_thread(self.check_worker, list(self.config["followed_mids"]),
                          list(self.config["followed_dynamic_types"]), self.config.get("video_duration_filter", "all"))

    def check_worker(self, mids, types, duration_filter):
        try:
            def check_status(message):
                if message not in ("本次无新增动态",) and not message.startswith("发现 "):
                    self.post_status(message)
            dynamics = self.client.get_followed_dynamics(mids, types, check_status, video_duration_filter=duration_filter)
            self.events.put(("result", dynamics))
            self.events.put(("checked", time.time()))
        except TaskCancelledError:
            self.events.put(("status", "检查任务已取消"))
        except CookieExpiredError as error:
            self.events.put(("cookie_expired", str(error)))
        except Exception as error:
            self.events.put(("error", f"检查动态失败：{error}"))
        finally:
            self.events.put(("idle", None))
            self.events.put(("schedule", None))

    def process_events(self):
        try:
            while True:
                event, payload = self.events.get_nowait()
                if event == "status":
                    self.status_label.setText(payload)
                    self.write_log(payload)
                elif event == "qr":
                    self.show_qr(payload)
                elif event == "account":
                    self.account_label.setText(f"账号：{payload['name']}（MID: {payload['mid']}）")
                elif event == "login_success":
                    self.logged_in = True
                    self.show_result_area()
                    self.write_log("登录成功，二维码区域已切换为动态结果区域")
                    if self.startup_requested:
                        self.startup_requested = False
                        self.hide_to_tray()
                elif event == "followings":
                    self.update_followings(payload)
                    self.post_status(f"已加载 {len(payload)} 个关注对象")
                elif event == "result":
                    self.show_results(payload)
                    if payload:
                        self.play_notification_sound()
                        if self.hidden:
                            self.notify_tray()
                        self.notify_qq(payload)
                        self.notify_email(payload)
                elif event == "qq_status":
                    self.qq_status_label.setText(payload)
                    if payload.startswith("QQ Bot 已鉴权"):
                        self.qq_gateway_ready = True
                    elif any(marker in payload for marker in ("连接失败", "连接错误", "已断开")):
                        self.qq_gateway_ready = False
                    self.write_log(payload)
                elif event == "qq_context":
                    target = self.config.get("qq_target_openid", "")
                    if target and target != payload["openid"]:
                        continue
                    if not target:
                        self.config["qq_target_openid"] = payload["openid"]
                        try:
                            save_config(self.config)
                        except OSError as error:
                            self.write_log(f"保存 QQ 目标 OpenID 失败：{error}")
                        else:
                            self.qq_target_label.setText(payload["openid"])
                            self.saved_settings = self.settings_snapshot(self.config)
                    self.qq_reply_context = {**payload, "sent_count": 0}
                    self.write_log("已绑定 QQ 通知对象；该条私聊消息可用于 60 分钟内最多 5 次回复")
                elif event == "qq_send_result":
                    self.write_log(payload)
                elif event == "email_send_result":
                    self.write_log(payload)
                elif event == "checked":
                    self.last_check_at = payload
                    self.check_time_label.setText(self._check_time_text())
                    self.write_log("动态检查完成")
                elif event == "error":
                    self.status_label.setText("发生错误")
                    self.write_log(payload)
                elif event == "cookie_expired":
                    self.pause_monitoring()
                    self.logged_in = False
                    self.client.account = None
                    if self.hidden:
                        self._show_from_tray()
                    self.monitor_state_label.setText("状态：需要重新登录")
                    self.status_label.setText("Cookie 已失效")
                    self.show_qr_area()
                    self.qr_label.setText("登录已失效，请点击下方“重新登录”")
                    self.write_log(f"{payload}，请点击“重新登录”")
                elif event == "idle":
                    self.busy = False
                    self.check_button.setEnabled(True)
                    if self.start_after_login:
                        self.start_after_login = False
                        if self.logged_in and self.selected_mids():
                            self.toggle_monitoring()
                elif event == "schedule":
                    self.schedule_next_check()
                elif event == "video_info":
                    self.show_video_info(payload)
                elif event == "video_cover":
                    self.show_video_cover(payload)
                elif event == "video_cover_error":
                    self.video_status.setText(f"封面加载失败：{payload}")
                elif event == "video_error":
                    self.video_status.setText(f"视频查询失败：{payload}")
                elif event == "video_idle":
                    self.video_busy = False
                    self.video_query_button.setEnabled(True)
        except queue.Empty:
            pass

    def show_qr_area(self):
        self.result_stack.setCurrentWidget(self.qr_page)

    def show_result_area(self):
        self.result_stack.setCurrentWidget(self.result_page)

    def show_qr(self, path):
        self.show_qr_area()
        pixmap = QPixmap(path)
        if pixmap.isNull():
            self.write_log(f"二维码显示失败，文件位置：{path}")
            return
        self.qr_label.setPixmap(pixmap.scaled(300, 300, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        self.qr_label.setText("")
        self.qr_status_label.setText("请使用哔哩哔哩 App 扫码登录")

    def show_results(self, dynamics):
        self.show_result_area()
        if not dynamics:
            return
        for dynamic in dynamics:
            card = DynamicCard(dynamic, self.open_result_link)
            self.result_layout.insertWidget(self.result_layout.count() - 1, card)
        self.result_scroll.verticalScrollBar().setValue(self.result_scroll.verticalScrollBar().maximum())

    def open_result_link(self, url):
        try:
            if not QDesktopServices.openUrl(QUrl(url)):
                self.write_log(f"无法打开浏览器，请复制网址手动打开：{url}")
        except (webbrowser.Error, OSError, RuntimeError) as error:
            self.write_log(f"打开浏览器失败：{error}，请复制网址手动打开：{url}")

    def write_log(self, message):
        self.log_text.appendPlainText(f"[{time.strftime('%H:%M:%S')}] {message}")
        scrollbar = self.log_text.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _check_time_text(self):
        last = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.last_check_at)) if self.last_check_at else "未执行"
        if self.next_check_at and self.monitoring:
            next_time = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.next_check_at))
            return f"上次检查：{last}；下次：{next_time}"
        return f"上次检查：{last}；下次：暂停"

    def create_tray_icon(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.post_status("当前系统不支持系统托盘，无法隐藏窗口")
            return False
        self.tray_icon = QSystemTrayIcon(self.tray_normal_icon, self)
        menu = QMenu(self)
        show_action = QAction("显示窗口", self)
        show_action.triggered.connect(self._show_from_tray)
        exit_action = QAction("退出程序", self)
        exit_action.triggered.connect(self.exit_app)
        menu.addAction(show_action)
        menu.addAction(exit_action)
        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(lambda reason: self._show_from_tray() if reason == QSystemTrayIcon.ActivationReason.DoubleClick else None)
        self.tray_icon.show()
        return True

    def hide_to_tray(self):
        if self.closed:
            return False
        if self.tray_icon is None and not self.create_tray_icon():
            return False
        self.hidden = True
        self.hide()
        self.post_status("窗口已隐藏到系统托盘")
        return True

    def notify_tray(self):
        if self.tray_icon and self.hidden and not self.closed:
            self.flash_timer.start(500)

    def _flash_tray_icon(self):
        self.flash_alert = not self.flash_alert
        self.tray_icon.setIcon(self.tray_alert_icon if self.flash_alert else self.tray_normal_icon)

    def stop_tray_alert(self):
        self.flash_timer.stop()
        self.flash_alert = False
        if self.tray_icon:
            self.tray_icon.setIcon(self.tray_normal_icon)

    def _show_from_tray(self):
        if self.closed:
            return
        self.stop_tray_alert()
        self.hidden = False
        self.showNormal()
        self.activateWindow()
        self.raise_()
        self.post_status("窗口已恢复")

    def handle_window_close(self):
        if self.close_combo.currentIndex() == 0:
            self.persist_settings({**self.config, "close_behavior": "tray"}, show_feedback=False)
            return self.hide_to_tray()
        else:
            self.exit_app()
            return True

    def closeEvent(self, event):
        if not self.closed and self.close_combo.currentIndex() == 0:
            if self.handle_window_close():
                event.ignore()
            else:
                self.exit_app()
                event.accept()
        else:
            event.accept()

    def exit_app(self):
        if self.closed:
            return
        self.closed = True
        self.monitoring = False
        self.cancel_event.set()
        self.check_timer.stop()
        self.event_timer.stop()
        self.sound_status_timer.stop()
        self.saved_feedback_timer.stop()
        self.stop_tray_alert()
        self.stop_qq_gateway()
        if self.tray_icon:
            self.tray_icon.hide()
        QApplication.quit()


def run_app(startup=False):
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("BilibiliNotifier")
    window = BilibiliMonitorApp(startup=startup)
    window.show()
    return app.exec()


if __name__ == "__main__":
    run_app()
