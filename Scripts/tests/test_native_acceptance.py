"""Real Git scope and read-only receipt verification regressions."""
import hashlib
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "tools/native-ui/verify_native.py"
SPEC = importlib.util.spec_from_file_location("native_acceptance", SCRIPT)
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)


class NativeAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.authority = self.root / "Evidence"
        self.parent = self.authority / "MyRAM/UI-Automation"
        self.parent.mkdir(parents=True)
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.base = self.change("README.md", "base")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def change(self, path, content):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
        self.git("add", path)
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def inspect(self, head, context=None):
        return gate.inspect(self.repo, self.authority, self.base, head, context)

    def context(self, platform="mac"):
        settings = dict(os="fixture-os", architecture="arm64", xcode="fixture-xcode",
                        developer="/fixture/xcodebuild", overrides={}, preferences={},
                        tools={"xcodebuild": ["/fixture/xcodebuild", "a" * 64]})
        if platform == "mac":
            settings.update(displays=[], signing=[])
        else:
            settings.update(device_type="fixture-device", runtime="fixture-runtime",
                            runtime_build="fixture-build", sdk="fixture-sdk")
        return settings

    def test_tooling_does_not_require_native_receipts(self):
        head = self.change("Scripts/pre-push", "hook")
        report = self.inspect(head)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["selection"][0]["status"], "not_applicable")
        self.assertTrue(all(x["status"] == "not_applicable" for x in report["requirements"]))

    def test_unknown_packaging_or_storage_impact_blocks_without_launch(self):
        head = self.change("MyRAM/PersistenceManager.swift", "change")
        report = self.inspect(head)
        self.assertEqual(report["status"], "outstanding")
        self.assertEqual(report["selection"][0]["status"], "outstanding")

    def test_local_ownership_launchers_do_not_call_git(self):
        scripts = SCRIPT.parents[2] / "Scripts"
        bin_dir = self.root / "isolated-bin"
        bin_dir.mkdir()
        for command, body in (("git", "exit 92"), ("python3", 'printf "%s\\n" "$@"')):
            stub = bin_dir / command
            stub.write_text("#!/bin/sh\n" + body + "\n")
            stub.chmod(0o755)
        env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
                   NATIVE_UI_TOOLKIT_REPO=str(self.root / "absent-toolkit"))
        targets = (
            ("run-mac-editor-verification.sh", "native-host-ownership.py", ["--recover-only"]),
            ("run-installed-editor-verification.sh", "native-simulator-ownership.py",
             ["--recover-only", "2982EBB5-D695-4144-A3CC-AC38E480F319"]),
        )
        for launcher, supervisor, args in targets:
            with self.subTest(launcher=launcher):
                result = subprocess.run(["/bin/bash", str(scripts / launcher), *args], cwd=self.repo,
                                        env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines()[:2], ["-B", str(scripts / supervisor)])
                self.assertTrue((scripts / supervisor).is_file())
                self.assertTrue(all(arg in result.stdout.splitlines() for arg in args))
                self.assertEqual(gate.selected(gate.selection(["Scripts/" + launcher, "Scripts/" + supervisor])), [])

    def test_editor_platform_selection(self):
        self.assertEqual(gate.selected(gate.selection(["MyRAM/Views/NoteEditorView.swift"])),
                         ["iphone", "ipad"])
        self.assertEqual(gate.selected(gate.selection(["MyRAM/Mac/MacNoteEditorView.swift"])), ["mac"])
        self.assertEqual(gate.selected(gate.selection(["MyRAM/Markdown/MarkdownPreview.swift"])),
                         ["mac", "iphone", "ipad"])

    def test_missing_receipt_is_outstanding(self):
        head = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        report = self.inspect(head)
        self.assertEqual(report["status"], "outstanding")
        self.assertEqual(report["requirements"][0]["status"], "outstanding")

    def receipt(self, source, platform="mac", context=None):
        device = {"mac": None, "iphone": "06578B78-4C93-4E78-9458-88A90310FA8F",
                  "ipad": "2982EBB5-D695-4144-A3CC-AC38E480F319"}[platform]
        run = self.parent / ("test-run-" + platform)
        run.mkdir()
        (run / "manifests").mkdir()
        (run / "raw").mkdir()
        ledger = run / ("manifests/ownership.json" if device else "manifests/host-ownership.json")
        ledger.write_text(json.dumps(dict(candidate=source, cleanup="verified", outcome="passed",
                                         work=str(self.root / "removed"), device=device)))
        for name in ("one.png", "two.png"):
            (run / "raw" / name).write_bytes(name.encode())
        files = [ledger, *sorted((run / "raw").glob("*.png"))]
        hashes = {str(path.relative_to(self.parent)): hashlib.sha256(path.read_bytes()).hexdigest()
                  for path in files}
        marker = self.parent / (gate.receipt_key(source, platform, device) + "-fixture") / "manifests/run.json"
        marker.parent.mkdir(parents=True)
        receipt = dict(candidate=source, platform=platform, device=device, project="MyRAM",
                       status="passed", run=run.name, hashes=hashes)
        if context is not None:
            receipt.update(schema_version=2, retention_state="sealed", context=context,
                           hashes=gate.full_proof(run))
        marker.write_text(json.dumps(receipt))
        return run, marker

    def test_exact_receipt_and_documentation_equivalent_reuse(self):
        source = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        context = self.context()
        lookup = lambda *_: context
        _, marker = self.receipt(source, context=context)
        report = self.inspect(source, lookup)
        self.assertEqual(report["status"], "passed")
        evidence = report["requirements"][0]["evidence"]
        self.assertEqual(evidence["receipt_sha256"], hashlib.sha256(marker.read_bytes()).hexdigest())
        head = self.change("docs/editor.md", "docs")
        evidence = self.inspect(head, lookup)["requirements"][0]["evidence"]
        self.assertEqual(evidence["source_candidate"], source)
        self.assertEqual(evidence["unchanged_input_exceptions"], ["docs/editor.md"])

    def test_same_commit_v2_requires_recorded_and_current_context(self):
        head = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        context = self.context()
        _, marker = self.receipt(head, context=context)
        original = json.loads(marker.read_bytes())
        for recorded in (None, {}, "malformed", {"xcode": "incomplete"}, context):
            for current in (None, {}, dict(context, xcode="changed"), context):
                with self.subTest(recorded=recorded, current=current):
                    marker.write_text(json.dumps(dict(original, context=recorded)))
                    lookup = None if current is None else lambda *_: current
                    expected = "passed" if recorded == current == context else "outstanding"
                    self.assertEqual(self.inspect(head, lookup)["status"], expected)
        marker.write_text(json.dumps({key: value for key, value in original.items() if key != "context"}))
        self.assertEqual(self.inspect(head, lambda *_: context)["status"], "outstanding")

    def test_exact_legacy_receipt_uses_repository_owned_cli(self):
        installed_script = self.repo / "tools/native-ui/verify_native.py"
        self.change("tools/native-ui/verify_native.py", SCRIPT.read_text())
        head = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        self.receipt(head)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        git = bin_dir / "git"
        git.write_text("#!/bin/sh\n[ \"$1\" != -C ] || exit 92\nexec " + shutil.which("git") + ' "$@"\n')
        git.chmod(0o755)
        env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"])
        result = subprocess.run(
            [sys.executable, "-B", str(installed_script), "--check-acceptance", self.base, head,
             str(self.authority)], cwd=self.repo, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["requirements"][0]["evidence"]["source_candidate"], head)
        self.assertEqual(report["verifier_blob"], self.git("rev-parse", "HEAD:tools/native-ui/verify_native.py"))

    def test_changed_input_does_not_reuse_receipt(self):
        source = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        context = self.context()
        self.receipt(source, context=context)
        head = self.change("MyRAM/Mac/MacNoteEditorView.swift", "changed editor")
        self.assertEqual(self.inspect(head, lambda *_: context)["status"], "outstanding")

    def test_tampered_or_redirected_receipt_evidence_fails(self):
        source = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        run, _ = self.receipt(source)
        image = run / "raw/one.png"
        image.write_bytes(b"tampered")
        self.assertEqual(self.inspect(source)["status"], "outstanding")
        image.unlink()
        outside = self.root / "outside.png"
        outside.write_bytes(b"one.png")
        image.symlink_to(outside)
        self.assertEqual(self.inspect(source)["status"], "outstanding")

    def test_platform_reuse_ignores_other_platform_and_dispatch_only_changes(self):
        source = self.change("MyRAM/Views/NoteEditorView.swift", "iOS")
        context = self.context("iphone")
        run, marker = self.receipt(source, "iphone", context)
        original = marker.read_bytes()
        head = self.change("MyRAM/Mac/MacNoteEditorView.swift", "Mac")
        head = self.change("Scripts/verify.py", "ordinary dispatcher")
        lookup = lambda *_: context
        result = gate.receipt_for(self.repo, self.parent, head, "iphone", current_context=lookup)
        self.assertEqual(result["source_candidate"], source)
        self.assertEqual(marker.read_bytes(), original)
        self.assertIsNone(gate.receipt_for(self.repo, self.parent, head, "ipad", current_context=lookup))
        self.assertIsNone(gate.receipt_for(
            self.repo, self.parent, head, "iphone", current_context=lambda *_: dict(context, runtime="changed")))
        (run / "raw/unindexed.log").write_text("new file")
        self.assertIsNone(gate.receipt_for(self.repo, self.parent, head, "iphone", current_context=lookup))

    def test_changed_shared_dependency_pin_stays_outstanding(self):
        workflow = gate.WORKFLOW
        configuration = "repository: benjamindrong/NearbySyncCore\nref: "
        source = self.change(workflow, configuration + "a" * 40 + "\n")
        same_pin = self.change(workflow, configuration + "a" * 40 + "\n# manual only")
        self.assertTrue(gate.installed_differences(self.repo, source, same_pin, "mac")[1])
        head = self.change(workflow, configuration + "b" * 40 + "\n")
        self.assertFalse(gate.installed_differences(self.repo, source, head, "mac")[1])
        self.assertEqual(self.inspect(head)["status"], "outstanding")

    def test_legacy_pass_is_not_promoted_to_cross_commit_equivalence(self):
        source = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        self.receipt(source)
        self.assertEqual(self.inspect(source, lambda *_: self.fail("Legacy receipt queried context"))["status"], "passed")
        head = self.change("docs/editor.md", "documentation")
        self.assertEqual(self.inspect(head)["status"], "outstanding")

    def test_explicit_execution_records_context_without_copying_evidence(self):
        head = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        run, marker = self.receipt(head)
        marker.unlink()
        (run / "raw/test-tree.json").write_text("{}")
        context = self.context()
        lookup = lambda *_: context
        with patch.object(gate, "REPO", self.repo), patch.object(gate, "input_context", return_value=context), \
                patch.object(gate, "execute", return_value=run) as execute, patch.object(gate, "archive") as archive:
            gate.verify_platform(head, "mac", self.parent, None, {}, lookup, False)
            gate.verify_platform(head, "mac", self.parent, None, {}, lookup, False)
        execute.assert_called_once()
        archive.assert_called_once()
        result = self.inspect(head, lookup)["requirements"][0]["evidence"]
        self.assertEqual(result["source_candidate"], head)
        self.assertIn(run.name + "/raw/test-tree.json", result["artifact_hashes"])
        self.assertEqual(len(list(self.parent.glob("*/raw"))), 1)

    def test_execution_does_not_publish_receipt_without_stable_context(self):
        head = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        run, marker = self.receipt(head)
        marker.unlink()
        context = self.context()
        for before, after in ((None, context), (context, None), (context, dict(context, xcode="changed"))):
            with self.subTest(before=before, after=after), patch.object(gate, "REPO", self.repo), \
                    patch.object(gate, "execute", return_value=run) as execute, \
                    patch.object(gate, "input_context", return_value=after), patch.object(gate, "archive") as archive:
                gate.verify_platform(head, "mac", self.parent, None, {}, lambda *_: before, False)
                execute.assert_called_once()
                archive.assert_not_called()
                self.assertFalse(list(self.parent.glob("native-pass-*/manifests/run.json")))

    def test_diverged_target_cannot_certify_merge(self):
        head = self.change("Scripts/pre-push", "hook")
        self.git("checkout", "--detach", "-q", self.base)
        target = self.change("README.md", "advanced target")
        with self.assertRaisesRegex(ValueError, "Integrate the exact"):
            gate.inspect(self.repo, self.authority, target, head)

    def record_review(self, candidate, changed_paths):
        record = {"schema": "myram.installed-editor-reviewed-impact.v1", "reviews": [
            {"target": self.base, "source": "review fixture", "changes": [
                {"path": path, "before": gate.tree_entry(self.repo, self.base, path),
                 "after": gate.tree_entry(self.repo, candidate, path),
                 "reason": "Reviewed non-editor behavior; covered by focused native tests"}
                for path in changed_paths]}]}
        return self.change(gate.REVIEW_PATH, json.dumps(record))

    def test_reviewed_non_editor_scope_is_exact_and_persisted(self):
        path = "MyRAM/Platform/PublicLink.swift"
        candidate = self.change(path, "link")
        head = self.record_review(candidate, [path])
        report = self.inspect(head)
        self.assertEqual(report["status"], "passed")
        row = next(row for row in report["selection"] if row["path"] == path)
        self.assertEqual(row["status"], "not_applicable")
        self.assertEqual(row["review"]["target"], self.base)
        self.assertEqual(row["review"]["after"], gate.tree_entry(self.repo, head, path))
        self.assertEqual(self.inspect(self.change(path, "changed link"))["status"], "outstanding")

    def test_review_does_not_cover_additional_source_inputs(self):
        path = "MyRAM/Platform/PublicLink.swift"
        candidate = self.change(path, "link")
        self.record_review(candidate, [path])
        head = self.change("MyRAM/PersistenceManager.swift", "unreviewed")
        report = self.inspect(head)
        self.assertEqual(report["status"], "outstanding")
        self.assertTrue(all(row["status"] == "outstanding" for row in report["selection"]
                            if row["path"] in (path, "MyRAM/PersistenceManager.swift")))

    def test_review_cannot_waive_classified_editor_acceptance(self):
        editor = "MyRAM/Mac/MacNoteEditorView.swift"
        self.change(editor, "editor")
        other = "MyRAM/Platform/PublicLink.swift"
        candidate = self.change(other, "link")
        head = self.record_review(candidate, [editor, other])
        report = self.inspect(head, lambda: {})
        self.assertEqual(report["status"], "outstanding")
        self.assertEqual(report["requirements"][0]["status"], "outstanding")
        self.assertEqual(next(row for row in report["selection"] if row["path"] == editor)["status"],
                         "required")

    def test_empty_scope_cannot_certify_release(self):
        with self.assertRaisesRegex(ValueError, "no independent scope"):
            self.inspect(self.base)


if __name__ == "__main__":
    unittest.main()
