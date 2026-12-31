"""Global persistent logging (state dir log file, tee, rotation)."""

import os
import tempfile
import unittest
from unittest import mock

from tabbridge import logging_setup


class LoggingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(
            os.environ, {"XDG_STATE_HOME": self.tmp.name, "TABBRIDGE_LOG_DIR": ""}
        )
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_log_path_under_state_dir(self):
        path = logging_setup.log_path()
        self.assertEqual(
            str(path), os.path.join(self.tmp.name, "tabbridge", "logs", "tabbridge.log")
        )

    def test_log_line_creates_file_and_writes(self):
        logging_setup.log_line("hello world", source="test")
        text = logging_setup.log_path().read_text(encoding="utf-8")
        self.assertIn("[test] hello world", text)
        self.assertRegex(text, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3} \[\d+\] ")

    def test_long_line_truncated(self):
        logging_setup.log_line("x" * 5000)
        text = logging_setup.log_path().read_text(encoding="utf-8")
        self.assertIn("截断", text)
        self.assertLess(len(text), 3000)

    def test_rotation(self):
        path = logging_setup.log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("a" * 100, encoding="utf-8")
        with mock.patch.object(logging_setup, "MAX_BYTES", 50):
            logging_setup.log_line("after rotate")
        self.assertTrue(path.with_name("tabbridge.log.1").exists())
        self.assertIn("after rotate", path.read_text(encoding="utf-8"))
        self.assertNotIn("after rotate", path.with_name("tabbridge.log.1").read_text(encoding="utf-8"))

    def test_tee_writes_both(self):
        import io

        class FakeStream(io.StringIO):
            pass

        stream = FakeStream()
        logging_setup._installed = False
        with mock.patch.object(logging_setup, "install_global_logging"):
            pass
        tee = logging_setup._Tee(stream)
        tee.write("line one\nline two\n")
        tee.flush()
        self.assertIn("line one", stream.getvalue())
        text = logging_setup.log_path().read_text(encoding="utf-8")
        self.assertIn("line one", text)
        self.assertIn("line two", text)


if __name__ == "__main__":
    unittest.main()
