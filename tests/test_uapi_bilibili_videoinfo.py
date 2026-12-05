import unittest
from unittest.mock import Mock, patch

import requests

from uapi_bilibili_videoinfo import API_URL, UAPIError, get_video_info


class VideoInfoTests(unittest.TestCase):
    @patch.dict("os.environ", {}, clear=True)
    @patch("uapi_bilibili_videoinfo.requests.get")
    def test_success_returns_full_response(self, get):
        payload = {"bvid": "BV17x411w79F", "owner": {"name": "test"}, "pages": [{"cid": 1}]}
        get.return_value = Mock(status_code=200, json=Mock(return_value=payload))
        self.assertEqual(get_video_info(bvid=payload["bvid"]), payload)
        get.assert_called_once_with(API_URL, params={"bvid": payload["bvid"]},
                                    timeout=15, allow_redirects=False)

    @patch("uapi_bilibili_videoinfo.requests.get")
    def test_aid_and_errors(self, get):
        get.return_value = Mock(status_code=429, text="limited", headers={"Retry-After": "10"})
        with self.assertRaisesRegex(UAPIError, "429.*Retry-After: 10"):
            get_video_info(aid="123")
        self.assertEqual(get.call_args.kwargs["params"], {"aid": "123"})
        get.side_effect = requests.Timeout()
        with self.assertRaisesRegex(UAPIError, "超时"):
            get_video_info(aid="123")
        get.side_effect = requests.ConnectionError()
        with self.assertRaisesRegex(UAPIError, "网络"):
            get_video_info(aid="123")

    @patch("uapi_bilibili_videoinfo.requests.get")
    def test_invalid_responses(self, get):
        get.return_value = Mock(status_code=400, text="bad request", headers={})
        with self.assertRaisesRegex(UAPIError, "400.*bad request"):
            get_video_info(aid="1")
        get.return_value = Mock(status_code=200, json=Mock(side_effect=ValueError()))
        with self.assertRaisesRegex(UAPIError, "JSON"):
            get_video_info(aid="1")
        get.return_value = Mock(status_code=200, json=Mock(return_value={}))
        with self.assertRaisesRegex(UAPIError, "格式"):
            get_video_info(aid="1")

    def test_validation(self):
        for args in ({}, {"aid": "1", "bvid": "BV1"}, {"aid": "12x"}, {"bvid": " "}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                get_video_info(**args)


if __name__ == "__main__":
    unittest.main()
