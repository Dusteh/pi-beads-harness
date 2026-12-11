"""Tests for remote vLLM environment wiring in docker-compose.yml and docker/entrypoint.sh."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = REPO_ROOT / "docker" / "entrypoint.sh"
BASE_MODELS = REPO_ROOT / "config" / "models.container.json"
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"


class EntrypointVllmTest(unittest.TestCase):
    def run_entrypoint(self, extra_env: dict[str, str] | None = None) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            home_dir = tmp_path / "home"
            agent_dir = home_dir / ".pi" / "agent"
            work_dir = tmp_path / "work"
            agent_dir.mkdir(parents=True)
            work_dir.mkdir(parents=True)
            shutil.copy2(BASE_MODELS, agent_dir / "models.base.json")

            env = {
                "PATH": os.environ["PATH"],
                "HOME": str(home_dir),
                "PI_CODING_AGENT_DIR": str(agent_dir),
            }
            if extra_env:
                env.update(extra_env)

            proc = subprocess.run(
                ["bash", str(ENTRYPOINT), "true"],
                cwd=work_dir,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            models_path = agent_dir / "models.json"
            self.assertTrue(models_path.is_file(), "entrypoint.sh should materialize models.json")
            return json.loads(models_path.read_text(encoding="utf-8"))

    def test_without_vllm_env_preserves_base_models(self) -> None:
        models = self.run_entrypoint()
        self.assertIn("docker-model-runner", models["providers"])
        self.assertNotIn("vllm-remote", models["providers"])

    def test_with_vllm_base_url_adds_provider(self) -> None:
        models = self.run_entrypoint(
            {
                "VLLM_BASE_URL": "http://192.168.183.50:8090/v1",
                "VLLM_API_KEY": "secret-token",
                "VLLM_MODEL": "google/gemma-4-31B-it",
                "VLLM_MODEL_NAME": "Gemma 4 31B",
                "VLLM_CONTEXT_WINDOW": "65536",
                "VLLM_MAX_TOKENS": "16384",
            }
        )
        self.assertIn("docker-model-runner", models["providers"])
        provider = models["providers"]["vllm-remote"]
        self.assertEqual(provider["baseUrl"], "http://192.168.183.50:8090/v1")
        self.assertEqual(provider["api"], "openai-completions")
        self.assertEqual(provider["apiKey"], "secret-token")
        self.assertEqual(len(provider["models"]), 1)
        model = provider["models"][0]
        self.assertEqual(model["id"], "google/gemma-4-31B-it")
        self.assertEqual(model["name"], "Gemma 4 31B")
        self.assertEqual(model["contextWindow"], 65536)
        self.assertEqual(model["maxTokens"], 16384)

    def test_compose_exposes_vllm_env_vars_and_base_mount(self) -> None:
        text = COMPOSE_FILE.read_text(encoding="utf-8")
        for var in (
            "VLLM_BASE_URL",
            "VLLM_API_KEY",
            "VLLM_MODEL",
            "VLLM_MODEL_NAME",
            "VLLM_CONTEXT_WINDOW",
            "VLLM_MAX_TOKENS",
        ):
            self.assertIn(f"- {var}=${{{var}:-}}", text)
        self.assertIn("./config/models.container.json:/home/agent/.pi/agent/models.base.json:ro", text)


if __name__ == "__main__":
    unittest.main()
