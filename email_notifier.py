"""SMTP email notifications for newly discovered Bilibili dynamics."""

import smtplib
import ssl
from email.message import EmailMessage
from email.utils import parseaddr


SMTP_TIMEOUT_SECONDS = 15


def validate_email_config(config):
    if not config.get("smtp_host", "").strip():
        raise ValueError("请填写 SMTP 服务器")
    try:
        port = int(config.get("smtp_port", 0))
    except (TypeError, ValueError):
        raise ValueError("SMTP 端口必须是 1 到 65535 之间的数字") from None
    if not 1 <= port <= 65535:
        raise ValueError("SMTP 端口必须是 1 到 65535 之间的数字")
    if config.get("smtp_security") not in ("ssl", "starttls"):
        raise ValueError("请选择 SSL/TLS 或 STARTTLS 加密方式")
    username = config.get("smtp_username", "").strip()
    recipient = config.get("email_recipient", "").strip()
    if not _looks_like_email(username):
        raise ValueError("请填写有效的发件邮箱")
    if not config.get("smtp_app_password", "").strip():
        raise ValueError("请填写邮箱授权码")
    if not _looks_like_email(recipient):
        raise ValueError("请填写有效的收件邮箱")


def build_email_message(config, dynamics=None, test=False):
    message = EmailMessage()
    message["From"] = config["smtp_username"].strip()
    message["To"] = config["email_recipient"].strip()
    if test:
        message["Subject"] = "B站关注动态提醒测试"
        message.set_content("这是一封测试邮件，说明邮件提醒设置已成功。")
        return message

    dynamics = list(dynamics or [])
    message["Subject"] = f"B站关注动态：{len(dynamics)} 条新动态"
    lines = [f"本轮发现 {len(dynamics)} 条新动态："]
    for index, dynamic in enumerate(dynamics, 1):
        kind = dynamic.get("type")
        if kind in ("video", "forward_video"):
            url = f"https://www.bilibili.com/video/{dynamic.get('bvid', '')}"
        else:
            url = f"https://t.bilibili.com/{dynamic.get('dynamic_id', '')}"
        lines.extend((
            "",
            f"{index}. {dynamic.get('name') or '未知 UP 主'}：{dynamic.get('title') or '新动态'}",
            url,
        ))
    message.set_content("\n".join(lines))
    return message


def send_email(config, dynamics=None, test=False):
    validate_email_config(config)
    message = build_email_message(config, dynamics, test=test)
    host = config["smtp_host"].strip()
    port = int(config["smtp_port"])
    username = config["smtp_username"].strip()
    password = config["smtp_app_password"]
    tls_context = ssl.create_default_context()

    if config["smtp_security"] == "ssl":
        with smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT_SECONDS, context=tls_context) as server:
            server.login(username, password)
            server.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT_SECONDS) as server:
            server.ehlo()
            server.starttls(context=tls_context)
            server.ehlo()
            server.login(username, password)
            server.send_message(message)


def _looks_like_email(value):
    address = parseaddr(value)[1]
    return bool(address and "@" in address and not any(char.isspace() for char in address))
