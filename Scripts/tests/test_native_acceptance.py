"""Real Git scope and read-only receipt verification regressions."""
import hashlib
import importlib.util
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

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

    def inspect(self, head, loader=None, context=None):
        if loader is None:
            loader = lambda: self.fail("Unnecessary native gate load")
        return gate.inspect(self.repo, self.authority, self.base, head, loader, context)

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

    def test_editor_platform_selection(self):
        self.assertEqual(gate.selected(gate.selection(["MyRAM/Views/NoteEditorView.swift"])),
                         ["iphone", "ipad"])
        self.assertEqual(gate.selected(gate.selection(["MyRAM/Mac/MacNoteEditorView.swift"])), ["mac"])
        self.assertEqual(gate.selected(gate.selection(["MyRAM/Markdown/MarkdownPreview.swift"])),
                         ["mac", "iphone", "ipad"])

    def test_missing_receipt_is_outstanding(self):
        head = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        report = self.inspect(head, lambda: {})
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
                                         work=str(self.root / "removed"))))
        for name in ("one.png", "two.png"):
            (run / "raw" / name).write_bytes(name.encode())
        def proof(path, candidate, original_device):
            self.assertEqual(candidate, source)
            self.assertEqual(original_device, device)
            owner = json.loads((path / ledger.relative_to(run)).read_text())
            if owner["candidate"] != candidate:
                raise ValueError("wrong candidate")
            files = [ledger, *sorted((path / "raw").glob("*.png"))]
            return {str(p.relative_to(self.parent)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
        key = lambda sha, platform, device: f"native-pass-{sha}-{platform}-{device or 'host'}"
        marker = self.parent / (key(source, platform, device) + "-fixture") / "manifests/run.json"
        marker.parent.mkdir(parents=True)
        receipt = dict(candidate=source, platform=platform, device=device, project="MyRAM",
                       status="passed", run=run.name, hashes=proof(run, source, device))
        if context is not None:
            receipt.update(schema_version=2, retention_state="sealed", context=context,
                           hashes=gate.full_proof(run))
        marker.write_text(json.dumps(receipt))
        return run, marker, lambda: dict(proof=proof, receipt_key=key)

    def test_exact_receipt_and_documentation_equivalent_reuse(self):
        source = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        context = {"xcode": "fixture"}
        lookup = lambda *_: context
        _, marker, loader = self.receipt(source, context=context)
        report = self.inspect(source, loader, lookup)
        self.assertEqual(report["status"], "passed")
        evidence = report["requirements"][0]["evidence"]
        self.assertEqual(evidence["receipt_sha256"], hashlib.sha256(marker.read_bytes()).hexdigest())
        head = self.change("docs/editor.md", "docs")
        evidence = self.inspect(head, loader, lookup)["requirements"][0]["evidence"]
        self.assertEqual(evidence["source_candidate"], source)
        self.assertEqual(evidence["unchanged_input_exceptions"], ["docs/editor.md"])

    def test_changed_input_does_not_reuse_receipt(self):
        source = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        _, _, loader = self.receipt(source)
        head = self.change("MyRAM/Mac/MacNoteEditorView.swift", "changed editor")
        self.assertEqual(self.inspect(head, loader)["status"], "outstanding")

    def test_tampered_or_redirected_receipt_evidence_fails(self):
        source = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        run, _, loader = self.receipt(source)
        image = run / "raw/one.png"
        image.write_bytes(b"tampered")
        self.assertEqual(self.inspect(source, loader)["status"], "outstanding")
        image.unlink()
        outside = self.root / "outside.png"
        outside.write_bytes(b"one.png")
        image.symlink_to(outside)
        self.assertEqual(self.inspect(source, loader)["status"], "outstanding")

    def test_platform_reuse_ignores_other_platform_and_dispatch_only_changes(self):
        source = self.change("MyRAM/Views/NoteEditorView.swift", "iOS")
        context = {"runtime": "iOS fixture"}
        run, marker, loader = self.receipt(source, "iphone", context)
        original = marker.read_bytes()
        head = self.change("MyRAM/Mac/MacNoteEditorView.swift", "Mac")
        head = self.change("Scripts/verify.py", "ordinary dispatcher")
        lookup = lambda *_: context
        result = gate.receipt_for(self.repo, self.parent, head, "iphone", loader(), current_context=lookup)
        self.assertEqual(result["source_candidate"], source)
        self.assertEqual(marker.read_bytes(), original)
        self.assertIsNone(gate.receipt_for(self.repo, self.parent, head, "ipad", loader(), current_context=lookup))
        self.assertIsNone(gate.receipt_for(
            self.repo, self.parent, head, "iphone", loader(), current_context=lambda *_: {"runtime": "changed"}))
        (run / "raw/unindexed.log").write_text("new file")
        self.assertIsNone(gate.receipt_for(self.repo, self.parent, head, "iphone", loader(), current_context=lookup))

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
        _, _, loader = self.receipt(source)
        self.assertEqual(self.inspect(source, loader)["status"], "passed")
        head = self.change("docs/editor.md", "documentation")
        self.assertEqual(self.inspect(head, loader)["status"], "outstanding")

    def test_explicit_execution_records_context_without_copying_evidence(self):
        head = self.change("MyRAM/Mac/MacNoteEditorView.swift", "editor")
        run, marker, loader = self.receipt(head)
        module = loader()
        marker.unlink()
        (run / "raw/test-tree.json").write_text("{}")
        context = {"xcode": "fixture"}
        module["execute"] = Mock(return_value=dict(run=run.name, device=None))
        module["archive"] = Mock()
        lookup = lambda *_: context
        with patch.object(gate, "REPO", self.repo), patch.object(gate, "input_context", return_value=context):
            gate.verify_platform(module, head, "mac", self.parent, None, {}, lookup, False)
            gate.verify_platform(module, head, "mac", self.parent, None, {}, lookup, False)
        module["execute"].assert_called_once()
        module["archive"].assert_called_once()
        result = self.inspect(head, lambda: module, lookup)["requirements"][0]["evidence"]
        self.assertEqual(result["source_candidate"], head)
        self.assertIn(run.name + "/raw/test-tree.json", result["artifact_hashes"])
        self.assertEqual(len(list(self.parent.glob("*/raw"))), 1)

    def test_diverged_target_cannot_certify_merge(self):
        head = self.change("Scripts/pre-push", "hook")
        self.git("checkout", "--detach", "-q", self.base)
        target = self.change("README.md", "advanced target")
        with self.assertRaisesRegex(ValueError, "Integrate the exact"):
            gate.inspect(self.repo, self.authority, target, head,
                         lambda: self.fail("No native gate load on stale candidate"))

    def test_empty_scope_cannot_certify_release(self):
        with self.assertRaisesRegex(ValueError, "no independent scope"):
            self.inspect(self.base)


if __name__ == "__main__":
    unittest.main()
