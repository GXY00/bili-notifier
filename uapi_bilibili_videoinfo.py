"""Query Bilibili video details through UAPI."""

import argparse
import json
import re
import sys

import requests


API_URL = "https://uapis.cn/api/v1/social/bilibili/videoinfo"


class UAPIError(RuntimeError):
    """A UAPI request or response failed."""


def get_video_info(*, aid=None, bvid=None):
    """Return the complete response object for exactly one video identifier."""
    if (aid is None) == (bvid is None):
        raise ValueError("请提供 aid 或 bvid 中的一个")
    if aid is not None:
        if not isinstance(aid, str) or not re.fullmatch(r"[0-9]+", aid):
            raise ValueError("aid 必须是纯数字字符串")
        params = {"aid": aid}
    else:
        if not isinstance(bvid, str) or not bvid.strip() or bvid != bvid.strip():
            raise ValueError("bvid 必须是非空字符串，且首尾不能有空格")
        params = {"bvid": bvid}

    try:
        response = requests.get(
            API_URL, params=params,
            timeout=15, allow_redirects=False,
        )
    except requests.Timeout as error:
        raise UAPIError("查询视频超时") from error
    except requests.RequestException as error:
        raise UAPIError("查询视频时发生网络错误") from error

    if not 200 <= response.status_code < 300:
        detail = response.text[:1000]
        message = f"UAPI 请求失败（HTTP {response.status_code}）"
        if response.status_code == 429:
            message += "：请求受到限流，请稍后重试"
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                message += f"（Retry-After: {retry_after}）"
        if detail:
            message += f"：{detail}"
        raise UAPIError(message)
    try:
        payload = response.json()
    except ValueError as error:
        raise UAPIError("UAPI 返回了无效的 JSON") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("bvid"), str) or not payload["bvid"]:
        raise UAPIError("UAPI 返回的视频详情格式无效")
    return payload


def main():
    parser = argparse.ArgumentParser(description="查询 B 站视频详情")
    identifiers = parser.add_mutually_exclusive_group(required=True)
    identifiers.add_argument("--aid", help="纯数字 AV 号")
    identifiers.add_argument("--bvid", help="BV 号")
    args = parser.parse_args()
    try:
        result = get_video_info(aid=args.aid, bvid=args.bvid)
    except (ValueError, UAPIError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
