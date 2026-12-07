"""Official QQ Bot gateway and limited passive C2C replies."""

import json
import threading
import time

import requests
from PySide6.QtCore import QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtNetwork import QAbstractSocket
from PySide6.QtWebSockets import QWebSocket


TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
GATEWAY_URL = "https://api.sgroup.qq.com/gateway/bot"
MESSAGE_URL = "https://api.sgroup.qq.com/v2/users/{}/messages"
REPLY_WINDOW_SECONDS = 60 * 60
MAX_REPLIES_PER_MESSAGE = 5
MAX_MESSAGE_LENGTH = 1800


class AccessTokenCache:
    def __init__(self, app_id, app_secret):
        self.app_id = app_id
        self.app_secret = app_secret
        self._token = None
        self._expires_at = 0
        self._lock = threading.Lock()

    def get(self):
        with self._lock:
            if self._token and time.time() < self._expires_at - 60:
                return self._token
            response = requests.post(TOKEN_URL, json={
                "appId": self.app_id,
                "clientSecret": self.app_secret,
            }, timeout=10)
            response.raise_for_status()
            payload = response.json()
            token = payload.get("access_token")
            if not token:
                raise RuntimeError(payload.get("message") or "QQ Bot 未返回 access_token")
            self._token = token
            self._expires_at = time.time() + int(payload.get("expires_in", 7200))
            return self._token


def format_dynamics_message(dynamics):
    lines = ["Bilibili 发现新动态："]
    for dynamic in dynamics:
        author = dynamic.get("name", "未知 UP 主")
        title = dynamic.get("title") or "新动态"
        if dynamic.get("type") in ("video", "forward_video"):
            url = f"https://www.bilibili.com/video/{dynamic.get('bvid', '')}"
        else:
            url = f"https://t.bilibili.com/{dynamic.get('dynamic_id', '')}"
        item = f"\n{author}：{title}"
        if url:
            item += f"\n{url}"
        if sum(map(len, lines)) + len(item) > MAX_MESSAGE_LENGTH:
            lines.append("\n其余动态请在程序中查看。")
            break
        lines.append(item)
    return "".join(lines)[:MAX_MESSAGE_LENGTH]


def can_reply(context, now=None):
    if not context:
        return False
    now = time.monotonic() if now is None else now
    return (
        now - context["received_at"] < REPLY_WINDOW_SECONDS
        and context["sent_count"] < MAX_REPLIES_PER_MESSAGE
    )


class QQBotClient:
    def __init__(self, token_cache=None):
        self.token_cache = token_cache

    def send_passive_reply(self, openid, message_id, content, message_sequence):
        token = self.token_cache.get()
        response = requests.post(
            MESSAGE_URL.format(openid),
            headers={"Authorization": f"QQBot {token}"},
            json={
                "msg_type": 0,
                "content": content,
                "msg_id": message_id,
                "msg_seq": message_sequence,
            },
            timeout=10,
        )
        response.raise_for_status()
        payload = response.json() if response.content else {}
        if payload.get("code", 0) not in (0, None):
            raise RuntimeError(payload.get("message") or f"QQ Bot 返回错误码 {payload['code']}")


class QQGatewayWorker(QObject):
    status = Signal(str)
    message_context = Signal(dict)
    stopped = Signal()

    def __init__(self, token_cache, target_openid=""):
        super().__init__()
        self.token_cache = token_cache
        self.target_openid = target_openid
        self.socket = None
        self.heartbeat_timer = None
        self.reconnect_timer = None
        self.sequence = None
        self.stopping = False

    @Slot()
    def start(self):
        self.socket = QWebSocket()
        self.socket.connected.connect(self._on_connected)
        self.socket.textMessageReceived.connect(self._on_message)
        self.socket.disconnected.connect(self._schedule_reconnect)
        self.socket.errorOccurred.connect(lambda _error: self.status.emit(f"QQ Bot 连接错误：{self.socket.errorString()}"))
        self.heartbeat_timer = QTimer(self)
        self.heartbeat_timer.timeout.connect(self._heartbeat)
        self.reconnect_timer = QTimer(self)
        self.reconnect_timer.setSingleShot(True)
        self.reconnect_timer.timeout.connect(self._connect)
        self._connect()

    @Slot()
    def _connect(self):
        if self.stopping:
            return
        try:
            token = self.token_cache.get()
            response = requests.get(
                GATEWAY_URL,
                headers={"Authorization": f"QQBot {token}"},
                timeout=10,
            )
            response.raise_for_status()
            gateway = response.json().get("url")
            if not gateway:
                raise RuntimeError("QQ Bot Gateway 未返回连接地址")
            self.socket.open(QUrl(gateway))
            self.status.emit("正在连接 QQ Bot Gateway")
        except Exception as error:
            self.status.emit(f"QQ Bot Gateway 连接失败：{error}")
            self._schedule_reconnect()

    @Slot()
    def _on_connected(self):
        self.status.emit("QQ Bot Gateway 已连接，等待协议握手")

    @Slot(str)
    def _on_message(self, raw_message):
        try:
            packet = json.loads(raw_message)
            operation = packet.get("op")
            if packet.get("s") is not None:
                self.sequence = packet["s"]
            if operation == 10:
                interval = packet["d"].get("heartbeat_interval", 45000)
                self.heartbeat_timer.start(max(1000, interval))
                self.socket.sendTextMessage(json.dumps({
                    "op": 2,
                    "d": {
                        "token": f"QQBot {self.token_cache.get()}",
                        "intents": 1 << 25,
                        "shard": [0, 1],
                        "properties": {"$os": "windows", "$browser": "bilibili-notifier", "$device": "bilibili-notifier"},
                    },
                }))
            elif operation == 1:
                self._heartbeat()
            elif operation == 7:
                self.socket.close()
            elif operation == 9:
                self.socket.close()
            elif operation == 0:
                self._dispatch_event(packet.get("t"), packet.get("d") or {})
        except Exception as error:
            self.status.emit(f"QQ Bot Gateway 事件处理失败：{error}")

    def _dispatch_event(self, event_name, data):
        if event_name == "READY":
            self.status.emit("QQ Bot 已鉴权，等待 QQ 私聊消息")
        elif event_name == "C2C_MESSAGE_CREATE":
            author = data.get("author") or {}
            openid = author.get("user_openid")
            message_id = data.get("id")
            if not openid or not message_id:
                return
            if self.target_openid and self.target_openid != openid:
                return
            self.message_context.emit({
                "openid": openid,
                "message_id": message_id,
                "received_at": time.monotonic(),
            })
            self.status.emit("收到 QQ 用户消息，被动回复窗口已开启 60 分钟")

    @Slot()
    def _heartbeat(self):
        if self.socket and self.socket.state() == QAbstractSocket.SocketState.ConnectedState:
            self.socket.sendTextMessage(json.dumps({"op": 1, "d": self.sequence}))

    @Slot()
    def _schedule_reconnect(self):
        if self.stopping or not self.reconnect_timer:
            return
        self.heartbeat_timer.stop()
        if not self.reconnect_timer.isActive():
            self.status.emit("QQ Bot Gateway 已断开，5 秒后重连")
            self.reconnect_timer.start(5000)

    @Slot()
    def stop(self):
        self.stopping = True
        if self.heartbeat_timer:
            self.heartbeat_timer.stop()
        if self.reconnect_timer:
            self.reconnect_timer.stop()
        if self.socket:
            self.socket.close()
        self.stopped.emit()
