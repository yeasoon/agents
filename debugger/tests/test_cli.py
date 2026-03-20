import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from autoscope_debugger import cli


REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO_ROOT = REPO_ROOT / "demo_project"
DEMO_ERROR = (
    "The order flow returns original_total=108.0, but the original total "
    "should remain 120.0 after discounting."
)


class CLITests(unittest.TestCase):
    def test_parse_env_overrides_accepts_key_value_pairs(self):
        overrides = cli.parse_env_overrides(["ALPHA=1", "BETA=two"])
        self.assertEqual(overrides, {"ALPHA": "1", "BETA": "two"})

    def test_parse_env_overrides_rejects_invalid_pairs(self):
        with self.assertRaises(ValueError):
            cli.parse_env_overrides(["MISSING_SEPARATOR"])

    def test_json_output_mode_emits_machine_readable_json_only(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(
                [
                    "--project-root",
                    str(DEMO_ROOT),
                    "--cwd",
                    str(DEMO_ROOT),
                    "--command",
                    "python3 -m app.main ORDER-42",
                    "--error-description",
                    DEMO_ERROR,
                    "--heuristic",
                    "--output",
                    "json",
                ]
            )

        output = stdout.getvalue()
        data = json.loads(output)
        self.assertEqual(exit_code, 0)
        self.assertNotIn("AutoScope Binary Debugger", output)
        self.assertEqual(data["final_suspect"]["function"], "apply_discount")
        self.assertEqual(data["entry_source"], "runtime_main_guard")


if __name__ == "__main__":
    unittest.main()
