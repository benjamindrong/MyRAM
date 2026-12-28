"""MyRAM's versioned installed-editor acceptance selection and receipt check."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PLATFORMS = ("mac", "iphone", "ipad")
POLICY_VERSION = 3
AUTHORITY = Path("/Users/Shared/Dev/Evidence")
VOLUME = Path("/Volumes/DevArchive")
ARCHIVE_UUID = "0A0B33E2-61C1-4767-8FA3-9124DF44B70B"
IOS = ("iphone", "ipad")
WORKFLOW = ".github/workflows/pr-verification.yml"
# These paths affect publication/verification tooling, not installed editor
# behavior. Changes to actual runners, packaging and app code are not exempt.
TOOLING = {
    "Scripts/pre-push", "Scripts/verify.py", "tools/native-ui/verify_native.py",
    "Scripts/tests/test_pre_push.py", "Scripts/tests/test_native_verifier.py",
    "Scripts/tests/test_native_acceptance.py", "tools/native-ui/reviewed-impact-v1.json",
}
# The installed iOS worker runs hosted MyRAMTests, not MyRAMUITests.
# Both simulator families build the same sources. A family-specific exception
# requires a verified boundary in the worker or production target, not a name.
PUBLICATION = {WORKFLOW, "AGENTS.md", ".gitignore"}
MAC_INPUTS = ("MyRAM/Mac/", "MyRAMMacTests/", "MyRAMMacWidget/", "Scripts/run-mac-editor-")
IOS_INPUTS = ("MyRAM/iOS/", "MyRAM/Views/", "MyRAMTests/", "MyRAMWidget/", "Scripts/run-installed-")
SCHEMES = "MyRAM.xcodeproj/xcshareddata/xcschemes/"
OWNERSHIP_INPUTS = {
    "Scripts/run-mac-editor-verification.sh": ("mac",),
    "Scripts/native-host-ownership.py": ("mac",),
    "Scripts/run-installed-editor-verification.sh": IOS,
    "Scripts/native-simulator-ownership.py": IOS,
    "Scripts/retire-verification-worktree.py": PLATFORMS,
}


def documentation(path):
    return path in ("README.md", "Scripts/README.md", "LICENSE") or (
        path.startswith("docs/") and path.endswith(".md"))


def classify(path):
    if documentation(path) or path in TOOLING or path in PUBLICATION:
        return (), "publication, verification tooling or documentation only"
    if path in OWNERSHIP_INPUTS:
        return (), "installed run ownership tooling; no editor scenario change"
    if path.startswith("MyRAMUITests/"):
        return (), "separate XCUITest suite; outside installed-editor verification"
    if path.startswith(("MyRAM/Mac/MacEditor", "MyRAM/Mac/MacMarkdownPreview")) or path in {
        "MyRAM/Mac/MacNoteEditorView.swift", "MyRAM/Mac/MacNoteViewZoom.swift",
        "MyRAM/Mac/MacTextViewRepresentable.swift",
        "MyRAMMacTests/MacMarkdownPreviewIntegrationTests.swift",
        "Scripts/run-mac-editor-verification-worker.sh",
    }:
        return ("mac",), "installed native Mac editor scenario"
    if path.startswith("MyRAM/Views/Editor/") or path in {
        "MyRAM/Views/NoteDetailView.swift", "MyRAM/Views/NoteEditorView.swift",
        "MyRAMTests/MarkdownPreviewIntegrationTests.swift",
        "Scripts/run-installed-session.sh",
        "MyRAM.xcodeproj/xcshareddata/xcschemes/MyRAMInstalledEditor.xcscheme",
    }:
        return ("iphone", "ipad"), "installed iOS editor scenario"
    if path.startswith(("MyRAM/Markdown/", "MyRAM/Sync/EditorApplication/")):
        return PLATFORMS, "shared installed editor scenario"
    # In particular, packaging, migration, synchronization and unknown changes
    # require scoped impact review; an editor screenshot is not proof of them.
    return None, "unclassified impact; resolve applicable acceptance in the versioned contract"


def installed_inputs(path):
    """Return the installed-editor targets that can consume a tracked path."""
    if documentation(path) or path in TOOLING or path in PUBLICATION:
        return ()
    if path in OWNERSHIP_INPUTS:
        return OWNERSHIP_INPUTS[path]
    if path.startswith("MyRAMUITests/") or path == SCHEMES + "MyRAM.xcscheme":
        return ()
    if path.startswith(MAC_INPUTS) or path in {
        "MyRAMMac.entitlements", "MyRAMMacWidgetExtension.entitlements", SCHEMES + "MyRAMMac.xcscheme",
    }:
        return ("mac",)
    if path.startswith(IOS_INPUTS) or path in {
        "MyRAM/MyRAMApp.swift", "MyRAM/Info.plist", "MyRAM/MyRAM.entitlements",
        "MyRAMWidgetExtension.entitlements", SCHEMES + "MyRAMInstalledEditor.xcscheme",
    }:
        return IOS
    return PLATFORMS


def dependency_pin_changed(repo, source, head):
    def pins(revision):
        try:
            content = git(repo, "show", f"{revision}:{WORKFLOW}").decode()
        except subprocess.CalledProcessError:
            return ()
        return re.findall(
            r"(?m)^\s*repository:\s*benjamindrong/NearbySyncCore\s*\n\s*ref:\s*([0-9a-f]{40})\s*$",
            content,
        )

    before = pins(source)
    return len(before) != 1 or before != pins(head)


def installed_differences(repo, source, head, platform):
    changed = paths_between(repo, source, head)
    equivalent = not any(platform in installed_inputs(path) for path in changed)
    if equivalent and WORKFLOW in changed:
        equivalent = not dependency_pin_changed(repo, source, head)
    return changed, equivalent


def selection(paths, dependency_changed=False, reviewed=None):
    reviewed = reviewed or {}
    rows = []
    for path in sorted(set(paths)):
        platforms, reason = classify(path)
        if path == WORKFLOW and dependency_changed:
            platforms, reason = None, "NearbySyncCore dependency pin changed; review shared native impact"
        if platforms is None and path in reviewed:
            decision = reviewed[path]
            rows.append(dict(path=path, platforms=(), status="not_applicable",
                             reason=decision["reason"], review=decision))
        else:
            rows.append(dict(path=path, platforms=platforms, reason=reason,
                             status="outstanding" if platforms is None else
                             "required" if platforms else "not_applicable"))
    return rows


def selected(rows):
    return [p for p in PLATFORMS if any(p in (row["platforms"] or ()) for row in rows)]


def git(repo, *args):
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=repo)


def paths_between(repo, source, head):
    return [p.decode("utf-8", "surrogateescape") for p in git(
        repo, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", source, head, "--"
    ).split(b"\0") if p]


REVIEW_PATH = "tools/native-ui/reviewed-impact-v1.json"


def tree_entry(repo, revision, path):
    data = git(repo, "ls-tree", "-z", revision, "--", ":(literal)" + path)
    if not data:
        return None
    entry, name = data.removesuffix(b"\0").split(b"\t", 1)
    if name.decode("utf-8", "surrogateescape") != path:
        raise ValueError("Unexpected reviewed tree entry")
    return entry.decode("ascii")


def reviewed_impacts(repo, base, head, paths):
    """Bind a reviewed non-editor decision to the entire exact behavioral diff.

    A changed source/test/build input invalidates the decision. A review cannot
    override a classified native editor requirement or mark evidence passed.
    """
    unknown = {path for path in paths if classify(path)[0] is None}
    if not unknown:
        return {}
    entry = tree_entry(repo, head, REVIEW_PATH)
    if entry is None:
        return {}
    if not re.fullmatch(r"100644 blob [0-9a-f]{40}", entry):
        raise ValueError("Reviewed impact must be a regular committed JSON blob")
    document = json.loads(git(repo, "cat-file", "blob", entry.split()[-1]))
    if (not isinstance(document, dict) or set(document) != {"schema", "reviews"}
            or document["schema"] != "myram.installed-editor-reviewed-impact.v1"
            or not isinstance(document["reviews"], list)):
        raise ValueError("Invalid reviewed-impact contract")
    scope = {p for p in paths if classify(p)[0] != ()}
    actual = {p: (tree_entry(repo, base, p), tree_entry(repo, head, p)) for p in scope}
    matches = []
    for review in document["reviews"]:
        if (not isinstance(review, dict) or set(review) != {"target", "source", "changes"}
                or not oid(review["target"]) or not isinstance(review["source"], str)
                or not review["source"].strip() or not isinstance(review["changes"], list)):
            raise ValueError("Invalid reviewed-impact record")
        decisions = {}
        for change in review["changes"]:
            if (not isinstance(change, dict) or set(change) != {"path", "before", "after", "reason"}
                    or not isinstance(change["path"], str) or not change["path"]
                    or change["path"] in decisions or not isinstance(change["reason"], str)
                    or not change["reason"].strip()
                    or change["before"] == change["after"]
                    or any(v is not None and (not isinstance(v, str)
                        or not re.fullmatch(r"100(?:644|755) blob [0-9a-f]{40}", v))
                           for v in (change["before"], change["after"]))):
                raise ValueError("Invalid reviewed-impact change")
            decisions[change["path"]] = change
        if (review["target"] == base and set(decisions) == scope
                and all(actual[p] == (d["before"], d["after"]) for p, d in decisions.items())):
            matches.append({p: dict(decisions[p], source=review["source"], target=base,
                                    contract_blob=entry.split()[-1]) for p in unknown})
    if len(matches) > 1:
        raise ValueError("Ambiguous reviewed-impact decisions")
    return matches[0] if matches else {}


def oid(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value) is not None


def commit(repo, value):
    return oid(value) and git(repo, "cat-file", "-t", value).strip() == b"commit"


def archive():
    info = plistlib.loads(subprocess.check_output(["/usr/sbin/diskutil", "info", "-plist", str(VOLUME)]))
    if (info["VolumeUUID"] != ARCHIVE_UUID or info["MountPoint"] != str(VOLUME)
            or info["Internal"] or not info["Writable"]
            or AUTHORITY.resolve(strict=True) != VOLUME / "Evidence" or not os.access(AUTHORITY, os.W_OK)):
        raise ValueError("Canonical writable DevArchive unavailable")


def simulator(platform, requested):
    family = "iPhone" if platform == "iphone" else "iPad"
    data = json.loads(subprocess.check_output(["xcrun", "simctl", "list", "devices", "available", "-j"]))
    devices = [device for runtime, batch in data["devices"].items()
               if runtime.startswith("com.apple.CoreSimulator.SimRuntime.iOS-")
               for device in batch if device["deviceTypeIdentifier"].split(".")[-1].startswith(family)
               and device["state"] in ("Shutdown", "Booted") and (not requested or device["udid"] == requested)]
    if not devices:
        raise ValueError(f"No compatible existing {family} simulator")
    return min(devices, key=lambda device: (device["state"] != "Shutdown", device["udid"]))["udid"]


def receipt_key(head, platform, device):
    return f"native-pass-{head}-{platform}-{device or 'host'}"


def execute(head, platform, parent, device, env):
    script = ("Scripts/run-mac-editor-verification.sh" if platform == "mac"
              else "Scripts/run-installed-editor-verification.sh")
    command = ["bash", script, *([device] if device else [])]
    print("NATIVE_UI_START", "MyRAM", head, platform, *command, flush=True)
    with subprocess.Popen(command, cwd=REPO, env=env, stdout=subprocess.PIPE, text=True) as process:
        runs = set()
        for line in process.stdout:
            print(line, end="", flush=True)
            if line.startswith(str(parent) + "/"):
                path = Path(line.strip())
                if path.parent == parent:
                    runs.add(path)
        if process.wait() != 0:
            raise ValueError(f"{platform} native verification failed")
    if len(runs) != 1:
        raise ValueError("Missing or ambiguous native run")
    run = runs.pop()
    if run.is_symlink() or run.resolve(strict=True).parent != parent.resolve(strict=True):
        raise ValueError("Unexpected native evidence path")
    proof_files(run, head, device)
    if (git(REPO, "status", "--porcelain", "--untracked-files=all")
            or git(REPO, "rev-parse", "HEAD").decode().strip() != head):
        raise ValueError("Candidate changed during native verification")
    return run


def canonical_file(path, root):
    # No evidence symlink may redirect a read outside its canonical run.
    relative = path.relative_to(root)
    return path.is_file() and all(not (root / p).is_symlink()
                                  for p in (relative, *relative.parents))


def digest(path):
    with path.open("rb") as stream:
        checksum = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
        return checksum.hexdigest()


def proof_files(run, head, device):
    if (run / "manifests/retention.log").exists():
        raise ValueError("Unexpected redirected evidence")
    ledger = run / "manifests" / ("ownership.json" if device else "host-ownership.json")
    images = sorted((run / "raw").rglob("*.png"))
    if len(images) < 2 or not all(canonical_file(path, run.parent) for path in [ledger, *images]):
        raise ValueError("Missing original ownership or image evidence")
    owner = json.loads(ledger.read_bytes())
    if (owner["candidate"] != head or owner["cleanup"] != "verified"
            or owner["outcome"] not in ("pass", "passed") or os.path.lexists(owner["work"])
            or (device and owner["device"] != device)):
        raise ValueError("Unverified candidate or cleanup")
    return [ledger, *images]


def full_proof(run):
    files = {}
    for area in ("raw", "manifests"):
        directory = run / area
        if not directory.is_dir() or directory.is_symlink():
            raise ValueError("Missing or redirected evidence directory")
        for path in sorted(directory.rglob("*")):
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise ValueError("Unsupported evidence object")
            if path.is_file():
                files[str(path.relative_to(run.parent))] = digest(path)
    return files


PREFERENCES = (
    "AppleAccentColor", "AppleAquaColorVariant", "AppleInterfaceStyle",
    "AppleLanguages", "AppleLocale", "AppleShowScrollBars", "AppleTextSize",
)


def input_context(platform, device, env):
    """Capture effective inputs for the installed scenario without starting it."""
    def output(*args):
        return subprocess.check_output(args, env=env, stderr=subprocess.PIPE, timeout=20)

    def preferences(settings):
        return {key: settings.get(key) for key in PREFERENCES}

    try:
        if env.get("XCODE_XCCONFIG_FILE") or env.get("BASH_ENV"):
            return None  # External files may source other untracked configuration.
        if any(key.startswith(("DYLD_", "TEST_RUNNER_")) or
               (platform in IOS and key.startswith("SIMCTL_CHILD_")) for key in env):
            return None  # Arbitrary injection is outside the supported reuse context.
        settings = {
            "os": output("sw_vers", "-buildVersion").decode().strip(),
            "architecture": output("uname", "-m").decode().strip(),
            "xcode": output("xcodebuild", "-version").decode().strip(),
            "developer": output("xcrun", "--find", "xcodebuild").decode().strip(),
            "overrides": {key: env[key] for key in ("SDKROOT", "TOOLCHAINS") if key in env},
        }
        commands = ("bash", "git", "jq", "python3", "xcrun", "xcodebuild")
        settings["tools"] = {}
        for command in commands:
            binary = Path(shutil.which(command, path=env.get("PATH"))).resolve(strict=True)
            settings["tools"][command] = [str(binary), digest(binary)]
        if platform == "mac":
            displays = json.loads(output("system_profiler", "SPDisplaysDataType", "-json"))
            fields = ("_name", "_spdisplays_resolution", "_spdisplays_pixels", "spdisplays_main")
            settings.update(
                preferences=preferences(plistlib.loads(output("defaults", "export", "-g", "-"))),
                displays=[{key: screen.get(key) for key in fields}
                          for gpu in displays["SPDisplaysDataType"]
                          for screen in gpu.get("spdisplays_ndrvs", [])],
                signing=sorted(line.strip() for line in
                               output("security", "find-identity", "-v", "-p", "codesigning")
                               .decode().splitlines() if '"' in line),
            )
        else:
            data = json.loads(output("xcrun", "simctl", "list", "-j"))
            runtime, entry = next((runtime, entry)
                                  for runtime, devices in data["devices"].items()
                                  for entry in devices if entry["udid"] == device)
            runtime_build = next(item["buildversion"] for item in data["runtimes"]
                                 if item["identifier"] == runtime)
            family = "iPhone" if platform == "iphone" else "iPad"
            if not entry.get("isAvailable") or not entry["deviceTypeIdentifier"].split(".")[-1].startswith(family):
                return None
            prefs = Path(entry["dataPath"]) / "Library/Preferences/.GlobalPreferences.plist"
            settings.update(
                device_type=entry["deviceTypeIdentifier"], runtime=runtime,
                runtime_build=runtime_build,
                preferences=preferences(plistlib.loads(prefs.read_bytes()) if prefs.exists() else {}),
                sdk=output("xcrun", "--sdk", "iphonesimulator", "--show-sdk-build-version").decode().strip(),
            )
        return settings
    except (OSError, ValueError, KeyError, TypeError, StopIteration, subprocess.SubprocessError):
        return None


def valid_context(platform, context):
    if not isinstance(context, dict):
        return False
    identities = ("os", "architecture", "xcode", "developer")
    if platform in IOS:
        identities += ("device_type", "runtime", "runtime_build", "sdk")
    elif not isinstance(context.get("displays"), list) or not isinstance(context.get("signing"), list):
        return False
    return (all(isinstance(context.get(key), str) and context[key].strip() for key in identities)
            and isinstance(context.get("preferences"), dict)
            and isinstance(context.get("overrides"), dict)
            and bool(context.get("tools"))
            and isinstance(context["tools"], dict))


def receipt_for(repo, parent, head, platform, *, current_context=None, device=None):
    if not parent.is_dir() or parent.is_symlink():
        return None
    for marker in sorted(parent.glob(f"native-pass-*-{platform}-*/manifests/run.json"), reverse=True):
        try:
            if not canonical_file(marker, parent):
                continue
            raw = marker.read_bytes()
            receipt = json.loads(raw)
            source, original_device = receipt["candidate"], receipt["device"]
            if (receipt["project"], receipt["platform"], receipt["status"]) != (
                    "MyRAM", platform, "passed"):
                continue
            if (platform == "mac" and original_device is not None) or (
                    platform != "mac" and (not isinstance(original_device, str) or
                    not re.fullmatch(r"[0-9A-Fa-f-]{36}", original_device))):
                continue
            if device is not None and device != original_device:
                continue
            version = receipt.get("schema_version", 1)
            if type(version) is not int or version not in (1, 2):
                continue
            if version == 1 and (source != head or "context" in receipt):
                continue  # The historical format has no execution context.
            if version == 2 and receipt.get("retention_state") != "sealed":
                continue
            if not commit(repo, source):
                continue
            changed, equivalent = installed_differences(repo, source, head, platform)
            if not equivalent:
                continue
            if version == 2:
                recorded = receipt.get("context")
                if current_context is None or not valid_context(platform, recorded):
                    continue
                if current_context(platform, original_device) != recorded:
                    continue
            key = receipt_key(source, platform, original_device)
            if not marker.parent.parent.name.startswith(key + "-"):
                continue
            name = receipt["run"]
            if not isinstance(name, str) or Path(name).name != name or name in ("", ".", ".."):
                continue
            run = parent / name
            if not run.is_dir() or run.is_symlink() or run.resolve().parent != parent.resolve():
                continue
            originals = proof_files(run, source, original_device)
            hashes = (full_proof(run) if version == 2 else
                      {str(path.relative_to(parent)): digest(path) for path in originals})
            if receipt["hashes"] != hashes:
                continue
            return dict(source_candidate=source, device=original_device, receipt=str(marker),
                        receipt_sha256=hashlib.sha256(raw).hexdigest(), run=name,
                        unchanged_input_exceptions=changed, artifact_hashes=receipt["hashes"])
        except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.CalledProcessError):
            continue
    return None


def inspect(repo, authority, target, head, current_context=None):
    if not commit(repo, target) or not commit(repo, head):
        raise ValueError("Use exact existing target and candidate commit SHAs")
    base = git(repo, "merge-base", target, head).decode().strip()
    if base != target:
        raise ValueError("Integrate the exact merge/release target before acceptance review")
    if base == head:
        raise ValueError("Candidate has no independent scope against target")
    paths = paths_between(repo, base, head)
    rows = selection(paths, WORKFLOW in paths and dependency_pin_changed(repo, base, head),
                     reviewed_impacts(repo, base, head, paths))
    if not rows:
        raise ValueError("Empty candidate scope")
    required = selected(rows)
    parent = authority / "MyRAM" / "UI-Automation"
    if authority.name != "Evidence" or not authority.is_dir() or parent.parent.is_symlink():
        raise ValueError("Canonical Evidence authority required")
    requirements = []
    for platform in PLATFORMS:
        if platform not in required:
            requirements.append(dict(platform=platform, status="not_applicable",
                                     reason="no classified installed-editor impact"))
            continue
        evidence = receipt_for(repo, parent, head, platform, current_context=current_context)
        requirements.append(dict(platform=platform, status="satisfied" if evidence else "outstanding",
                                 reason="candidate-bound installed-editor receipt",
                                 evidence=evidence))
    ready = not any(row["status"] == "outstanding" for row in rows + requirements)
    return dict(schema="myram.installed-editor-acceptance", version=POLICY_VERSION,
                repository="benjamindrong/MyRAM-iOS", target=target, base=base, candidate=head,
                verifier_blob=git(repo, "hash-object", "--no-filters", str(Path(__file__).resolve())).decode().strip(),
                selection=rows, requirements=requirements,
                status="passed" if ready else "outstanding")


def verify_platform(head, platform, parent, requested, env, current_context, plan):
    found = receipt_for(REPO, parent, head, platform, current_context=current_context, device=requested)
    if found:
        print("NATIVE_UI_VERIFIED", platform, head, "source=" + found["source_candidate"],
              found["receipt"], flush=True)
        return
    if plan:
        print("NATIVE_UI_OUTSTANDING", platform, head, flush=True)
        return
    device = simulator(platform, requested) if platform in IOS else None
    context = current_context(platform, device)
    started = datetime.now(timezone.utc).isoformat()
    reason = "no retained input-equivalent installed-editor pass"
    print("NATIVE_UI_REASON", platform, started, reason, flush=True)
    run = execute(head, platform, parent, device, env)
    ended = datetime.now(timezone.utc).isoformat()
    print("NATIVE_UI_END", platform, ended, flush=True)
    if not valid_context(platform, context) or context != input_context(platform, device, env):
        print("NATIVE_UI_NO_RECEIPT", platform, run, "execution context unavailable or changed", flush=True)
        return
    result = dict(schema_version=2, retention_state="sealed", project="MyRAM",
                  candidate=head, platform=platform, status="passed", context=context,
                  started=started, ended=ended, reason=reason, run=run.name, device=device,
                  hashes=full_proof(run))
    archive()
    key = receipt_key(head, platform, device)
    manifests = parent / (key + "-" + os.urandom(8).hex()) / "manifests"
    manifests.mkdir(parents=True, mode=0o700)
    pending = manifests / "pending"
    pending.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    pending.rename(manifests / "run.json")


def context_lookup(env):
    # Many receipts share one device. Query the relevant context only once.
    from functools import lru_cache

    @lru_cache(maxsize=None)
    def lookup(platform, device):
        return input_context(platform, device, env)

    return lookup


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--plan", action="store_true", help="Check scope and receipts without launching UI")
    modes.add_argument("--plan-push", action="store_true")
    modes.add_argument("--check-acceptance", nargs=3, metavar=("TARGET", "CANDIDATE", "EVIDENCE"))
    parser.add_argument("--base")
    parser.add_argument("--simulator")
    args = parser.parse_args()
    if args.plan_push:
        if args.base or args.simulator:
            parser.error("Push checks do not accept native selectors")
        return subprocess.run(["sh", "Scripts/pre-push"], cwd=REPO).returncode
    if args.check_acceptance:
        target, head, authority = args.check_acceptance
        if args.base or args.simulator:
            parser.error("Acceptance review takes the target, candidate and authority only")
        report = inspect(REPO, Path(authority), target, head, current_context=context_lookup(os.environ))
        print(json.dumps(report, sort_keys=True))
        return 0 if report["status"] == "passed" else 1

    if git(REPO, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Commit the exact checkout before native verification")
    head = git(REPO, "rev-parse", "HEAD").decode().strip()
    branch_base = git(REPO, "merge-base", "refs/remotes/origin/main", head).decode().strip()
    if args.base and not oid(args.base):
        parser.error("--base requires an exact commit SHA")
    base = args.base or (branch_base if branch_base != head else head + "^")
    git(REPO, "merge-base", "--is-ancestor", base, head)
    paths = paths_between(REPO, base, head)
    branch_paths = paths_between(REPO, branch_base, head)
    dependency_changed = ((WORKFLOW in paths and dependency_pin_changed(REPO, base, head)) or
                          (WORKFLOW in branch_paths and dependency_pin_changed(REPO, branch_base, head)))
    rows = selection(set(paths) | set(branch_paths), dependency_changed)
    platforms = selected(rows)
    print("NATIVE_UI_PLAN", head, platforms, flush=True)
    for row in rows:
        if row["status"] == "outstanding":
            print("NATIVE_UI_UNCLASSIFIED", row["path"], flush=True)
    if not platforms:
        return int(any(row["status"] == "outstanding" for row in rows))
    archive()
    parent = AUTHORITY / "MyRAM" / "UI-Automation"
    if parent.resolve(strict=True) != VOLUME / "Evidence/MyRAM/UI-Automation":
        raise ValueError("Wrong installed-editor evidence parent")
    env = os.environ.copy()
    env.pop("MYRAM_INSTALLED_FOCUS", None)
    current_context = context_lookup(env)
    for platform in platforms:
        requested = args.simulator if platform == "iphone" else None
        verify_platform(head, platform, parent, requested, env, current_context, args.plan)
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
