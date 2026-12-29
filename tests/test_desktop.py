import json
import os
import subprocess as sp
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts import package_desktop as package


class Desktop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        package.bundle(self.root)
        self.repo = self.root / "selected repository"
        self.repo.mkdir()
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            "HOME": tmp.name,
            "USERPROFILE": tmp.name,
            "XDG_CONFIG_HOME": tmp.name,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "VERIFY_REVIEW_ROOT": str(self.repo),
            "VERIFY_REVIEW_SHARE": "false",
        }
        self.git("init", "-q")
        (self.repo / "example.txt").write_text("one\n")
        self.git("add", "example.txt")
        self.git("commit", "-qm", "Initial")
        (self.repo / "example.txt").write_text("staged fixture\n")
        self.git("add", "example.txt")
        (self.repo / "example.txt").write_text("unstaged fixture\n")
        self.step = {"author": "user", "goal": "Change the example"}
        with zipfile.ZipFile(self.root / "verify-review.mcpb") as z:
            self.assertEqual(
                set(z.namelist()),
                {"scripts/server.py", "manifest.json", *package.SHARED},
            )
            z.extractall(self.root / "extension")

    def git(self, *args):
        return sp.check_output(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=test@example.com",
                *args,
            ],
            cwd=self.repo,
            env=self.env,
        )

    def test_artifacts(self):
        with zipfile.ZipFile(self.root / "verify-review-desktop.zip") as z:
            self.assertTrue(
                all(
                    Path(n).name not in ("config.toml", "review-core")
                    for n in z.namelist()
                )
            )
            for manifest in (
                ".claude-plugin/marketplace.json",
                ".agents/plugins/marketplace.json",
            ):
                data = json.loads(z.read(manifest))
                self.assertEqual(data["plugins"][0]["name"], package.NAME)
            self.assertIn(
                "plugins/verify-review/skills/desktop-review/scripts/verify.py",
                z.namelist(),
            )
        helper = (
            self.root
            / "desktop/plugins/verify-review/skills/desktop-review/scripts/verify.py"
        )
        run = sp.run(
            [
                sys.executable,
                "-I",
                helper,
                "--author",
                "codex",
                "--reviewer",
                "native",
                "--goal",
                "Review fixture",
                "--plan",
            ],
            cwd=self.repo,
            env=self.env,
            capture_output=True,
            check=True,
        )
        self.assertIn(b"example.txt", run.stdout)
        self.assertNotIn(b"staged fixture", run.stdout)

    def mcp(self, method, **params):
        reqs = [
            {
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        ]
        result = sp.check_output(
            [sys.executable, "-I", "-B", self.root / "extension/scripts/server.py"],
            input="".join(json.dumps(msg) + "\n" for msg in reqs),
            text=True,
            cwd=self.root,
            env=self.env,
            timeout=10,
        )
        init, response = map(json.loads, result.splitlines())
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        return response["result"]

    def test_staged_only_and_digest(self):
        self.assertEqual(len(self.mcp("tools/list")["tools"]), 1)
        plan = self.mcp("tools/call", name="verify_review_plan", arguments=self.step)
        self.assertNotIn("staged fixture", str(plan))
        data = json.loads(plan["content"][0]["text"])
        self.assertEqual(data["files"], ["example.txt"])
        args = dict(self.step, sha256=data["sha256"], part=1)

        def packet(**values):
            return self.mcp(
                "tools/call", name="verify_review_packet", arguments={**args, **values}
            )

        self.assertTrue(packet()["isError"])
        self.env["VERIFY_REVIEW_SHARE"] = "true"
        self.assertTrue(packet(sha256="0" * 64)["isError"])
        self.assertTrue(packet(part=2)["isError"])
        self.assertTrue(packet(directory="/")["isError"])
        response = packet()
        self.assertIn("staged fixture", str(response))
        self.assertNotIn("unstaged fixture", str(response))
        self.git("add", "example.txt")
        self.assertTrue(packet()["isError"])
