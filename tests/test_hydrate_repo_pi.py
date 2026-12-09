"""Unit tests for tools/lib/hydrate_repo_pi.py."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "lib"))

import hydrate_repo_pi as hrp  # noqa: E402


class HydrateRepoPiTest(unittest.TestCase):
    def test_links_repo_skills_from_pi_and_agents_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "demo_repo"
            work = base / "work"
            work.mkdir()
            (repo / ".pi" / "skills" / "alpha").mkdir(parents=True)
            (repo / ".pi" / "skills" / "alpha" / "SKILL.md").write_text("---\nname: alpha\n---\n", encoding="utf-8")
            (repo / ".agents" / "skills" / "beta").mkdir(parents=True)
            (repo / ".agents" / "skills" / "beta" / "SKILL.md").write_text("---\nname: beta\n---\n", encoding="utf-8")

            linked = hrp.link_repo_skills(repo, work)
            self.assertEqual(sorted(linked), ["alpha", "beta"])
            self.assertTrue((work / ".pi" / "skills" / "alpha" / "SKILL.md").is_file())
            self.assertTrue((work / ".pi" / "skills" / "beta" / "SKILL.md").is_file())

    def test_merges_packages_expands_placeholders_and_preserves_base(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "demo_repo"
            (repo / ".pi").mkdir(parents=True)
            (base / "shared_pack").mkdir()

            settings_path = base / "settings.json"
            settings_path.write_text(
                json.dumps({"packages": ["npm:@mjakl/pi-subagent"], "theme": "system/system"}),
                encoding="utf-8",
            )
            (repo / ".pi" / "settings.json").write_text(
                json.dumps({
                    "packages": [
                        {
                            "source": "${GIT_REMOTE_BASE}/${GIT_ORG}/pz_modtools.git",
                            "skills": ["skills/pz-blender"],
                        },
                        "../../shared_pack",
                        "npm:@mjakl/pi-subagent",
                    ],
                    "skills": ["../extra_skills"],
                }),
                encoding="utf-8",
            )

            env = {"GIT_REMOTE_BASE": "http://forgejo:3000", "GIT_ORG": "llm_org"}
            pkgs_added, skills_added = hrp.merge_repo_settings(repo, settings_path, env)
            self.assertEqual(pkgs_added, 2)
            self.assertEqual(skills_added, 1)

            merged = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertEqual(merged["theme"], "system/system")
            self.assertEqual(len(merged["packages"]), 3)
            self.assertEqual(merged["packages"][0], "npm:@mjakl/pi-subagent")
            self.assertEqual(
                merged["packages"][1],
                {"source": "http://forgejo:3000/llm_org/pz_modtools.git", "skills": ["skills/pz-blender"]},
            )
            self.assertEqual(merged["packages"][2], str((base / "shared_pack").resolve()))
            self.assertEqual(merged["skills"], [str((repo / "extra_skills").resolve())])

            # Re-running is idempotent
            pkgs2, skills2 = hrp.merge_repo_settings(repo, settings_path, env)
            self.assertEqual((pkgs2, skills2), (0, 0))


if __name__ == "__main__":
    unittest.main()
