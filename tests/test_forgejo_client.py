"""Unit tests for tools/lib/forgejo_client.py extraction and forgejo_sync re-exports."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
LIB_DIR = TOOLS_DIR / "lib"
for _p in (str(TOOLS_DIR), str(LIB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import forgejo_client  # noqa: E402
import forgejo_sync  # noqa: E402


class TestForgejoClientModule(unittest.TestCase):
    def test_reexports_from_forgejo_sync(self) -> None:
        self.assertIs(forgejo_sync.LABEL_COLORS, forgejo_client.LABEL_COLORS)
        self.assertIs(forgejo_sync.ForgejoError, forgejo_client.ForgejoError)
        self.assertIs(forgejo_sync.ForgejoClient, forgejo_client.ForgejoClient)
        self.assertIs(forgejo_sync.load_dotenv, forgejo_client.load_dotenv)
        self.assertTrue(issubclass(forgejo_client.ForgejoError, RuntimeError))

    def test_load_dotenv_parses_and_handles_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does-not-exist.env"
            self.assertEqual(forgejo_client.load_dotenv(missing), {})

            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "# comment\n"
                "\n"
                "NO_EQUALS_LINE\n"
                "GIT_TOKEN = secret-123\n"
                "GIT_ORG=custom_org\n"
                "EXTRA=a=b=c\n",
                encoding="utf-8",
            )
            self.assertEqual(
                forgejo_client.load_dotenv(env_file),
                {"GIT_TOKEN": "secret-123", "GIT_ORG": "custom_org", "EXTRA": "a=b=c"},
            )

    def test_resolve_config_success_and_invalid_token(self) -> None:
        args = argparse.Namespace(token="", url="")
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(
                forgejo_client,
                "load_dotenv",
                return_value={"GIT_TOKEN": "tok-1", "FORGEJO_HTTP_PORT": "4040"},
            ),
        ):
            url, token = forgejo_client.resolve_config(args)
        self.assertEqual(url, "http://127.0.0.1:4040")
        self.assertEqual(token, "tok-1")

        # Invalid placeholder token raises SystemExit
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(
                forgejo_client,
                "load_dotenv",
                return_value={"GIT_TOKEN": "replace-with-forgejo-token"},
            ),
        ):
            with self.assertRaises(SystemExit):
                forgejo_client.resolve_config(args)

        # Missing token raises SystemExit
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(forgejo_client, "load_dotenv", return_value={}),
        ):
            with self.assertRaises(SystemExit):
                forgejo_client.resolve_config(args)

    def test_resolve_org_precedence(self) -> None:
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(
                forgejo_client, "load_dotenv", return_value={"GIT_ORG": "env_org"}
            ),
        ):
            self.assertEqual(
                forgejo_client.resolve_org(argparse.Namespace(org="cli_org")),
                "cli_org",
            )
            self.assertEqual(
                forgejo_client.resolve_org(argparse.Namespace(org="")),
                "env_org",
            )

        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(forgejo_client, "load_dotenv", return_value={}),
        ):
            self.assertEqual(
                forgejo_client.resolve_org(argparse.Namespace(org="")),
                "llm_org",
            )

    def test_patch_forgejo_sync_load_dotenv_compatibility(self) -> None:
        args_cfg = argparse.Namespace(token="", url="")
        args_org = argparse.Namespace(org="")
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(
                forgejo_sync,
                "load_dotenv",
                return_value={
                    "GIT_TOKEN": "patched-tok",
                    "FORGEJO_HTTP_PORT": "5050",
                    "GIT_ORG": "patched_org",
                },
            ),
        ):
            url, token = forgejo_sync.resolve_config(args_cfg)
            org = forgejo_sync.resolve_org(args_org)
        self.assertEqual(url, "http://127.0.0.1:5050")
        self.assertEqual(token, "patched-tok")
        self.assertEqual(org, "patched_org")

    def test_client_clamps_retry_params(self) -> None:
        client = forgejo_client.ForgejoClient(
            "http://127.0.0.1:3030", "tok", retries=0, retry_delay=-1.0
        )
        self.assertEqual(client.api, "http://127.0.0.1:3030/api/v1")
        self.assertEqual(client.retries, 1)
        self.assertEqual(client.retry_delay, 0.0)


if __name__ == "__main__":
    unittest.main()
