import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "tools" / "repo_score.py"


def load_module():
    spec = importlib.util.spec_from_file_location("repo_score", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["repo_score"] = module
    spec.loader.exec_module(module)
    return module


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def init_temp_repo(base_dir: Path, files: dict[str, str]) -> Path:
    repo = base_dir / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test User")
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "initial commit")
    return repo


class PureScoringMathTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_module()

    def test_clean_repo_scores_100_grade_a(self):
        categories = {
            "file_size": self.mod.CategoryResult("pass", ()),
            "complexity": self.mod.CategoryResult("pass", ()),
            "duplication": self.mod.CategoryResult("pass", ()),
            "lint": self.mod.CategoryResult("pass", ()),
            "tests": self.mod.CategoryResult("pass", ()),
        }
        score, grade, breakdown = self.mod.compute_score(categories)
        self.assertEqual(score, 100)
        self.assertEqual(grade, "A")
        for cat in categories:
            self.assertEqual(breakdown[cat]["deduction"], 0)
            self.assertEqual(breakdown[cat]["status"], "pass")

    def test_deterministic_deductions_per_gate(self):
        categories = {
            "file_size": self.mod.CategoryResult("fail", ("a.py has 600 lines",)),
            "complexity": self.mod.CategoryResult(
                "fail", ("a.py:10: warning: foo has 20 CCN",)
            ),
            "duplication": self.mod.CategoryResult(
                "fail", ("jscpd duplication exceeded 5%",)
            ),
            "lint": self.mod.CategoryResult("fail", ("a.py:1:1: F401 unused",)),
            "tests": self.mod.CategoryResult("pass", ()),
        }
        score1, grade1, breakdown1 = self.mod.compute_score(categories)
        score2, grade2, breakdown2 = self.mod.compute_score(categories)
        self.assertEqual(score1, score2)
        self.assertEqual(grade1, grade2)
        self.assertEqual(breakdown1, breakdown2)
        self.assertLess(score1, 100)
        self.assertGreater(breakdown1["file_size"]["deduction"], 0)
        self.assertGreater(breakdown1["complexity"]["deduction"], 0)
        self.assertGreater(breakdown1["duplication"]["deduction"], 0)
        self.assertGreater(breakdown1["lint"]["deduction"], 0)
        self.assertEqual(breakdown1["tests"]["deduction"], 0)

    def test_score_clamped_between_0_and_100(self):
        many_offenders = tuple(f"file{i}.py: issue" for i in range(50))
        all_failing = {
            "file_size": self.mod.CategoryResult("fail", many_offenders),
            "complexity": self.mod.CategoryResult("fail", many_offenders),
            "duplication": self.mod.CategoryResult("fail", many_offenders),
            "lint": self.mod.CategoryResult("fail", many_offenders),
            "tests": self.mod.CategoryResult("fail", many_offenders),
        }
        score, grade, _ = self.mod.compute_score(all_failing)
        self.assertGreaterEqual(score, 0)
        self.assertLessEqual(score, 100)
        self.assertEqual(score, 0)
        self.assertEqual(grade, "F")

    def test_grade_boundaries(self):
        self.assertEqual(self.mod.grade_for_score(100), "A")
        self.assertEqual(self.mod.grade_for_score(90), "A")
        self.assertEqual(self.mod.grade_for_score(89), "B")
        self.assertEqual(self.mod.grade_for_score(80), "B")
        self.assertEqual(self.mod.grade_for_score(79), "C")
        self.assertEqual(self.mod.grade_for_score(70), "C")
        self.assertEqual(self.mod.grade_for_score(69), "D")
        self.assertEqual(self.mod.grade_for_score(60), "D")
        self.assertEqual(self.mod.grade_for_score(59), "F")
        self.assertEqual(self.mod.grade_for_score(0), "F")

    def test_slug_validation_and_store_path(self):
        p = self.mod.store_path_for("alice/my-repo", "/tmp/scores")
        self.assertEqual(p, Path("/tmp/scores/alice__my-repo.json"))
        for bad in ("noslash", "/leading", "trailing/", "a/b/c", "../etc/passwd", ""):
            with self.assertRaises(ValueError):
                self.mod.store_path_for(bad, "/tmp/scores")


class RepoScoreCliRoundTripTest(unittest.TestCase):
    def run_cli(self, *args: str, env_extra: dict[str, str] | None = None):
        env = {**os.environ, **(env_extra or {})}
        return subprocess.run(
            [sys.executable, str(SCRIPT_PATH), *args],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )

    def test_run_and_show_clean_repo_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store_dir = tmp_path / "scores"
            repo = init_temp_repo(
                tmp_path,
                {
                    "app.py": "def add(a: int, b: int) -> int:\n    return a + b\n",
                    "tests/test_app.py": (
                        "import unittest\n"
                        "from app import add\n\n"
                        "class AddTest(unittest.TestCase):\n"
                        "    def test_add(self):\n"
                        "        self.assertEqual(add(1, 2), 3)\n"
                    ),
                },
            )
            r_run = self.run_cli(
                "run",
                "acme/clean-app",
                "--repo-dir",
                str(repo),
                "--store-dir",
                str(store_dir),
            )
            self.assertEqual(r_run.returncode, 0, r_run.stdout + r_run.stderr)

            saved_file = store_dir / "acme__clean-app.json"
            self.assertTrue(saved_file.is_file())
            data = json.loads(saved_file.read_text(encoding="utf-8"))
            self.assertEqual(data["repo"], "acme/clean-app")
            self.assertEqual(data["score"], 100)
            self.assertEqual(data["grade"], "A")
            self.assertTrue(data["commit_sha"])
            self.assertTrue(data["timestamp"])
            self.assertIn("categories", data)
            self.assertEqual(data["categories"]["tests"]["status"], "pass")

            r_show = self.run_cli(
                "show", "acme/clean-app", "--store-dir", str(store_dir)
            )
            self.assertEqual(r_show.returncode, 0, r_show.stdout + r_show.stderr)
            self.assertIn("acme/clean-app", r_show.stdout)
            self.assertIn("100", r_show.stdout)
            self.assertIn("A", r_show.stdout)
            self.assertIn(data["commit_sha"][:7], r_show.stdout)

            r_json = self.run_cli(
                "show", "acme/clean-app", "--store-dir", str(store_dir), "--json"
            )
            self.assertEqual(r_json.returncode, 0, r_json.stdout + r_json.stderr)
            parsed = json.loads(r_json.stdout)
            self.assertEqual(parsed["score"], 100)
            self.assertEqual(parsed["grade"], "A")

    def test_run_dirty_repo_records_deductions_and_offenders(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store_dir = tmp_path / "scores"
            big_file = "".join(f"# line {i}\n" for i in range(520))
            repo = init_temp_repo(
                tmp_path,
                {
                    "huge.txt": big_file,
                    "tests/test_fail.py": (
                        "import unittest\n\n"
                        "class FailTest(unittest.TestCase):\n"
                        "    def test_boom(self):\n"
                        "        self.assertEqual(1, 2)\n"
                    ),
                },
            )
            r_run = self.run_cli(
                "run",
                "acme/dirty-app",
                "--repo-dir",
                str(repo),
                "--store-dir",
                str(store_dir),
            )
            self.assertEqual(r_run.returncode, 0, r_run.stdout + r_run.stderr)
            data = json.loads(
                (store_dir / "acme__dirty-app.json").read_text(encoding="utf-8")
            )
            self.assertLess(data["score"], 100)
            self.assertEqual(data["categories"]["file_size"]["status"], "fail")
            self.assertEqual(data["categories"]["tests"]["status"], "fail")
            self.assertTrue(data["top_offenders"])

    def test_show_missing_score_exits_nonzero_with_guidance(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self.run_cli("show", "acme/nope", "--store-dir", tmp)
            self.assertNotEqual(r.returncode, 0)
            combined = r.stdout + r.stderr
            self.assertIn("/run-score acme/nope", combined)

    def test_invalid_slug_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self.run_cli("show", "invalid-slug", "--store-dir", tmp)
            self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
