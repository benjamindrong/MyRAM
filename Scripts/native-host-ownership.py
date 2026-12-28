#!/usr/bin/env python3
"""Own a disposable desktop or read-only emulator verification lifecycle."""
import argparse
import datetime
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid

EVIDENCE = Path("/Users/Shared/Dev/Evidence")
VOLUME = Path("/Volumes/DevArchive")
SCRATCH = Path("/private/tmp")
ARCHIVE_UUID = "0A0B33E2-61C1-4767-8FA3-9124DF44B70B"


def command(*args, check=True):
    return subprocess.run(args, check=check, capture_output=True, text=True, timeout=30)


def save(path, data):
    temporary = path.with_suffix(".pending")
    with temporary.open("w") as stream:
        json.dump(data, stream, indent=2, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def processes():
    rows = command("ps", "-axo", "pid=,pgid=,lstart=,command=").stdout
    return [dict(pid=int(pid), pgid=int(group), started=started, command=cmd.lstrip())
            for pid, group, started, cmd in re.findall(
                r"(?m)^\s*(\d+)\s+(\d+)\s+(\w{3} \w{3} +\d+ \d+:\d+:\d+ \d{4}) (.*)$", rows)]


def live_files(path):
    output = command("lsof", "-nP", "+D", str(path), check=False).stdout.splitlines()[1:]
    return [line for line in output if len(line.split()) > 4 and line.split()[3] != "cwd"]


def reconcile(run, args):
    ledger = run / "manifests/host-ownership.json"
    owner = json.loads(ledger.read_bytes())
    if owner["cleanup"] == "verified":
        return
    token = str(uuid.UUID(owner["token"]))
    work = SCRATCH / (args.working_prefix + token)
    if owner["work"] != str(work) or (work.exists() and work.resolve() != work):
        raise ValueError("Scratch directory no longer matches recorded ownership")
    if not work.exists():
        owner.update(cleanup="verified", outcome="disposable workspace already absent")
        save(ledger, owner)
        return
    marker = work / ".verification-owner"
    if marker.is_symlink() or marker.read_text() != token:
        raise ValueError("Scratch directory no longer has its registered owner token")
    group = owner.get("process_group")
    leader_start = owner.get("worker_started")
    launcher = work / args.launcher if args.launcher else None

    def owned_processes():
        current = processes()
        members = [p for p in current if p["pgid"] == group]
        leaders = [p for p in members if p["pid"] == group]
        if leaders and leaders[0]["started"] != leader_start:
            members = []  # The original process group identifier was recycled.
        elif not leaders and members and not any(str(work) in p["command"] for p in members):
            raise RuntimeError("Could not attribute remaining process-group members to the interrupted run")
        detached = [p for p in current if launcher is not None and
                    (p["command"].startswith(str(launcher)+" ") or p["command"]==str(launcher))
                    and token in p["command"] and p not in members]
        return members, detached

    for sig in (signal.SIGTERM, signal.SIGKILL):
        members, detached = owned_processes()
        if not members and not detached:
            break
        if members:
            try:
                os.killpg(group, sig)
            except ProcessLookupError:
                pass
        for process in detached:
            try:
                os.kill(process["pid"], sig)
            except ProcessLookupError:
                pass
        for _ in range(30):
            time.sleep(.2)
            if not any(owned_processes()):
                break
    if any(owned_processes()) or live_files(work):
        raise RuntimeError(f"Owned work is still in use: {work}")
    (run / "raw").mkdir(exist_ok=True)
    for name in ("launch.stdout", "launch.stderr"):
        source = work / name
        destination = run / "raw" / name
        if source.is_file() and not source.is_symlink() and not destination.exists():
            shutil.copyfile(source, destination)
    if work.exists():
        if args.retire_worktree is not None:
            subprocess.run([sys.executable, str(args.retire_worktree), str(work),
                            str(run), owner["candidate"]], check=True)
        elif (work / "source/.git").is_file():
            raise ValueError("A linked worktree requires verified Git retirement")
        shutil.rmtree(work)
    if work.exists():
        raise RuntimeError("Scratch directory was not removed")
    owner.update(cleanup="verified", outcome="recovered-interruption")
    save(ledger, owner)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", required=True)
    parser.add_argument("--run-prefix", required=True)
    parser.add_argument("--working-prefix", required=True)
    parser.add_argument("--lock", required=True)
    parser.add_argument("--launcher")
    parser.add_argument("--bundle")
    parser.add_argument("--deferred-raw", action="store_true")
    parser.add_argument("--recover-only", action="store_true")
    parser.add_argument("--retire-worktree", type=Path)
    parser.add_argument("worker")
    args = parser.parse_args()
    disk = plistlib.loads(command("diskutil", "info", "-plist", str(VOLUME)).stdout.encode())
    parent = EVIDENCE / args.evidence
    if (disk["VolumeUUID"] != ARCHIVE_UUID or disk["MountPoint"] != str(VOLUME)
            or disk["Internal"] or not disk["Writable"]
            or parent.resolve(strict=True) != VOLUME / "Evidence" / args.evidence):
        raise ValueError("Canonical external evidence volume is unavailable")
    lock_path = SCRATCH / f"native-ui-host-{args.lock}.lock"
    with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for directory in sorted(parent.glob(args.run_prefix + "*")):
            if (directory / "manifests/host-ownership.json").is_file():
                reconcile(directory, args)
        if args.recover_only:
            return 0
        repo = Path(command("git", "rev-parse", "--show-toplevel").stdout.strip())
        candidate = command("git", "rev-parse", "HEAD").stdout.strip()
        if command("git", "status", "--porcelain", "--untracked-files=all").stdout:
            raise ValueError("Expected a clean exact candidate checkout")
        token = str(uuid.uuid4())
        timestamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        run = parent / (args.run_prefix + timestamp + "-" + token[:8])
        run.mkdir(mode=0o700)
        if not args.deferred_raw:
            (run / "raw").mkdir()
        (run / "manifests").mkdir()
        work = SCRATCH / (args.working_prefix + token)
        ledger = run / "manifests/host-ownership.json"
        owner = dict(token=token, candidate=candidate, work=str(work), cleanup="pending",
                     preexisting_scratch="absent", expected_bundle=args.bundle.replace("{scope}", "e"+token[:8]) if args.bundle else None,
                     launcher=args.launcher, scope=args.lock)
        save(ledger, owner)
        work.mkdir(mode=0o700)
        (work / ".verification-owner").write_text(token)
        (run / "manifests/disposable-path.txt").write_text(str(work)+"\n")
        env = dict(os.environ, NATIVE_UI_RUN=str(run), NATIVE_UI_WORK=str(work), NATIVE_UI_OWNER=token)
        # The worker cannot mutate any platform state until the durable group record exists.
        read_fd, write_fd = os.pipe()
        worker = None
        try:
            env["NATIVE_UI_START_FD"] = str(read_fd)
            worker = subprocess.Popen(["/bin/bash", args.worker], cwd=repo,
                                      env=env, start_new_session=True,
                                      pass_fds=(read_fd, lock.fileno()))
            group = [p for p in processes() if p["pid"] == worker.pid and p["pgid"] == worker.pid]
            if len(group) != 1:
                raise RuntimeError("Could not establish exact worker process-group ownership")
            owner.update(process_group=worker.pid, worker_started=group[0]["started"])
            save(ledger, owner)
            print(run, flush=True)
            os.write(write_fd, b"start\n")
        finally:
            os.close(read_fd)
            os.close(write_fd)
        try:
            status = worker.wait()
        except KeyboardInterrupt:
            reconcile(run, args)
            worker.wait()
            raise
        if not work.exists() and any((run / "manifests" / name).is_file() for name in ("cleanup.txt", "cleanup.log")):
            owner.update(cleanup="verified", outcome="passed" if status == 0 else "failed")
            save(ledger, owner)
        else:
            reconcile(run, args)
        return status


if __name__ == "__main__":
    def interrupt(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    try:
        sys.exit(main())
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
