import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import verify as v

ROOT = Path(__file__).resolve().parents[1]

DOCS_CHECK = """
[snapshot]
enabled=true
[checks.docs]
marker = "docs/ENTRY.md"
command = ["docs-tool", "check", "."]
receipt = "docs/state.json"
"""

PASS = {
    "verdict": "pass",
    "summary": "Checked",
    "findings": [],
    "reasoning": "By inspection",
}


class Review(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        env = patch.dict(
            os.environ,
            {"HOME": tmp.name, "PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1"},
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        config = patch.object(v, "CONFIG_PATH", Path(tmp.name) / "skill/config.toml")
        config.start()
        self.addCleanup(config.stop)
        v.CONFIG_PATH.parent.mkdir()
        self.reviewer = v.load_config("codex")
        v.git("init", "-q")
        v.git("config", "user.name", "Fixture")
        v.git("config", "user.email", "fixture@example.com")
        self.file = Path("check.py")
        self.file.write_text("def allowed(x):\n    return True\n")
        v.git("add", "check.py")
        v.git("commit", "-qm", "Initial")
        v.git("branch", "target")
        self.file.write_text("def allowed(x):\n    return x > 0\n")
        v.git("add", "check.py")
        self.file.write_text("unstaged\n")

    def test_initial_staged_review(self):
        v.git("symbolic-ref", "HEAD", "refs/heads/initial")
        reviewer = v.load_config("codex", "native")
        packet = v.snapshot("first commit", None, reviewer)
        self.assertNotIn(b"unstaged", packet)
        self.assertEqual(
            json.loads(packet)["snapshot"]["tree"], v.git("write-tree").decode().strip()
        )
        with patch.object(v, "CORE", Path("missing-core")):
            self.assertEqual(packet, v.snapshot("first commit", None, reviewer))
        with self.assertRaises(subprocess.CalledProcessError):
            v.candidate_input("target", False)

    def test_cli_failure_is_incomplete(self):
        for error in (RecursionError(), RuntimeError()):
            with (
                patch.object(v, "main", side_effect=error),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(v.cli(), 2)

    def test_root_required_even_without_snapshot(self):
        Path("nested").mkdir()
        os.chdir("nested")
        with self.assertRaisesRegex(ValueError, "root"):
            v.candidate_input(None, False)

    @unittest.skipIf(os.name == "nt", "symlink privileges")
    def test_type_change_is_one_file(self):
        self.file.unlink()
        self.file.symlink_to("target.txt")
        Path("target.txt").write_text("data\n" * 28000)
        Path("second.txt").write_text("more\n" * 28000)
        v.git("add", self.file, "target.txt", "second.txt")
        reviewer = v.load_config("codex", "native")
        payload = v.snapshot("goal", None, reviewer, split=True)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(v.show_plan(payload, reviewer), 0)
        patches = [part["patch"] for part in v.packets(payload)]
        self.assertIn(
            2, [patch.count("diff --git a/check.py b/check.py") for patch in patches]
        )
        self.assertEqual("".join(patches), v.candidate_input(None, False)[2])

    def test_context_counts_git_lines(self):
        self.file.write_bytes(b"a\n\x0cb\nc\n")
        v.git("add", self.file)
        payload = v.snapshot("goal", None, self.reviewer, context=["check.py:3-3"])
        self.assertEqual(json.loads(payload)["snapshot"]["context"][0]["text"], "c\n")
        with self.assertRaisesRegex(ValueError, "Invalid context range"):
            v.snapshot("goal", None, self.reviewer, context=["check.py:4-4"])

    def test_isolation(self):
        staged = v.snapshot("goal", None, self.reviewer)
        self.assertNotIn(b"unstaged", staged)
        self.assertIn(b"unstaged", v.snapshot("goal", None, self.reviewer, True))
        v.git("commit", "-qm", "Candidate")
        self.assertEqual(
            json.loads(staged)["patch"],
            json.loads(v.snapshot("goal", "target", self.reviewer))["patch"],
        )
        with self.assertRaises(ValueError):
            v.snapshot("goal", None, self.reviewer)

    def test_route(self):
        with patch.dict(os.environ, CODEX_THREAD_ID="1"):
            self.assertEqual(v.load_config(v.author(None)).model, "claude-opus-5-6")
            with patch.dict(os.environ, CLAUDECODE="1"), self.assertRaises(ValueError):
                v.author(None)
        with patch.dict(os.environ, CLAUDECODE="1"):
            self.assertEqual(v.load_config(v.author(None)).model, "gpt-6.3-astra")

    def test_reviewer_is_independent_of_author(self):
        for agent in ("codex", "claude", "another-agent"):
            for name in ("codex", "claude"):
                reviewer = v.load_config(agent, name)
                packet = json.loads(v.snapshot("goal", None, reviewer))
                self.assertEqual((packet["author"], packet["provider"]), (agent, name))
        for agent, name in (("other", None), ("codex", "typo"), ("claude", "../cli")):
            with self.assertRaisesRegex(ValueError, "Available reviewers"):
                v.load_config(agent, name)

    def test_route_change_requires_new_preview(self):
        args = ["verify", "--author", "codex", "--goal", "goal", "--reviewer", "codex"]
        with patch("sys.argv", args), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(v.main(), 2)
        digest = out.getvalue().split()[-1]
        with patch.object(v, "ask", return_value=PASS) as ask:
            with (
                patch("sys.argv", args + ["--send", digest]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(v.main(), 0)
                self.assertEqual(ask.call_args.args[1].provider, "codex")
            ask.reset_mock()
            for change in (["--author", "other"], ["--reviewer", "claude"]):
                with (
                    patch("sys.argv", args + change + ["--send", digest]),
                    self.assertRaisesRegex(ValueError, "Preview mismatch"),
                ):
                    v.main()
            ask.assert_not_called()

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_custom_reviewer(self):
        config = 'reviewer="local"\n[reviewers.local]\ncommand=["/trusted/review", "--json"]\nmodel="model-x"'
        v.CONFIG_PATH.write_text(config)
        self.assertEqual(v.load_config("cursor", "codex").provider, "codex")
        self.assertEqual(v.load_config("codex", "auto").provider, "claude")
        reviewer = v.load_config("cursor")
        packet = v.snapshot("goal", None, reviewer)
        self.assertNotIn(b"/trusted/review", packet)
        self.assertEqual(reviewer.backend, "adapter")
        with (
            patch("sys.argv", ["verify", "--list-reviewers"]),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(v.main(), 0)
            self.assertIn("local (configured launcher)", out.getvalue())
            self.assertNotIn("/trusted", out.getvalue())
        with patch.object(v.sp, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = json.dumps(PASS).encode()
            self.assertEqual(v.ask(packet, reviewer), PASS)
            args, kwargs = run.call_args
            self.assertEqual(args[0], ("/trusted/review", "--json"))
            self.assertEqual(
                json.loads(kwargs["input"]),
                {"instructions": reviewer.prompt, "candidate": json.loads(packet)},
            )
            self.assertNotIn("CODEX_THREAD_ID", kwargs["env"])
            self.assertFalse(Path(kwargs["cwd"]).exists())
            run.return_value.stdout = b'{"verdict":"pass"}'
            with self.assertRaises(ValueError):
                v.ask(packet, reviewer)
            run.return_value.returncode = 1
            with self.assertRaisesRegex(ValueError, "failed"):
                v.ask(packet, reviewer)
        v.CONFIG_PATH.write_text(config.replace("/trusted/review", "/other/launcher"))
        self.assertNotEqual(v.snapshot("goal", None, v.load_config("cursor")), packet)

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_adapter_validation(self):
        for config in (
            '[reviewers.codex]\ncommand=["/trusted"]',
            '[reviewers.x]\ncommand=["relative"]',
            "[reviewers.x]\ncommand=[]",
            '[reviewers.x]\ncommand="shell --text"',
            '[reviewers.x]\ncommand=["/tool"]\ntypo=1',
        ):
            v.CONFIG_PATH.write_text(config)
            with self.assertRaisesRegex(ValueError, "Invalid reviewer adapter"):
                v.load_config("codex")

    def test_stale(self):
        def mutate(*args):
            v.git("add", "check.py")
            return PASS

        digest = hashlib.sha256(v.snapshot("goal", None, self.reviewer)).hexdigest()
        with (
            patch(
                "sys.argv",
                ["verify", "--author", "codex", "--goal", "goal", "--send", digest],
            ),
            patch.object(v, "ask", mutate),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            v.main()

    def test_invalid(self):
        for raw in ["pass", "{}", json.dumps(dict(PASS, findings=["bug"]))]:
            with self.assertRaises(ValueError):
                v.parse(raw)
        with self.assertRaises(ValueError):
            v.events(b'{"type":"item.started","item":{"type":"command_execution"}}')
        with self.assertRaises(ValueError):
            v.validate(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "stop_reason": "end_turn",
                    "modelUsage": {"other": {}},
                    "result": json.dumps(PASS),
                },
                self.reviewer.model,
            )

    def test_gate(self):
        for agent in v.REVIEWERS:
            reviewer = v.load_config(agent)
            digest = hashlib.sha256(v.snapshot("goal", None, reviewer)).hexdigest()
            with (
                patch(
                    "sys.argv",
                    ["verify", "--author", agent, "--goal", "goal", "--send", digest],
                ),
                patch.object(v, "ask", return_value=PASS) as ask,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(v.main(), 0)
                self.assertEqual(ask.call_args.args[1], reviewer)

    def test_ignore(self):
        Path(".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
        self.assertEqual(
            v.git("check-ignore", "config.toml", "config.example.toml"),
            b"config.toml\n",
        )

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_template_and_location(self):
        Path("config.toml").write_text("invalid project config")
        self.assertEqual(v.load_config("codex"), self.reviewer)
        for author in v.REVIEWERS:
            defaults = v.load_config(author)
            with patch.object(v, "CONFIG_PATH", ROOT / "config.example.toml"):
                self.assertEqual(v.load_config(author), defaults)
            self.assertIn("within 90 seconds", defaults.prompt)
            self.assertEqual(defaults.timeout_seconds, 1800)
            self.assertFalse(defaults.checks)

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_preferences(self):
        v.CONFIG_PATH.write_text(
            'backend="bubblewrap"\n'
            "[review]\ntarget_seconds=15\ntimeout_seconds=120\n"
            '[claude]\nmodel="custom-a"\neffort="high"\n'
            '[codex]\nmodel="custom-b"\neffort="medium"\n'
            '[tools]\nbubblewrap="~/bin/local-bwrap"\n'
        )
        for agent, model, effort in [
            ("codex", "custom-a", "high"),
            ("claude", "custom-b", "medium"),
        ]:
            reviewer = v.load_config(agent)
            payload = v.snapshot("goal", None, reviewer)
            self.assertNotIn(b"local-bwrap", payload)
            self.assertEqual(json.loads(payload)["reviewer"], model)
            self.assertEqual(json.loads(payload)["effort"], effort)
            self.assertEqual(
                reviewer.tools["bubblewrap"], str(Path.home() / "bin/local-bwrap")
            )
            login = {
                "auth_mode": "chatgpt",
                "tokens": {},
                "claudeAiOauth": {"expiresAt": 10**14, "accessToken": "fixture"},
            }
            with (
                patch.object(
                    Path, "read_bytes", return_value=json.dumps(login).encode()
                ),
                patch.object(v, "runtime", return_value=([], "cli")),
                patch.object(v.sp, "run") as run,
                self.assertRaisesRegex(ValueError, "sandbox failed"),
            ):
                run.return_value.returncode = 1
                v.ask(payload, reviewer)
            args = run.call_args.args[0]
            self.assertEqual(args[args.index("--model") + 1], model)
            self.assertEqual(args[args.index("--effort") + 1], effort)
            self.assertIn("within 15 seconds", " ".join(args))
            self.assertEqual(run.call_args.kwargs["timeout"], 120)

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_invalid_config(self):
        for config in [
            "bad toml",
            "[review]\ntarget_seconds=true",
            "[review]\ntimeout_seconds=2",
            '[claude]\nmodel="--flag"',
            '[codex]\nefort="low"',
            '[tools]\nbubblewrap="./tool"',
            '[checks]\n"../file"=["cmd"]',
            '[checks]\nfile="command"',
        ]:
            with self.subTest(config=config), self.assertRaises(ValueError):
                v.CONFIG_PATH.write_text(config)
                v.load_config("codex")

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_local_checks(self):
        v.CONFIG_PATH.write_text(
            '[checks]\n"docs/ENTRY.md"=["docs","check","."]\n'
            '".lint-config"=["lint-tool","fast"]\n'
        )
        Path(".lint-config").touch()
        argv = ["verify", "--author", "codex", "--goal", "goal"]
        output = io.StringIO()
        with (
            patch("sys.argv", argv),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(io.StringIO()),
            patch.object(v, "ask", return_value=PASS) as ask,
            patch.object(v.sp, "check_call") as run,
        ):
            self.assertEqual(v.main(), 2)
            run.assert_not_called()
            self.assertNotIn("lint-tool", output.getvalue())
            argv.extend(["--send", output.getvalue().split()[-1]])
            run.side_effect = subprocess.CalledProcessError(1, ["lint-tool"])
            with self.assertRaises(subprocess.CalledProcessError):
                v.main()
            run.assert_called_once_with(
                ["lint-tool", "fast"], cwd=Path.cwd(), stdout=sys.stderr, timeout=90
            )
            ask.assert_not_called()
            run.side_effect = None
            self.assertEqual(v.main(), 0)
            ask.assert_called_once()
            ask.reset_mock()
            run.side_effect = lambda *a, **kw: v.git("add", "check.py")
            with self.assertRaisesRegex(ValueError, "changed during local checks"):
                v.main()
            ask.assert_not_called()

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_engine_is_not_confused_with_sangulum_build(self):
        v.CONFIG_PATH.write_text("[sangulum]\nenabled=true\n")
        installed = {"sangulum": "/bin/sangulum"}
        with (
            patch.object(v.shutil, "which", side_effect=lambda name, **_: installed.get(name)),
            patch.object(v, "bundled_tool", side_effect=lambda name: f"/tools/{name}"),
        ):
            self.assertEqual(
                v.load_config("codex").sangulum["binary"], "/tools/sangulum-engine"
            )
            installed["sangulum-engine"] = "/bin/sangulum-engine"
            self.assertEqual(v.load_config("codex").sangulum["binary"], "sangulum-engine")

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_merge_uses_confirmed_commit(self):
        marker = Path("docs/ENTRY.md")
        marker.parent.mkdir()
        marker.write_text("Guide")
        v.git("add", marker)
        v.git("commit", "-qm", "Candidate")
        marker.unlink()
        Path("docs/state.json").write_text("private receipt")
        v.CONFIG_PATH.write_text(DOCS_CHECK + "[sangulum]\nenabled=true\n")
        reviewer = v.load_config("codex")
        payload = v.snapshot("goal", "target", reviewer)
        head = json.loads(payload)["head"]
        digest = hashlib.sha256(payload).hexdigest()
        operations = []
        workspaces = []
        receipt = {
            "schema_version": 1,
            "ok": True,
            "backend": "directory",
            "revision": head,
            "state": "ready",
            "id": "prepared",
        }

        def execute(execution, name, cmd, root, idle, **kwargs):
            if name == "docs":
                operations.append(name)
                self.assertEqual(
                    (root / "docs/state.json").read_text(), "private receipt"
                )
                return None
            self.assertEqual(idle, 45)
            home = Path(kwargs["env"]["SANGULUM_HOME"])
            operations.append(cmd[1])
            if cmd[1] == "prepare":
                self.assertEqual(cmd[cmd.index("--rev") + 1], head)
                return json.dumps(dict(receipt, operation="prepare"))
            workspace = home / "fork"
            workspaces.append(workspace)
            (workspace / "docs").mkdir(parents=True)
            (workspace / marker).write_text("Guide")
            (workspace / "check.py").write_bytes(v.git("show", "HEAD:check.py"))
            return json.dumps(
                dict(
                    receipt,
                    operation="fork",
                    kind="branch",
                    parent_id="prepared",
                    workspace_path=str(workspace),
                )
            )

        with patch.object(v, "run_scoped", side_effect=execute):
            v.snapshot("goal", "target", reviewer, verify=digest)
            self.assertEqual(operations, ["prepare", "fork", "docs"])
            self.assertFalse(workspaces[0].exists())
            receipt["revision"] = "wrong"
            with self.assertRaisesRegex(ValueError, "Unconfirmed"):
                v.snapshot("goal", "target", reviewer, verify=digest)

    def test_workspace_rejects_absolute_links(self):
        workspace = Path("copy").resolve()
        workspace.mkdir()
        (workspace / "link").symlink_to(workspace)
        with self.assertRaisesRegex(ValueError, "Unsafe link"):
            v.verify_workspace(workspace, {"link": ("120000", "0" * 40)})

    def test_workspace_rejects_archive_drift(self):
        workspace = Path("copy")
        workspace.mkdir()
        entries = {
            "check.py": ("100644", v.git("rev-parse", "HEAD:check.py").decode().strip())
        }
        with self.assertRaisesRegex(ValueError, "missing"):
            v.verify_workspace(workspace, entries)
        (workspace / "check.py").write_text("different")
        with self.assertRaisesRegex(ValueError, "differs"):
            v.verify_workspace(workspace, entries)
        (workspace / "check.py").write_bytes(v.git("show", "HEAD:check.py"))
        v.verify_workspace(workspace, entries)
        (workspace / "extra").touch()
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            v.verify_workspace(workspace, entries)

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_invalid_execution_settings(self):
        for config in [
            "[execution]\ntimeout_seconds=0",
            "[sangulum]\nidle_seconds=true",
            '[checks.docs]\nunknown="--help"',
            "[sangulum]\nmerge_only=false",
            '[sangulum]\nbackend="unavailable"',
            '[checks]\n"docs/ENTRY.md"=["a"]\n[checks.docs]\nenabled=true',
        ]:
            with self.subTest(config=config), self.assertRaises(ValueError):
                v.CONFIG_PATH.write_text(config)
                v.load_config("codex")

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_snapshot_context_and_checks(self):
        v.CONFIG_PATH.write_text(DOCS_CHECK)
        marker = Path("docs/ENTRY.md")
        marker.parent.mkdir(parents=True)
        marker.write_text("{}")
        Path("docs/state.json").write_text("fixture")
        Path("package.lock").write_text("local values")
        v.git("add", marker, "package.lock")
        Path("local.secret").touch()
        reviewer = v.load_config("codex")
        original = Path(".git/index").read_bytes()
        args = {"criteria": ["reject negatives"], "context": ["check.py:2-2"]}
        payload = v.snapshot("limit", None, reviewer, **args)
        snap = json.loads(payload)["snapshot"]
        self.assertEqual(snap["context"][0]["text"].strip(), "return x > 0")
        self.assertIn("package.lock", snap["dependency_blobs"])
        self.assertNotIn("local values", json.dumps(snap))
        self.assertEqual(snap["required_checks"], ["docs"])

        def check(execution, name, command, root, idle):
            self.assertIn("x > 0", (root / "check.py").read_text())
            self.assertFalse((root / "local.secret").exists())
            self.assertTrue((root / marker).exists())
            self.assertNotEqual(root, Path.cwd())

        with (
            patch.object(v, "run_scoped", side_effect=check) as run,
        ):
            v.snapshot(
                "limit",
                None,
                reviewer,
                verify=hashlib.sha256(payload).hexdigest(),
                **args,
            )
            run.assert_called_once()
            self.assertFalse(run.call_args.args[3].exists())
        self.assertEqual(original, Path(".git/index").read_bytes())
        work = json.loads(
            v.snapshot("goal", None, reviewer, True, context=["check.py"])
        )
        self.assertEqual(work["snapshot"]["context"][0]["text"], "unstaged\n")
        with self.assertRaises(ValueError):
            v.snapshot("goal", None, reviewer, context=["local.secret"])
        v.git("commit", "-qm", "Candidate")
        merge = json.loads(v.snapshot("goal", "target", reviewer))
        self.assertEqual(merge["snapshot"]["tree"], snap["tree"])

    def test_idle_terminates_only_after_progress_stops(self):
        with (
            patch.object(v.sp, "Popen") as start,
            patch.object(
                v,
                "activity",
                side_effect=[(0, {}), (150000, {}), (150000, {}), (150000, {})],
            ),
            patch.object(v.time, "monotonic", side_effect=[0, 1, 2, 3, 4]),
            patch.object(v, "stop_scope") as stop,
        ):
            proc = start.return_value.__enter__.return_value
            proc.communicate.side_effect = subprocess.TimeoutExpired("test", 1)
            with self.assertRaisesRegex(ValueError, "idle"):
                v.run_scoped(
                    self.reviewer.execution, "sangulum", ["sangulum"], Path.cwd(), 2
                )
            stop.assert_called_once()
            self.assertEqual(proc.communicate.call_count, 4)

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_large_review_covers_all_files(self):
        v.CONFIG_PATH.write_text("[snapshot]\nenabled=true\n")
        reviewer = v.load_config("codex")
        for i in range(6):
            name = Path(f"test_{i}.py")
            name.write_text("# line of test data\n" * 5000)
            v.git("add", name)
        with self.assertRaisesRegex(ValueError, "exceeds"):
            v.snapshot("goal", None, reviewer)
        payload = v.snapshot("goal", None, reviewer, split=True)
        parts = json.loads(payload)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(json.dumps(p).encode()) <= 250000 for p in parts))
        self.assertEqual(
            "".join(p["patch"] for p in parts),
            v.git("diff", "--cached", "--full-index", "-U12", "HEAD", "--").decode(),
        )
        with patch.object(v, "ask", return_value=PASS) as ask:
            report = v.review_parts(payload, reviewer, lambda: payload)
            self.assertEqual(report["reviewed_parts"], len(parts))
            self.assertEqual(ask.call_count, len(parts))
            ask.return_value = dict(PASS, verdict="incomplete")
            report = v.review_parts(payload, reviewer, lambda: payload)
            self.assertEqual(report["reviewed_parts"], 1)
            self.assertEqual(report["verdict"], "incomplete")
            ask.return_value = PASS
            with self.assertRaisesRegex(ValueError, "changed between"):
                v.review_parts(payload, reviewer, lambda: b"changed")

    def test_partition_must_cover_all_files(self):
        packet = {
            "patch": "diff --git a/a b/a\n"
            + "x" * 140000
            + "\ndiff --git a/b b/b\n"
            + "y" * 140000,
            "snapshot": {"changed_files": ["a", "b"]},
        }
        for ends in [[1], [1, 1], [2], [3], [True, 2]]:
            with (
                patch.object(v, "blood_available", return_value=True),
                patch.object(v, "core", return_value=ends),
                self.assertRaises(ValueError),
            ):
                v.encode_packet(packet, split=True)

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_blood_snapshot_handles_unusual_paths(self):
        v.CONFIG_PATH.write_text("[snapshot]\nenabled=true\n")
        folder = Path("test module")
        folder.mkdir()
        (folder / "Cargo.toml").write_text("manifest")
        name = folder / "test\nfile.py"
        name.write_text("test data")
        v.git("add", folder)
        reviewer = v.load_config("claude")
        packet = json.loads(v.snapshot("goal", None, reviewer))
        self.assertIn(str(name), packet["snapshot"]["changed_files"])
        self.assertIn("test module/Cargo.toml", packet["snapshot"]["dependency_blobs"])
        with patch.object(v, "CORE", Path("missing-core")):
            self.assertEqual(json.loads(v.snapshot("goal", None, reviewer)), packet)

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_docs_receipt_is_local_and_temporary(self):
        v.CONFIG_PATH.write_text(DOCS_CHECK)
        marker = Path("docs/ENTRY.md")
        marker.parent.mkdir(parents=True)
        marker.write_text("fixture")
        v.git("add", marker)
        receipt = Path("docs/state.json")
        receipt.write_bytes(b"private local receipt")
        reviewer = v.load_config("claude")
        payload = v.snapshot("goal", None, reviewer)
        self.assertNotIn(receipt.read_bytes(), payload)
        calls = []

        def observe(_execution, name, _command, workspace, _idle):
            calls.append(name)
            if name == "docs":
                self.assertEqual(
                    (workspace / receipt).read_bytes(), receipt.read_bytes()
                )
                self.assertIn("x > 0", (workspace / "check.py").read_text())
            else:
                self.assertFalse((workspace / receipt).exists())

        with (
            patch.object(v, "run_scoped", side_effect=observe),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            v.snapshot(
                "goal", None, reviewer, verify=hashlib.sha256(payload).hexdigest()
            )
            self.assertEqual(calls, ["docs"])
            self.assertEqual(receipt.read_bytes(), b"private local receipt")
            receipt.unlink()
            with self.assertRaisesRegex(ValueError, "worktree receipt"):
                v.snapshot(
                    "goal", None, reviewer, verify=hashlib.sha256(payload).hexdigest()
                )

    def test_docs_receipt_cleanup_and_symlinks(self):
        source = Path("docs/state.json")
        source.parent.mkdir()
        source.write_text("stale")
        workspace = Path("snapshot")
        dest = workspace / source
        dest.parent.mkdir(parents=True)
        with (
            self.assertRaisesRegex(ValueError, "stale"),
            v.local_receipt(Path.cwd(), workspace, source),
        ):
            raise ValueError("stale")
        self.assertFalse(dest.exists())
        dest.symlink_to("another-file")
        with (
            self.assertRaisesRegex(ValueError, "Unsafe"),
            v.local_receipt(Path.cwd(), workspace, source),
        ):
            self.fail("Unexpected symlink access")
        dest.unlink()
        dest.write_text("tracked")
        with v.local_receipt(Path.cwd(), workspace, source):
            self.assertEqual(dest.read_text(), "tracked")
        self.assertEqual(dest.read_text(), "tracked")

    def test_doctor_is_local(self):
        with (
            patch("sys.argv", ["verify", "--doctor", "--author", "claude"]),
            patch.object(v, "ask") as ask,
            patch.object(v, "candidate_input") as capture,
            patch.object(v.shutil, "which", return_value=None),
            patch.object(v, "runtime", side_effect=ValueError("missing")),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(v.main(), 2)
            self.assertIn("[BLOCKED]", output.getvalue())
            ask.assert_not_called()
            capture.assert_not_called()

    def test_plan_and_readable_preview(self):
        args = ["verify", "--goal", "personal goal", "--author", "claude"]
        Path("local-only").touch()
        previews = []
        with patch.object(v, "ask") as ask, patch.object(v, "run_checks") as checks:
            for flags in (["--plan"], [], ["--readable"]):
                with (
                    patch("sys.argv", args + flags),
                    contextlib.redirect_stdout(io.StringIO()) as out,
                ):
                    code = v.main()
                    text = out.getvalue()
                    if flags == ["--plan"]:
                        self.assertEqual(code, 0)
                        self.assertIn("check.py", text)
                        self.assertIn("non-ignored): 1", text)
                        for private in [
                            "personal goal",
                            "return x",
                            "local-only",
                            "--send",
                        ]:
                            self.assertNotIn(private, text)
                    else:
                        self.assertEqual(code, 2)
                        self.assertIn("return x", text)
                        previews.append(text.split()[-1])
            self.assertEqual(previews[0], previews[1])
            ask.assert_not_called()
            checks.assert_not_called()

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_missing_receipt_in_plan(self):
        v.CONFIG_PATH.write_text(DOCS_CHECK)
        Path("docs").mkdir()
        Path("docs/ENTRY.md").write_text("private guide")
        v.git("add", "docs/ENTRY.md")
        reviewer = v.load_config("claude")
        packet = v.snapshot("goal", None, reviewer)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(v.show_plan(packet, reviewer), 2)
            self.assertIn("Missing docs/state.json", out.getvalue())
            self.assertNotIn("private guide", out.getvalue())

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_sbx_uses_only_stdin_and_cleans_up(self):
        v.CONFIG_PATH.write_text('backend="sbx"')
        for author in ("codex", "claude"):
            reviewer = v.load_config(author)
            calls = []

            def sandbox(cmd, calls=calls, **kwargs):
                calls.append(cmd)
                self.assertNotEqual(Path(kwargs["cwd"]), Path.cwd())
                self.assertNotIn("private data", str(cmd))
                if "exec" in cmd:
                    self.assertEqual(kwargs["input"], b"private data")
                    raise subprocess.TimeoutExpired(cmd, 2)
                self.assertNotIn("input", kwargs)
                return subprocess.CompletedProcess(cmd, 0)

            with (
                patch.object(v.shutil, "which", return_value="/opt/bin/sbx"),
                patch.object(v.sp, "run", side_effect=sandbox),
                patch.object(v, "runtime") as native,
                self.assertRaises(subprocess.TimeoutExpired),
            ):
                v.ask(b"private data", reviewer)
            native.assert_not_called()
            self.assertEqual([cmd[2] for cmd in calls], ["create", "exec", "rm"])
            self.assertEqual(calls[0][-1], reviewer.provider)
            self.assertEqual(calls[0][-2], calls[2][-1])
            self.assertNotIn(str(Path.cwd()), str(calls))

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_snapshot_built_once_for_multiple_parts(self):
        v.CONFIG_PATH.write_text(DOCS_CHECK)
        for i in range(3):
            path = Path(f"data-{i}")
            path.write_text("row of text\n" * 12000)
            v.git("add", path)
        reviewer = v.load_config("claude")
        packet = v.snapshot("goal", None, reviewer, split=True)
        args = [
            "verify",
            "--goal",
            "goal",
            "--author",
            "claude",
            "--split",
            "--send",
            hashlib.sha256(packet).hexdigest(),
        ]
        with (
            patch("sys.argv", args),
            patch.object(v, "core", wraps=v.core) as helper,
            patch.object(v, "ask", return_value=PASS) as ask,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(v.main(), 0)
            self.assertEqual(ask.call_count, 3)
            self.assertEqual(
                [c.args[0] for c in helper.call_args_list],
                ["snapshot", "partition"] if v.blood_available() else [],
            )

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_snapshot_check_is_opt_in(self):
        marker = Path("docs/ENTRY.md")
        marker.parent.mkdir()
        marker.write_text("fixture")
        v.git("add", marker)
        with patch.object(v, "run_scoped") as run:
            for config in (
                "[snapshot]\nenabled=true",
                DOCS_CHECK.split("receipt =")[0],
            ):
                v.CONFIG_PATH.write_text(config)
                reviewer = v.load_config("claude")
                packet = v.snapshot("goal", None, reviewer)
                self.assertNotIn(b"docs-tool", packet)
                v.snapshot(
                    "goal", None, reviewer, verify=hashlib.sha256(packet).hexdigest()
                )
                if "checks" not in config:
                    run.assert_not_called()
            run.assert_called_once()
            self.assertEqual(run.call_args.args[2], ["docs-tool", "check", "."])

    @unittest.skipUnless(sys.version_info >= (3, 11), "TOML support")
    def test_snapshot_check_rejects_bad_paths_and_commands(self):
        for config in (
            DOCS_CHECK.replace("docs/state.json", "../secret"),
            DOCS_CHECK.replace("docs/ENTRY.md", "/secret"),
            DOCS_CHECK.replace("docs/state.json", ".git/config"),
            DOCS_CHECK.replace('["docs-tool", "check", "."]', "[]"),
            DOCS_CHECK.replace("enabled=true", "enabled=false"),
            DOCS_CHECK.replace("docs/state.json", "docs/ENTRY.md"),
            DOCS_CHECK + 'other="flag"',
            DOCS_CHECK + '[checks]\n"docs/ENTRY.md"=["other"]',
        ):
            with self.subTest(config=config), self.assertRaises(ValueError):
                v.CONFIG_PATH.write_text(config)
                v.load_config("codex")

    def pin(self, digit, path="vendor/library"):
        commit = digit * 40
        v.git("update-index", "--add", "--cacheinfo", f"160000,{commit},{path}")
        Path(path).mkdir(parents=True, exist_ok=True)
        return commit

    def pins(self, payload):
        listed = json.loads(payload)["unreviewed_submodules"]
        self.assertIn("not reviewed", listed["coverage"])
        return listed["pins"]

    def test_unchanged_submodule_is_listed(self):
        commit = self.pin("1")
        v.git("commit", "-qm", "Pin")
        v.git("branch", "-f", "target")
        self.file.write_text("staged\n")
        v.git("add", self.file)
        expected = {"vendor/library": {"before": commit, "after": commit}}
        for base, worktree in [(None, False), (None, True), ("target", False)]:
            if base:
                v.git("commit", "-qm", "Candidate")
            for name in ("claude", "native"):
                reviewer = v.load_config("codex", name)
                payload = v.snapshot("goal", base, reviewer, worktree)
                self.assertEqual("snapshot" in json.loads(payload), name == "native")
                self.assertEqual(self.pins(payload), expected)
                with patch.object(v, "CORE", Path("absent")):
                    self.assertEqual(
                        payload, v.snapshot("goal", base, reviewer, worktree)
                    )
                accepted = {"submodules": ["vendor/library"]}
                self.assertEqual(
                    payload, v.snapshot("goal", base, reviewer, worktree, **accepted)
                )

    def test_result_reports_unchanged_submodule(self):
        commit = self.pin("1")
        v.git("commit", "-qm", "Pin")
        self.file.write_text("staged\n")
        v.git("add", self.file)
        payload = v.snapshot("goal", None, v.load_config("codex"))
        args = ["verify.py", "--author", "codex", "--goal", "goal", "--send"]
        args.append(hashlib.sha256(payload).hexdigest())
        output = io.StringIO()
        with (
            patch.object(sys, "argv", args),
            patch.object(v, "ask", return_value=PASS),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(v.main(), 0)
        listed = json.loads(output.getvalue())["unreviewed_submodules"]
        self.assertIn("not reviewed", listed["coverage"])
        self.assertEqual(listed["pins"]["vendor/library"]["after"], commit)

    def test_changed_submodule_needs_consent(self):
        for path in ("vendor/library", "vendor/tab\tname", 'vendor/\u00fc "x" \\y'):
            before = None
            for digit in ("1", "2", None):
                if digit:
                    after = self.pin(digit, path)
                else:
                    after = None
                    v.git("update-index", "--force-remove", path)
                for name in ("claude", "native"):
                    reviewer = v.load_config("codex", name)
                    with self.subTest(path=path, after=after, reviewer=name):
                        with self.assertRaisesRegex(ValueError, "--submodule PATH"):
                            v.snapshot("goal", None, reviewer)
                        with self.assertRaisesRegex(ValueError, "--submodule PATH"):
                            v.snapshot("goal", None, reviewer, submodules=["other"])
                        accepted = {"submodules": [path]}
                        payload = v.snapshot("goal", None, reviewer, **accepted)
                        self.assertEqual(
                            self.pins(payload),
                            {path: {"before": before, "after": after}},
                        )
                        with patch.object(v, "CORE", Path("absent")):
                            self.assertEqual(
                                payload, v.snapshot("goal", None, reviewer, **accepted)
                            )
                v.git("commit", "-qm", "Pin")
                before = after

    def test_ignore_settings_cannot_hide_a_pin(self):
        path = "vendor/library"
        Path(".gitmodules").write_text(
            f'[submodule "x"]\n\tpath = {path}\n\turl = ./x\n\tignore = all\n'
        )
        v.git("add", ".gitmodules")
        self.pin("1")
        v.git("commit", "-qm", "Pin")
        v.git("branch", "-f", "target")
        v.git("config", "diff.ignoreSubmodules", "all")
        after = self.pin("2")
        accepted = {"submodules": [path]}
        for base in (None, "target"):
            if base:
                v.git("commit", "-qm", "Candidate")
            for name in ("claude", "native"):
                reviewer = v.load_config("codex", name)
                with self.subTest(base=base, reviewer=name):
                    with self.assertRaisesRegex(ValueError, "--submodule PATH"):
                        v.snapshot("goal", base, reviewer)
                    payload = v.snapshot("goal", base, reviewer, **accepted)
                    self.assertEqual(self.pins(payload)[path]["after"], after)
                    with contextlib.redirect_stdout(io.StringIO()) as output:
                        self.assertEqual(v.show_plan(payload, reviewer), 0)
                    self.assertIn(f'   "{path}"', output.getvalue())
                    with patch.object(v, "CORE", Path("absent")):
                        self.assertEqual(
                            payload, v.snapshot("goal", base, reviewer, **accepted)
                        )

    def test_submodule_consent_is_exact(self):
        self.pin("1")
        self.pin("2", "vendor/other module")
        reviewer = v.load_config("codex")
        with self.assertRaisesRegex(ValueError, "vendor/other module"):
            v.snapshot("goal", None, reviewer, submodules=["vendor/library"])
        with self.assertRaisesRegex(ValueError, "Not a submodule: check.py"):
            v.snapshot(
                "goal",
                None,
                reviewer,
                submodules=["vendor/library", "vendor/other module", "check.py"],
            )

    def test_file_and_submodule_replace_each_other(self):
        commit = "1" * 40
        Path("other.txt").write_text("other\n" * 200)
        v.git("add", "other.txt")
        for before, after in ((None, commit), (commit, None)):
            v.git("update-index", "--force-remove", "check.py")
            if after:
                self.file.unlink()
                self.pin("1", "check.py")
            else:
                self.file.rmdir()
                self.file.write_text("file again\n")
                v.git("add", "check.py")
                Path("other.txt").write_text("changed\n" * 200)
                v.git("add", "other.txt")
            for name in ("claude", "native"):
                reviewer = v.load_config("codex", name)
                with self.subTest(after=after, reviewer=name):
                    with self.assertRaisesRegex(ValueError, "--submodule PATH"):
                        v.snapshot("goal", None, reviewer)
                    accepted = {"submodules": ["check.py"], "split": True}
                    payload = v.snapshot("goal", None, reviewer, **accepted)
                    self.assertEqual(
                        self.pins(payload),
                        {"check.py": {"before": before, "after": after}},
                    )
                    with patch.object(v, "MAX_PACKET", len(payload) - 1):
                        payload = v.snapshot("goal", None, reviewer, **accepted)
                        first, second = v.packets(payload)
                        self.assertEqual(first["patch"].count("diff --git"), 2)
                        self.assertIn("Subproject commit " + commit, first["patch"])
                        self.assertNotIn("other.txt", first["patch"])
                        self.assertIn("other.txt", second["patch"])
                        with contextlib.redirect_stdout(io.StringIO()) as output:
                            self.assertEqual(v.show_plan(payload, reviewer), 0)
                    self.assertEqual(output.getvalue().count('   "check.py"'), 1)
            v.git("commit", "-qm", "Replace")

    def test_submodule_text_in_a_file_is_no_pin(self):
        self.file.write_text("Subproject commit " + "1" * 40 + "\n")
        v.git("add", self.file)
        self.assertEqual(v.submodule_changes(v.candidate_input(None, False)[2]), {})

    def checkout(self, name):
        """Pin a real repository so that its working tree can be modified."""
        library = Path(name)
        library.mkdir(parents=True)
        for args in (
            ["init", "-q"],
            ["config", "user.name", "Fixture"],
            ["config", "user.email", "fixture@example.com"],
        ):
            v.git("-C", name, *args)
        (library / "code").write_text("first")
        v.git("-C", name, "add", "code")
        v.git("-C", name, "commit", "-qm", "Initial")
        v.git("-c", "advice.addEmbeddedRepo=false", "add", name)
        v.git("commit", "-qm", "Pin")
        return library / "code"

    def test_modified_submodule_contents_are_refused(self):
        reviewer = v.load_config("codex")
        for name in ("vendor/library", "vendor/tab\tname"):
            with self.subTest(name=name):
                code = self.checkout(name)
                v.snapshot("goal", None, reviewer, True)
                code.write_text("second")
                with self.assertRaisesRegex(ValueError, "inside submodule vendor/"):
                    v.snapshot("goal", None, reviewer, True, submodules=[name])
                v.git("-C", name, "checkout", "-q", "code")

    @unittest.skipUnless(sys.platform == "linux", "Path bytes")
    def test_submodule_path_without_utf8(self):
        v.git("config", "core.quotePath", "false")
        path = os.fsdecode(b"vendor/\xff")
        commit = self.pin("1", path)
        accepted = {"submodules": [path]}
        for name in ("claude", "native"):
            payload = v.snapshot("goal", None, v.load_config("codex", name), **accepted)
            self.assertEqual(
                self.pins(payload), {path: {"before": None, "after": commit}}
            )
            if name == "native":
                self.assertEqual(
                    json.loads(payload)["snapshot"]["changed_files"],
                    ["check.py", path],
                )
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(v.show_plan(payload, v.load_config("codex", name)), 0)
            self.assertIn(json.dumps(path), output.getvalue())
        v.git("commit", "-qm", "Pin")
        self.file.write_text("staged\n")
        v.git("add", self.file)
        for name in ("claude", "native"):
            payload = v.snapshot("goal", None, v.load_config("codex", name))
            self.assertEqual(
                self.pins(payload), {path: {"before": commit, "after": commit}}
            )

    def test_checks_run_beside_an_absent_submodule(self):
        self.pin("1")
        with v.candidate_tree(
            json.loads(
                v.snapshot("goal", None, self.reviewer, submodules=["vendor/library"])
            )
        ) as (directory, env, entries, _result):
            workspace = directory / "candidate"
            v.materialize(workspace, entries, env)
            self.assertTrue((workspace / "check.py").is_file())
            self.assertFalse((workspace / "vendor").exists())

    def test_portable_tree_and_patterns(self):
        for name in (
            "pom.xml",
            "build.gradle.kts",
            "Package.swift",
            "new.lock",
            "custom.deps",
            "ignored.txt",
            "other/yarn.lock",
        ):
            path = Path(name)
            path.parent.mkdir(exist_ok=True)
            path.write_text("hidden manifest content")
            v.git("add", name)
        v.git("commit", "-qm", "Metadata")
        self.file.write_text("change")
        v.git("add", self.file)
        self.file.write_text("unstaged")
        reviewer = v.load_config("another", "native")
        reviewer.snapshot["manifest_patterns"] = ["*.deps"]
        for base, worktree in [(None, False), (None, True), ("target", False)]:
            payload = v.snapshot("goal", base, reviewer, worktree)
            with patch.object(v, "CORE", Path("absent")):
                self.assertEqual(payload, v.snapshot("goal", base, reviewer, worktree))
            if not base:
                snap = json.loads(payload)["snapshot"]
                self.assertEqual(
                    set(snap["dependency_blobs"]),
                    {
                        "pom.xml",
                        "build.gradle.kts",
                        "Package.swift",
                        "new.lock",
                        "custom.deps",
                    },
                )
                self.assertNotIn(b"hidden manifest content", payload)
                if not worktree:
                    self.assertEqual(snap["tree"], v.git("write-tree").decode().strip())

    def test_context_suggestions_stay_local(self):
        Path("module").mkdir()
        Path("module/other.js").write_text("private data")
        v.git("add", "module")
        v.git("commit", "-qm", "JS fixture")
        path = Path("module/new.js")
        path.write_text(
            'import dep from "./other.js"\nimport secret from "../../secret"'
        )
        v.git("add", path)
        packet = v.snapshot("goal", None, self.reviewer)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(v.show_plan(packet, self.reviewer), 0)
        self.assertIn('for --context "module/other.js"', out.getvalue())
        self.assertNotIn("private data", out.getvalue())
        self.assertNotIn(b"private data", packet)

    def test_native_handoff_is_not_a_verdict(self):
        args = [
            "verify",
            "--author",
            "another",
            "--reviewer",
            "native",
            "--goal",
            "Review this",
        ]
        with (
            patch.object(v, "ask") as ask,
            patch("sys.argv", args),
            patch.object(v, "CORE", Path("absent")),
        ):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(v.main(), 2)
            digest = out.getvalue().split()[-1]
            args.extend(["--send", digest])
            with self.assertRaisesRegex(ValueError, "handoff"):
                v.main()
            args[-2] = "--handoff"
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(v.main(), 2)
                packet = json.loads(out.getvalue())
                self.assertEqual(packet["status"], "awaiting_review")
                self.assertEqual(packet["sha256"], digest)
                self.assertEqual(packet["packets"][0]["author"], "another")
                self.assertNotIn("unstaged", packet["packets"][0]["patch"])
            v.git("add", self.file)
            with self.assertRaisesRegex(ValueError, "mismatch"):
                v.main()
            ask.assert_not_called()

    def test_request_file_replaces_repeated_options(self):
        request = {
            "goal": "--personal goal",
            "author": "claude",
            "split": True,
            "snapshot": False,
            "criterion": ["Zero stays valid", "It's \"quoted\" $HOME"],
            "context": ["check.py:1-2"],
        }
        path = Path("request.json")
        path.write_text(json.dumps(request))
        options = ["--goal=--personal goal", "--author", "claude", "--split"]
        for text in request["criterion"]:
            options += ["--criterion", text]
        options += ["--context", "check.py:1-2"]
        from_file = ["--request", str(path)]

        def call(*arguments):
            with (
                patch("sys.argv", ["verify", *arguments]),
                contextlib.redirect_stdout(io.StringIO()) as out,
                contextlib.redirect_stderr(io.StringIO()) as err,
            ):
                try:
                    code = v.cli()
                except SystemExit as error:
                    code = error.code
            return code, out.getvalue(), err.getvalue()

        with patch.object(v, "review_parts", return_value=PASS) as review:
            preview = call(*options)
            self.assertEqual(preview, call(*from_file))
            self.assertEqual(preview[0], 2)
            digest = preview[1].split()[-1]
            self.assertEqual(call(*from_file, "--send", digest)[0], 0)
            review.assert_called_once()
            defaults = {**request, "submodule": []}
            del defaults["snapshot"]
            path.write_text(json.dumps(defaults))
            self.assertEqual(preview, call(*from_file))
            path.write_text(json.dumps({**request, "goal": "Another goal"}))
            code, _, problem = call(*from_file, "--send", digest)
            self.assertEqual(code, 2)
            self.assertIn("Preview mismatch", problem)
            for extra in (["--goal", "x"], ["--split"], ["--context", "check.py"]):
                code, out, problem = call(*from_file, *extra)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("--request replaces", problem)
            for text in (
                "[]",
                '{"goal": "x", "goal": "y"}',
                '{"goal": "x", "send": "0"}',
                '{"goal": ["x"]}',
                '{"goal": "x", "split": "yes"}',
                '{"goal": "x", "criterion": "one"}',
                '{"goal": "x", "criterion": [1]}',
                '{"goal": "x", "worktree": true, "base": "target"}',
            ):
                with self.subTest(text):
                    path.write_text(text)
                    code, out, problem = call(*from_file)
                    self.assertEqual((code, out), (2, ""))
                    self.assertRegex(problem, "request|not allowed with")
            review.assert_called_once()

    def test_codex_never_needs_claude(self):
        reviewer = v.load_config("codex", "codex")
        reviewer.tools["bubblewrap"] = None
        with (
            patch.object(v, "claude_package") as claude,
            self.assertRaisesRegex(ValueError, "Bubblewrap"),
        ):
            v.runtime(reviewer)
        claude.assert_not_called()

    def test_portable_split_needs_no_core(self):
        for index in range(2):
            name = Path(f"part-{index}.txt")
            name.write_text("row of text\n" * 12000)
            v.git("add", name)
        with patch.object(v, "core") as helper:
            parts = json.loads(v.snapshot("goal", None, self.reviewer, split=True))
            self.assertEqual(len(parts), 2)
            self.assertEqual(
                "".join(p["patch"] for p in parts),
                v.git(
                    "diff", "--cached", "--full-index", "-U12", "HEAD", "--"
                ).decode(),
            )
            helper.assert_not_called()
