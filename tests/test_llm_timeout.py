import io
import json
import os
import unittest
import urllib.error
from unittest.mock import patch

from tara_core import llm


class LLMTimeoutTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {}, clear=True).start()
        patch.object(llm, "load_env_file").start()
        self.urlopen = patch.object(llm.urllib.request, "urlopen").start()

    def post(self):
        return llm._post_json(
            "https://example.invalid/v1/messages",
            {"Content-Type": "application/json"},
            {"model": "test-model"},
        )

    def test_configured_timeout(self):
        os.environ["TARA_LLM_TIMEOUT_SECONDS"] = "420"
        response = self.urlopen.return_value.__enter__.return_value
        response.read.return_value = b'{"ok": true}'
        self.assertEqual(self.post(), {"ok": True})
        self.assertEqual(self.urlopen.call_args.kwargs["timeout"], 420)

    def test_default_and_invalid_values(self):
        self.assertEqual(llm._request_timeout_seconds(), 300)
        for value in ("not-a-number", "0", "-1", "1801"):
            with self.subTest(value=value):
                os.environ["TARA_LLM_TIMEOUT_SECONDS"] = value
                self.assertEqual(llm._request_timeout_seconds(), 300)

    def test_socket_read_timeout_becomes_gateway_timeout(self):
        response = self.urlopen.return_value.__enter__.return_value
        response.read.side_effect = TimeoutError("The read operation timed out")
        with self.assertRaises(llm.LLMError) as raised:
            self.post()
        self.assertEqual(raised.exception.status_code, 504)
        self.assertIn("300", str(raised.exception))
        self.assertIn("TARA_LLM_TIMEOUT_SECONDS", str(raised.exception))
        self.assertIn("已连接", str(raised.exception))

    def test_wrapped_url_timeout_becomes_gateway_timeout(self):
        self.urlopen.side_effect = urllib.error.URLError(TimeoutError("timed out"))
        with self.assertRaises(llm.LLMError) as raised:
            self.post()
        self.assertEqual(raised.exception.status_code, 504)
        self.assertIn("等待上游 HTTP 响应", str(raised.exception))

    def test_stream_timeout_after_first_event_identifies_read_phase(self):
        class DelayedResponse:
            def readline(self):
                return b'data: {"type":"ping"}\n'
            def __iter__(self):
                yield b"\n"
                raise TimeoutError("timed out")
        self.urlopen.return_value.__enter__.return_value = DelayedResponse()
        with self.assertRaises(llm.LLMError) as raised:
            llm._post_json("https://example.invalid", {"anthropic-version":"2023-06-01"}, {"stream":True})
        self.assertEqual(raised.exception.status_code,504)
        self.assertIn("已收到流式数据",str(raised.exception))

    def test_skeleton_timeout_is_bounded_and_classifies_response_start(self):
        os.environ["TARA_LLM_TIMEOUT_SECONDS"] = "300"
        os.environ["TARA_DIAGRAM_SKELETON_TIMEOUT_SECONDS"] = "90"
        self.urlopen.side_effect = TimeoutError("Read timed out")
        with self.assertRaises(llm.LLMResponseStartTimeout) as raised:
            llm._post_json("https://example.invalid", {}, {"stream": True}, stream_schema="systems")
        self.assertEqual(raised.exception.status_code, 504)
        self.assertIn("TARA_DIAGRAM_SKELETON_TIMEOUT_SECONDS", str(raised.exception))
        self.assertEqual(self.urlopen.call_args.kwargs["timeout"], 90)
        os.environ["TARA_LLM_TIMEOUT_SECONDS"] = "40"
        self.assertEqual(llm.skeleton_timeout_seconds(), 40)

    def test_auth_error_still_reported(self):
        self.urlopen.side_effect = urllib.error.HTTPError(
            "https://example.invalid", 401, "Unauthorized", {},
            io.BytesIO(json.dumps({"error": {"message": "invalid key"}}).encode()),
        )
        with self.assertRaises(llm.LLMError) as raised:
            self.post()
        self.assertIn("Authentication failed (401)", str(raised.exception))
        self.assertEqual(raised.exception.status_code, 500)


if __name__ == "__main__":
    unittest.main()
