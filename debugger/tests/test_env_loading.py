import os
import tempfile
import unittest
from pathlib import Path

from agent import load_local_env


class EnvLoadingTests(unittest.TestCase):
    def test_explicit_env_file_sets_missing_values(self):
        key = "AUTOSCOPE_TEST_ENV_FILE_ONLY"
        original = os.environ.get(key)
        try:
            os.environ.pop(key, None)
            with tempfile.TemporaryDirectory() as tmpdir:
                env_file = Path(tmpdir) / ".env"
                env_file.write_text(f"{key}=loaded_from_file\n", encoding="utf-8")
                load_local_env(env_file)
            self.assertEqual(os.environ.get(key), "loaded_from_file")
        finally:
            if original is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = original

    def test_explicit_env_file_does_not_override_existing_values(self):
        key = "AUTOSCOPE_TEST_ENV_OVERRIDE"
        original = os.environ.get(key)
        try:
            os.environ[key] = "already_set"
            with tempfile.TemporaryDirectory() as tmpdir:
                env_file = Path(tmpdir) / ".env"
                env_file.write_text(f"{key}=from_file\n", encoding="utf-8")
                load_local_env(env_file)
            self.assertEqual(os.environ.get(key), "already_set")
        finally:
            if original is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = original


if __name__ == "__main__":
    unittest.main()
