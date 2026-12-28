#!/usr/bin/env python3
"""Serialize installed verification and reconcile exact recoverable simulator owners."""
import argparse
from contextlib import contextmanager
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
from typing import NamedTuple
import uuid

EVIDENCE = Path("/Users/Shared/Dev/Evidence")
SCRATCH = Path("/private/tmp")
VOLUME = Path("/Volumes/DevArchive")
ARCHIVE_UUID = "0A0B33E2-61C1-4767-8FA3-9124DF44B70B"


def command(*argv, check=True, timeout=180):
    return subprocess.run(argv, check=check, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=timeout)


def sim(*argv, **options):
    return command("xcrun", "simctl", *argv, **options)


def state(device, family):
    inventory = json.loads(sim("list", "devices", "available", "-j").stdout)
    devices = [item for batch in inventory["devices"].values() for item in batch
               if item["udid"] == device and re.search(family, item["deviceTypeIdentifier"])]
    if len(devices) != 1 or devices[0]["state"] not in {"Shutdown", "Booted"}:
        raise ValueError("Expected one accessible simulator in a stable state")
    return devices[0]


def owned_container(device, bundle):
    result = sim("get_app_container", device, bundle, "app", check=False)
    if result.returncode == 0:
        return Path(result.stdout.decode().strip())
    if b"NSPOSIXErrorDomain, code=2" in result.stdout:
        return None
    raise RuntimeError(result.stdout.decode(errors="replace"))


def save(path, data):
    temp = path.with_suffix(f".{uuid.uuid4()}.pending")
    with temp.open("x") as stream:
        json.dump(data, stream, sort_keys=True, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(path)


def sha(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compose_identity(app, profile):
    return {item: sha(app / item) for item in profile.identity}


def identity(app, files):
    return "".join(f"{sha(app / item)}  {item}\n" for item in files)


def active_users(work):
    # The workspace is private to this uid. Query live descriptors instead of
    # walking every cached source or SDK file in the disposable build tree.
    inventory = command("lsof", "-nP", "-a", "-u", str(os.getuid()), "-Fpfn")
    prefixes = (str(work), str(work).removeprefix("/private"))
    fd = ""
    active = []
    for line in inventory.stdout.decode(errors="replace").splitlines():
        if line.startswith("f"):
            fd = line[1:]
        elif line.startswith("n") and fd != "cwd":
            path = line[1:]
            if any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes):
                active.append(path)
    return active


def seal(project, run, owner, result, detail):
    artifacts = []
    for path in sorted([*(run / "raw").iterdir(), run / "manifests/ownership.json"]):
        name = path.relative_to(run).as_posix()
        digest = sha(path)
        artifacts.append(dict(artifact_id=name, artifact_kind="file", path=name,
                              retention_class="canonical", disposition="retained", sha256=digest,
                              logical_content_sha256=digest, size_bytes=path.stat().st_size,
                              supports=["installed-simulator-ui"]))
    index = "".join(f"{item['sha256']}  {item['path']}\n" for item in artifacts).encode()
    (run / "manifests/SHA256SUMS").write_bytes(index)
    manifest = dict(schema=f"{project.lower()}.installed-simulator-ui.v1", retention_state="sealed",
                    candidate_sha=owner["candidate"], simulator=owner["device"], result=result,
                    detail=detail, cleanup=owner["cleanup"], integrity_index_sha256=hashlib.sha256(index).hexdigest(),
                    artifacts=artifacts, retention_summary=dict(
                        canonical_artifacts=len(artifacts),
                        canonical_bytes=sum(item["size_bytes"] for item in artifacts),
                        supporting_artifacts_purged=0, supporting_bytes_purged=0,
                        deduplicated_artifacts=0, deduplicated_bytes=0,
                        archived_bytes_before=0, archived_bytes_after=0,
                        ephemeral_bytes_deleted="not measured"))
    save(run / "manifests/run.json", manifest)
    for item in artifacts:
        if sha(run / item["path"]) != item["sha256"]:
            raise RuntimeError("Sealed artifact failed integrity verification")


class Profile(NamedTuple):
    evidence: str
    run_prefix: str
    working_prefix: str
    bundle_prefix: str
    identity: tuple
    family: str = "iPhone|iPad"
    compose: bool = False


def compose_profile(name, domain="com.northsignalstudio"):
    slug = name.lower()
    return Profile("Runline/PR-19" if name == "Runline" else name + "/UI-Automation",
                   f"installed-{slug}-", slug + "-installed-", f"{domain}.{slug}.simverify.",
                   (name + "Verification", "Info.plist"), compose=True)


PROFILES = {
    "Runline": compose_profile("Runline"),
    "Lifeline": compose_profile("Lifeline"),
    "Timerline": compose_profile("Timerline", "com.benjamindrong"),
    "Farmline": compose_profile("Farmline"),
    "MyRAM": Profile("MyRAM/UI-Automation", "installed-editor-", "myram-installed-",
                     "com.northsignalstudio.myram.automated.verification.s",
                     ("Info.plist", "MyRAM", "PlugIns/MyRAMTests.xctest/MyRAMTests")),
    "Crossmark": Profile("Crossmark/UI-Automation", "installed-action-", "crossmark-installed-",
                         "com.northsignalstudio.crossmark.ownedverify.",
                         ("Info.plist", "Crossmark", "PlugIns/CrossmarkTests.xctest/CrossmarkTests"),
                         family="iPhone"),
}


def retire_myram(work, directory, candidate):
    helper = Path(__file__).with_name("retire-verification-worktree.py")
    subprocess.run([sys.executable, "-B", str(helper), str(work), str(directory), candidate], check=True)


def remove_installation(device, owner, profile, expected, ledger):
    bundle = owner["bundle"]
    installed = owned_container(device, bundle)
    if installed is None:
        return
    if installed.is_dir():
        actual = (compose_identity(installed, profile)
                  if profile.compose else identity(installed, profile.identity))
        if actual != expected:
            raise ValueError("Installed executable differs from the recorded build")
        # Preserve proof before uninstall. A crash can leave only the simulator's
        # registration for this exact, now-deleted container.
        owner["verified_installation"] = str(installed)
        save(ledger, owner)
    elif (str(installed) != owner.get("verified_installation")
          or os.path.lexists(installed.parent)):
        raise ValueError("Cannot attribute the missing installation to this run")
    sim("uninstall", device, bundle)
    if owned_container(device, bundle) is not None:
        raise RuntimeError("Disposable installation is still present")


def confirm_cold_absence(device, owner, ledger):
    # CoreSimulator can restore a deleted app's registration on the next boot.
    # Never cycle a simulator that was booted before this run.
    for attempt in range(2):
        sim("boot", device)
        try:
            sim("bootstatus", device, "-b")
            path = owned_container(device, owner["bundle"])
            if path is None:
                owner["cold_absence_verified"] = True
                save(ledger, owner)
                return
            if (attempt or str(path) != owner.get("verified_installation")
                    or os.path.lexists(path.parent)):
                raise RuntimeError("Unresolved installation after simulator restart")
            sim("uninstall", device, owner["bundle"])
            if owned_container(device, owner["bundle"]) is not None:
                raise RuntimeError("Stale registration remains after uninstall")
        finally:
            sim("shutdown", device)


def reconcile(directory, project, device, outcome="recovered-interruption"):
    profile = PROFILES[project]
    ledger = directory / "manifests/ownership.json"
    owner = json.loads(ledger.read_bytes())
    if owner["device"] != device or owner["cleanup"] != "pending":
        raise ValueError(f"Unexpected owner state in {ledger}")
    token = str(uuid.UUID(owner["token"]))
    if profile.compose:
        token = token.upper()
    suffix = token.lower().replace("-", "") if profile.compose else token[:8]
    if (owner["token"] != token or not directory.name.endswith("-" + token[:8])
            or owner["bundle"] != profile.bundle_prefix + suffix
            or not re.fullmatch("[a-f0-9]{40}", owner["candidate"])):
        raise ValueError(f"Invalid recorded ownership of {directory}")
    work = SCRATCH / (profile.working_prefix + token)
    if str(work) != owner["work"] or work.is_symlink() or (work.exists() and not work.is_dir()):
        raise ValueError(f"Invalid scratch ownership for {directory}")
    if work.exists():
        marker = work / (f".{project.lower()}-simulator-owner" if profile.compose else ".verification-owner")
        if marker.is_symlink() or marker.read_text() != token:
            raise ValueError(f"Missing exact scratch owner for {directory}")
        if active_users(work):
            raise RuntimeError(f"Owned files are still in use: {work}")

    current = state(device, profile.family)["state"]
    if profile.compose:
        if not isinstance(owner["booted_by_run"], bool):
            raise ValueError("Invalid boot ownership")
        expected = owner.get("installed_identity")
        if "installed_identity" in owner and (not isinstance(expected, dict)
                                              or set(expected) != set(profile.identity)):
            raise ValueError("Invalid recorded build identity")
        initial = owner.get("initial_state", "Shutdown" if owner["booted_by_run"] else
                            ("Booted" if expected is not None else current))
        boot_intent = owner["booted_by_run"]
    else:
        if owner["identity_files"] != list(profile.identity):
            raise ValueError("Invalid identity file list")
        initial = owner["initial_state"]
        path = directory / "manifests/build-identity.sha256"
        if path.is_symlink():
            raise ValueError("Invalid identity path")
        expected = path.read_text() if path.exists() else None
        if expected is None and (directory / "manifests/installed-identity.sha256").exists():
            raise ValueError("Missing recorded build identity")
        boot_intent = (directory / "manifests/boot-intent").is_file()
    if initial not in {"Booted", "Shutdown"} or (initial == "Shutdown" and
            (current == "Booted" or expected is not None) and not boot_intent):
        raise ValueError("Cannot establish ownership of simulator boot")
    if current == "Shutdown" and initial == "Booted":
        raise RuntimeError("Previously booted simulator is unavailable")
    if expected is not None and current == "Shutdown":
        sim("boot", device)
        current = "Booted"
    try:
        if expected is not None:
            sim("bootstatus", device, "-b")
            remove_installation(device, owner, profile, expected, ledger)
    finally:
        if initial == "Shutdown" and current == "Booted":
            sim("shutdown", device)
    if expected is not None and initial == "Shutdown":
        confirm_cold_absence(device, owner, ledger)
    if work.exists():
        if project == "MyRAM":
            retire_myram(work, directory, owner["candidate"])
        elif (work / "source/.git").is_file():
            raise ValueError("A linked worktree requires verified Git retirement")
        shutil.rmtree(work)
    if work.exists() or state(device, profile.family)["state"] != initial:
        raise RuntimeError("Simulator or scratch cleanup is incomplete")
    owner.update(cleanup="verified", outcome=outcome)
    save(ledger, owner)
    return owner


@contextmanager
def admission(device):
    device = str(uuid.UUID(device)).upper()
    disk = plistlib.loads(command("diskutil", "info", "-plist", str(VOLUME)).stdout)
    if (disk["VolumeUUID"] != ARCHIVE_UUID or disk["MountPoint"] != str(VOLUME)
            or disk["Internal"] or not disk["Writable"]):
        raise ValueError("Canonical external evidence volume is unavailable")
    with os.fdopen(os.open(SCRATCH / f"native-ui-simulator-{device}.lock",
                           os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for project, profile in PROFILES.items():
            parent = EVIDENCE / profile.evidence
            if parent.resolve(strict=True) != VOLUME / "Evidence" / profile.evidence:
                raise ValueError("Evidence path escaped the canonical root")
            # iterdir propagates enumeration errors. Older pre-ledger runs and
            # archived ZIPs are not owners and must never be rewritten.
            for directory in sorted(parent.iterdir()):
                if not directory.name.startswith(profile.run_prefix):
                    continue
                if directory.is_symlink():
                    raise ValueError(f"Redirected ownership directory: {directory}")
                if not directory.is_dir():
                    continue
                manifests = directory / "manifests"
                ledger = manifests / "ownership.json"
                if manifests.is_symlink() or ledger.is_symlink():
                    raise ValueError(f"Redirected ownership ledger: {ledger}")
                try:
                    owner = json.loads(ledger.read_bytes())
                except FileNotFoundError:
                    scratch_record = manifests / "disposable-path.txt"
                    if (profile.compose or (scratch_record.is_file() and
                            scratch_record.read_text().startswith(str(SCRATCH / profile.working_prefix)))):
                        raise ValueError(f"Missing ownership ledger: {ledger}")
                    continue
                if str(uuid.UUID(owner["device"])).upper() != device:
                    continue
                if owner["cleanup"] == "verified":
                    if os.path.lexists(owner["work"]):
                        raise RuntimeError(f"Verified work path still exists: {ledger}")
                    continue
                if (manifests / "run.json").exists():
                    raise ValueError(f"Unverified sealed ownership: {ledger}")
                owner = reconcile(directory, project, device)
                if json.loads(ledger.read_bytes()) != owner or owner["cleanup"] != "verified":
                    raise RuntimeError(f"Cleanup was not persisted: {ledger}")
                if profile.compose:
                    seal(project, directory, owner, "INTERRUPTED", "Recovered by a later invocation")
                print(f"Recovered {project}: {directory}", flush=True)
        yield lock


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True, choices=[k for k, v in PROFILES.items() if not v.compose])
    parser.add_argument("--recover-only", action="store_true")
    parser.add_argument("runner")
    parser.add_argument("device")
    args = parser.parse_args()
    profile = PROFILES[args.project]
    device = str(uuid.UUID(args.device)).upper()
    parent = EVIDENCE / profile.evidence
    with admission(device) as lock:
        if args.recover_only:
            return 0
        repo = Path(command("git", "rev-parse", "--show-toplevel").stdout.decode().strip())
        candidate = command("git", "rev-parse", "HEAD").stdout.decode().strip()
        if command("git", "status", "--porcelain", "--untracked-files=all").stdout:
            raise ValueError("Expected a clean exact-candidate source checkout")
        token = str(uuid.uuid4())
        timestamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        initial = state(device, profile.family)
        directory = parent / (profile.run_prefix + timestamp + "-" + token[:8])
        directory.mkdir(mode=0o700)
        (directory / "raw").mkdir()
        (directory / "manifests").mkdir()
        work = SCRATCH / (profile.working_prefix + token)
        owner = dict(token=token, device=device, bundle=profile.bundle_prefix+token[:8], work=str(work),
                     candidate=candidate, initial_state=initial["state"], identity_files=profile.identity,
                     cleanup="pending")
        ledger = directory / "manifests/ownership.json"
        save(ledger, owner)
        work.mkdir(mode=0o700)
        (work / ".verification-owner").write_text(token)
        save(directory / "raw/device-initial.json", initial)
        env = dict(os.environ, NATIVE_UI_RUN=str(directory), NATIVE_UI_WORK=str(work),
                   NATIVE_UI_OWNER=token, NATIVE_UI_BUNDLE=owner["bundle"])
        print(directory, flush=True)
        result = subprocess.run(["/bin/bash", args.runner, device], cwd=repo, env=env,
                                pass_fds=(lock.fileno(),))
        owner = reconcile(directory, args.project, device, "passed" if result.returncode == 0 else "failed")
        save(directory / "raw/cleanup.json", owner)
        return result.returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
