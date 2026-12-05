"""Bounded cover retrieval for the video information page."""

from urllib.parse import urlparse

import requests


MAX_COVER_BYTES = 10 * 1024 * 1024


def fetch_cover(url):
    if not isinstance(url, str) or urlparse(url).scheme not in ("http", "https") or not urlparse(url).netloc:
        raise ValueError("没有有效的封面地址")
    try:
        with requests.get(url, stream=True, timeout=(5, 15)) as response:
            response.raise_for_status()
            chunks = []
            size = 0
            for chunk in response.iter_content(64 * 1024):
                size += len(chunk)
                if size > MAX_COVER_BYTES:
                    raise ValueError("封面图片超过 10 MB")
                chunks.append(chunk)
        return b"".join(chunks)
    except requests.Timeout as error:
        raise ValueError("封面下载超时") from error
    except requests.RequestException as error:
        raise ValueError(f"封面下载失败：{error}") from error
