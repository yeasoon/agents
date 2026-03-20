import tempfile
import unittest
from pathlib import Path

from agent import AutoScopeAgent


REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO_ROOT = REPO_ROOT / "demo_project"
DEMO_ERROR = (
    "The order flow returns original_total=108.0, but the original total "
    "should remain 120.0 after discounting."
)


class AgentWorkflowTests(unittest.TestCase):
    def test_demo_project_heuristic_run_finds_discount_bug(self):
        report = AutoScopeAgent().run(
            project_root=str(DEMO_ROOT),
            failing_command="python3 -m app.main ORDER-42",
            command_cwd=str(DEMO_ROOT),
            error_description=DEMO_ERROR,
            emit_progress=False,
        )

        data = report.to_dict()
        self.assertEqual(data["entry_file"], "app/main.py")
        self.assertEqual(data["entry_function"], "main")
        self.assertEqual(data["entry_source"], "runtime_main_guard")
        self.assertEqual(data["chain_source"], "runtime_trace_pruned")
        self.assertEqual(data["command_result"]["exception_type"], "ValueError")
        self.assertEqual(data["final_suspect"]["function"], "apply_discount")
        self.assertEqual(data["final_suspect"]["file"], "app/pricing.py")
        self.assertIn("apply_discount", report.summary())
        self.assertGreaterEqual(len(data["decision_log"]), 2)

    def test_top_level_script_entry_is_detected(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            app_dir = project_root / "app"
            app_dir.mkdir()

            (app_dir / "__init__.py").write_text("", encoding="utf-8")
            (project_root / "runner.py").write_text(
                "from app.worker import run_job\n"
                "\n"
                "result = run_job()\n"
                "if result['status'] != 'ok':\n"
                "    raise ValueError(f\"status should stay ok, got {result['status']}\")\n",
                encoding="utf-8",
            )
            (app_dir / "worker.py").write_text(
                "from app.helpers import apply_bad_update, load_config\n"
                "\n"
                "def run_job():\n"
                "    config = load_config()\n"
                "    updated = apply_bad_update(config)\n"
                "    return {'status': updated['status']}\n",
                encoding="utf-8",
            )
            (app_dir / "helpers.py").write_text(
                "def load_config():\n"
                "    return {'status': 'ok'}\n"
                "\n"
                "def apply_bad_update(config):\n"
                "    config['status'] = 'bad'\n"
                "    return config\n",
                encoding="utf-8",
            )

            report = AutoScopeAgent().run(
                project_root=str(project_root),
                failing_command="python3 runner.py",
                command_cwd=str(project_root),
                error_description="The top-level runner should preserve status='ok'.",
                emit_progress=False,
            )

            data = report.to_dict()
            self.assertEqual(data["entry_file"], "runner.py")
            self.assertEqual(data["entry_function"], "run_job")
            self.assertEqual(data["entry_source"], "runtime_top_level")
            self.assertEqual(data["chain_source"], "runtime_trace_pruned")
            self.assertEqual(data["final_suspect"]["function"], "apply_bad_update")
            self.assertEqual(data["final_suspect"]["file"], "app/helpers.py")

    def test_llm_failure_falls_back_to_heuristic(self):
        class FailingLLM:
            def __init__(self):
                self.calls = 0

            def complete(self, messages):
                self.calls += 1
                raise RuntimeError("simulated llm timeout")

        failing_llm = FailingLLM()
        report = AutoScopeAgent(llm_client=failing_llm).run(
            project_root=str(DEMO_ROOT),
            failing_command="python3 -m app.main ORDER-42",
            command_cwd=str(DEMO_ROOT),
            error_description=DEMO_ERROR,
            emit_progress=False,
        )

        data = report.to_dict()
        self.assertEqual(data["final_suspect"]["function"], "apply_discount")
        self.assertEqual(failing_llm.calls, 1)
        self.assertIn("LLM fallback after error", data["decision_log"][0]["reason"])
        self.assertEqual(data["decision_log"][0]["llm_raw_response"], "LLM_ERROR: simulated llm timeout")


if __name__ == "__main__":
    unittest.main()
