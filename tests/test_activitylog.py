import tempfile
import unittest
from pathlib import Path

from mini1voice.activitylog import ActivityLog, redact


class ActivityLogTests(unittest.TestCase):
    def test_secrets_are_redacted(self):
        text = (
            "Authorization: Bearer abc.def.ghi\n"
            '{"password": "hunter2", "access_token": "tok123"}\n'
            "Создан владелец HA: admin / MyVerySecretPassword\n"
            "--password secretpass --api_key=xyz"
        )
        clean = redact(text)
        for secret in ("abc.def.ghi", "hunter2", "tok123", "MyVerySecretPassword", "secretpass", "xyz"):
            self.assertNotIn(secret, clean)
        self.assertIn("[скрыто]", clean)

    def test_log_appends_and_has_no_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = ActivityLog(Path(tmp))
            log.session_start("test")
            log.write("ACTION", "start; password=abc")
            log.write("ACTION", "second")
            data = log.path.read_text(encoding="utf-8")
            self.assertIn("ACTION: start; password=[скрыто]", data)
            self.assertIn("ACTION: second", data)
            self.assertNotIn("abc\n", data.replace("password=[скрыто]", ""))


if __name__ == "__main__":
    unittest.main()
