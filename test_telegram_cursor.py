import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import unified_bridge


class TelegramCursorTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.original_path = unified_bridge.TELEGRAM_CURSOR_PATH
        unified_bridge.TELEGRAM_CURSOR_PATH = Path(self.tmpdir.name) / "offset"

    def tearDown(self):
        unified_bridge.TELEGRAM_CURSOR_PATH = self.original_path
        self.tmpdir.cleanup()

    def test_missing_or_invalid_cursor_is_not_replayed(self):
        self.assertIsNone(unified_bridge.load_telegram_offset())
        unified_bridge.TELEGRAM_CURSOR_PATH.write_text("not-an-offset", encoding="utf-8")
        self.assertIsNone(unified_bridge.load_telegram_offset())

    def test_saved_cursor_round_trips(self):
        unified_bridge.save_telegram_offset(12345)
        self.assertEqual(12345, unified_bridge.load_telegram_offset())

    def test_notification_uses_http_client_post(self):
        connections = []

        class Response:
            status = 200

            def read(self):
                return b'{"ok": true}'

        class Connection:
            def __init__(self, host, timeout):
                self.host = host
                self.timeout = timeout
                self.request_args = None
                connections.append(self)

            def request(self, *args, **kwargs):
                self.request_args = (args, kwargs)

            def getresponse(self):
                return Response()

            def close(self):
                pass

        with patch.object(unified_bridge.http.client, "HTTPSConnection", Connection):
            self.assertTrue(unified_bridge.send_telegram("test notification"))
        args, kwargs = connections[0].request_args
        self.assertEqual("POST", args[0])
        self.assertEqual("/bot%s/sendMessage" % unified_bridge.TELEGRAM_TOKEN, args[1])
        self.assertIn("chat_id=", kwargs["body"])


if __name__ == "__main__":
    unittest.main()
