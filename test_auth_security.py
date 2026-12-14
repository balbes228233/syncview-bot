import hashlib
import hmac
import json
import os
import time
import unittest
from urllib.parse import urlencode

import server


class TelegramInitDataTests(unittest.TestCase):
    def setUp(self):
        self.old_token = server.BOT_TOKEN
        server.BOT_TOKEN = "test-token"

    def tearDown(self):
        server.BOT_TOKEN = self.old_token

    def signed(self, user=None, auth_date=None):
        fields = {
            "auth_date": str(auth_date or int(time.time())),
            "query_id": "AAE-test",
            "user": json.dumps(user or {"id": 12345, "first_name": "Test"}, separators=(",", ":")),
        }
        check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        secret = hmac.new(b"WebAppData", server.BOT_TOKEN.encode(), hashlib.sha256).digest()
        fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        return urlencode(fields)

    def test_valid_data_returns_verified_user(self):
        result = server.verify_telegram_init_data(self.signed())
        self.assertEqual(result["id"], 12345)
        self.assertEqual(result["first_name"], "Test")

    def test_tampered_data_rejected(self):
        data = self.signed().replace("Test", "Forged")
        self.assertIsNone(server.verify_telegram_init_data(data))

    def test_expired_data_rejected(self):
        self.assertIsNone(server.verify_telegram_init_data(self.signed(auth_date=int(time.time()) - 90000)))

    def test_missing_token_rejected(self):
        server.BOT_TOKEN = ""
        self.assertIsNone(server.verify_telegram_init_data(self.signed()))


if __name__ == "__main__":
    unittest.main()
