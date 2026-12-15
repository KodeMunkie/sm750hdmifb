#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Install an already validated current-kernel module; activate after logout.

Run --arm through pkexec once. Builds and desktop benchmarks are never run here.
The root-owned snapshot survives logout and retains an explicit original backup.
"""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
import time

MODULE = "sm750hdmidrm"
UNIT = "sm750-motion-reuse-logout"
REGISTRY = None  # Set from the original desktop UID before any artifact is created.
ROOT = Path("/var/lib/sm750-motion-reuse")
LOCK = Path("/run/sm750-motion-reuse.lock")


def run(*args, check=True):
    return subprocess.run(args, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=check)


def register(path, purpose, status="registered-before-creation", kind="file"):
    entry = dict(registered_at_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                 task="Implement SM750 approximate motion reuse", path=str(path),
                 type=kind, scope="recursive" if kind == "directory" else "exact",
                 purpose=purpose, lifecycle_status=status,
                 cleanup_conditions="Retain while logout service, installed candidate or rollback depends on this artifact; verify service is stopped and replacement is permanent before cleanup.")
    with REGISTRY.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.write(json.dumps(entry) + "\n")
        stream.flush()


def write_json(path, value, purpose):
    register(path, purpose)
    path.write_text(json.dumps(value, indent=2) + "\n")


def session_properties(session):
    result = run("loginctl", "show-session", session, "-p", "User", "-p", "Seat",
                 "-p", "Class", "-p", "Type", "-p", "State", "-p", "Active", check=False)
    if result.returncode:
        return None
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


def session_has_desktop(properties):
    # A closing logind session may remain for hours because background tasks
    # survive logout. It is no longer a desktop once logind marks it inactive.
    return properties is not None and not (
        properties.get("State") == "closing" and properties.get("Active") == "no")


def desktop_sessions():
    sessions = []
    for line in run("loginctl", "list-sessions", "--no-legend", "--no-pager").stdout.splitlines():
        fields = line.split()
        if fields:
            properties = session_properties(fields[0])
            if session_has_desktop(properties) and properties.get("Seat") == "seat0" and properties.get("Class") == "user":
                sessions.append(fields[0])
    return sessions


def device_path():
    devices = []
    for path in Path("/sys/bus/pci/devices").iterdir():
        try:
            if path.joinpath("vendor").read_text().strip() == "0x126f" and path.joinpath("device").read_text().strip() == "0x0750":
                devices.append(path)
        except FileNotFoundError:
            continue
    if len(devices) != 1:
        raise RuntimeError(f"Expected one SM750; found {len(devices)}")
    return devices[0]


def replace_module(source, destination):
    """Atomically preserve the installed module's compression and precedence."""
    pending = destination.with_name(destination.name + ".motion-pending")
    register(pending, "Atomic candidate replacement at the existing module path")
    if pending.exists():
        raise RuntimeError("An unfinished module replacement already exists")
    created = False
    try:
        with pending.open("xb") as stream:
            created = True
            os.chmod(pending, 0o644)
            if destination.suffix == ".zst":
                subprocess.run(["zstd", "-q", "-c", str(source)], stdout=stream, check=True)
            elif destination.suffix == ".xz":
                subprocess.run(["xz", "-c", str(source)], stdout=stream, check=True)
            elif destination.suffix == ".gz":
                subprocess.run(["gzip", "-c", str(source)], stdout=stream, check=True)
            elif destination.suffix == ".ko":
                with source.open("rb") as original:
                    shutil.copyfileobj(original, stream)
            else:
                raise RuntimeError("Unsupported module compression")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, destination)
        register(pending, "Atomic candidate replacement renamed into installed module", "moved-to-installed-module")
    finally:
        if created and pending.exists():
            pending.unlink()
            register(pending, "Unused candidate replacement removed", "removed")


def update_boot(kernel):
    run("depmod", "-a", kernel)
    run("update-initramfs", "-u", "-k", kernel)


def restore_files(stage, metadata):
    installed = Path(metadata["installed"])
    pending = installed.with_name(installed.name + ".motion-rollback")
    register(pending, "Atomic restoration of the known-good compressed module")
    if pending.exists():
        raise RuntimeError("An unfinished rollback already exists")
    with pending.open("xb") as stream, (stage / "original-module").open("rb") as original:
        os.chmod(pending, 0o644)
        shutil.copyfileobj(original, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(pending, installed)
    register(pending, "Known-good backup restored at installed module path", "moved-to-installed-module")
    update_boot(metadata["kernel"])


def status(stage, state, detail):
    write_json(stage / "status.json", dict(state=state, detail=detail,
               updated_at_utc=datetime.datetime.now(datetime.timezone.utc).isoformat()),
               "Logout activation outcome metadata")
    print(f"{state}: {detail}", flush=True)


def arm(candidate, uid, session, expected_hash):
    kernel = os.uname().release
    properties = session_properties(session)
    if not properties or properties.get("User") != str(uid) or properties.get("Seat") != "seat0" or properties.get("Class") != "user":
        raise RuntimeError("The specified desktop session is no longer present")
    if properties.get("Type") not in ("x11", "wayland"):
        raise RuntimeError("Expected a graphical desktop session")
    if hashlib.sha256(candidate.read_bytes()).hexdigest() != expected_hash:
        raise RuntimeError("Candidate hash differs from the reviewed build")
    if run("modinfo", "-F", "name", str(candidate)).stdout.strip() != MODULE:
        raise RuntimeError("Unexpected candidate module")
    if not run("modinfo", "-F", "vermagic", str(candidate)).stdout.startswith(kernel + " "):
        raise RuntimeError("Candidate is not built for the running kernel")
    supported = set(run("modinfo", "-F", "parm", str(candidate)).stdout.splitlines())
    supported = {line.split(":", 1)[0] for line in supported}
    if "motion_reuse" not in supported:
        raise RuntimeError("Candidate lacks motion reuse")
    device = device_path()
    if device.joinpath("driver").resolve().name != MODULE:
        raise RuntimeError("SM750 is not bound to the expected driver")
    if run("systemctl", "is-active", "--quiet", UNIT + ".service", check=False).returncode == 0:
        raise RuntimeError("A logout activation is already armed")
    installed = Path(run("modinfo", "-k", kernel, "-n", MODULE).stdout.strip())
    if not installed.is_file() or not installed.resolve().is_relative_to(Path("/lib/modules", kernel).resolve()):
        raise RuntimeError("Cannot identify the installed current-kernel module")
    loaded_version = Path("/sys/module", MODULE, "srcversion").read_text().strip()
    if run("modinfo", "-F", "srcversion", str(installed)).stdout.strip() != loaded_version:
        raise RuntimeError("Installed module differs from the working loaded driver; a verified rollback is required")
    parameters = []
    for parameter in sorted(Path("/sys/module", MODULE, "parameters").iterdir()):
        value = parameter.read_text().strip()
        if parameter.name not in supported:
            raise RuntimeError("Candidate does not preserve loaded parameter " + parameter.name)
        if value != "(null)" and parameter.name != "motion_reuse":
            parameters.append(parameter.name + "=" + value)
    register(ROOT, "Root-owned deployment snapshots and known-good rollback modules", kind="directory")
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if ROOT.stat().st_uid != 0 or ROOT.stat().st_mode & 0o022:
        raise RuntimeError("Deployment root must be root-owned and not writable by other users")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    stage = ROOT / stamp
    register(stage, "Candidate, installer snapshot and rollback backup for one logout activation", kind="directory")
    stage.mkdir(mode=0o700)
    for source, name in ((candidate, "candidate.ko"), (installed, "original-module"), (Path(__file__), "installer.py")):
        destination = stage / name
        register(destination, "Root-owned " + name + " required by pending logout activation and rollback")
        shutil.copy2(source, destination)
        os.chmod(destination, 0o600)
    if hashlib.sha256(stage.joinpath("candidate.ko").read_bytes()).hexdigest() != expected_hash:
        raise RuntimeError("Candidate changed during staging")
    metadata = dict(kernel=kernel, installed=str(installed), session=session, uid=uid,
                    parameters=parameters, candidate_sha256=expected_hash,
                    device=device.name, original_srcversion=loaded_version, candidate_srcversion=run("modinfo", "-F", "srcversion", str(stage / "candidate.ko")).stdout.strip())
    write_json(stage / "metadata.json", metadata, "Non-secret activation parameters, kernel and candidate identity")
    try:
        replace_module(stage / "candidate.ko", installed)
        update_boot(kernel)
        status(stage, "armed", "Waiting for the original desktop session to end; current display untouched")
        run("systemd-run", "--unit=" + UNIT, "--collect", "--no-block", "--property=Type=oneshot",
            "--property=TimeoutStartSec=infinity", sys.executable, str(stage / "installer.py"), "--activate", str(stage))
    except Exception:
        restore_files(stage, metadata)
        status(stage, "installation-failed", "Original installed module restored; current display untouched")
        raise
    print("Activation snapshot:", stage)
    print("Log out when convenient, then wait for the login screen to return.")


def unload(device):
    driver = device / "driver"
    if driver.is_symlink():
        if driver.resolve().name != MODULE:
            raise RuntimeError("SM750 driver changed unexpectedly")
        driver.joinpath("unbind").write_text(device.name + "\n")
    run("modprobe", "-r", MODULE)


def verify_candidate(metadata, device):
    if device.joinpath("driver").resolve().name != MODULE:
        raise RuntimeError("Candidate did not bind to the SM750")
    if Path("/sys/module", MODULE, "srcversion").read_text().strip() != metadata["candidate_srcversion"]:
        raise RuntimeError("Loaded module is not the staged candidate")
    if Path("/sys/module", MODULE, "parameters/motion_reuse").read_text().strip() != "Y":
        raise RuntimeError("Motion reuse is not enabled")
    for _ in range(100):
        counters = dict(item.split("=", 1) for item in device.joinpath("motion_stats").read_text().split())
        if counters.get("failed") == "1" or counters.get("blocked") == "1":
            raise RuntimeError("Offscreen engine correctness check failed")
        if counters.get("tested") == "1":
            return
        time.sleep(0.1)
    raise RuntimeError("The greeter did not complete the offscreen engine check")


def activate(stage):
    metadata = json.loads(stage.joinpath("metadata.json").read_text())
    if os.uname().release != metadata["kernel"]:
        raise RuntimeError("Kernel changed; refusing activation")
    while session_has_desktop(session_properties(metadata["session"])):
        time.sleep(2)
    if desktop_sessions():
        status(stage, "deferred", "A replacement desktop session is present; leaving it untouched")
        return
    manager_state = run("systemctl", "show", "--property=SystemState", "--value").stdout.strip()
    if manager_state not in ("running", "degraded"):
        status(stage, "deferred", "System is not running normally; refusing display reload during shutdown/startup")
        return
    device = device_path()
    if device.name != metadata["device"]:
        raise RuntimeError("SM750 PCI address changed")
    status(stage, "activating", "Original desktop has ended; reloading at the greeter")
    run("systemctl", "stop", "display-manager.service")
    try:
        unload(device)
        # modprobe -r also drops unused helper modules; insmod does not load them.
        depends = run("modinfo", "-F", "depends", str(stage / "candidate.ko")).stdout.strip()
        if depends:
            run("modprobe", "-a", *depends.split(","))
        run("insmod", str(stage / "candidate.ko"), *metadata["parameters"], "motion_reuse=Y")
        run("udevadm", "settle", "--timeout=10")
        run("systemctl", "start", "display-manager.service")
        verify_candidate(metadata, device)
        status(stage, "active", "Candidate bound and offscreen BitBLT check passed; login is ready")
    except Exception as error:
        if desktop_sessions():
            status(stage, "needs-review", "A new desktop session started; refusing to interrupt it for rollback: " + str(error))
            raise
        run("systemctl", "stop", "display-manager.service")
        try:
            try:
                unload(device)
            except subprocess.CalledProcessError:
                loaded = Path("/sys/module", MODULE, "srcversion")
                if not loaded.exists() or loaded.read_text().strip() != metadata["original_srcversion"]:
                    raise
            restore_files(stage, metadata)
            if not Path("/sys/module", MODULE).exists():
                run("modprobe", MODULE, *metadata["parameters"])
            if not device.joinpath("driver").is_symlink():
                Path("/sys/bus/pci/drivers", MODULE, "bind").write_text(device.name + "\n")
            status(stage, "rolled-back", "Known-good module restored: " + str(error))
        finally:
            # Also return the greeter when rollback itself encounters an error.
            run("systemctl", "start", "display-manager.service", check=False)
        raise


def rearm_preflight(stage, uid, session, logged_out=False):
    metadata = json.loads(stage.joinpath("metadata.json").read_text())
    if json.loads(stage.joinpath("status.json").read_text())["state"] not in ("armed", "deferred"):
        raise RuntimeError("Only a waiting activation can be rearmed")
    properties = session_properties(session)
    if (metadata["kernel"] != os.uname().release or metadata["uid"] != uid or
            (not logged_out and not session_has_desktop(properties)) or
            (properties is not None and (properties.get("User") != str(uid) or
             properties.get("Seat") != "seat0" or properties.get("Class") != "user" or
             properties.get("Type") not in ("x11", "wayland")))):
        raise RuntimeError("Rearm requires the same kernel/user and the current graphical session")
    if logged_out and desktop_sessions():
        raise RuntimeError("A desktop is still present; refusing immediate activation")
    if Path("/sys/module", MODULE, "srcversion").read_text().strip() != metadata["original_srcversion"]:
        raise RuntimeError("The loaded driver changed; refusing to replace pending activation")
    if run("modinfo", "-F", "srcversion", metadata["installed"]).stdout.strip() != metadata["candidate_srcversion"]:
        raise RuntimeError("Installed module is not the previously validated candidate")
    if hashlib.sha256(stage.joinpath("candidate.ko").read_bytes()).hexdigest() != metadata["candidate_sha256"]:
        raise RuntimeError("Staged candidate changed")
    for name in ("candidate.ko", "original-module", "metadata.json"):
        path = stage / name
        if path.is_symlink() or not path.is_file() or path.stat().st_uid != 0 or path.stat().st_mode & 0o022:
            raise RuntimeError("Rearm requires the immutable root-owned candidate and original backup")
    return metadata


def stop_waiting_worker(stage):
    state = run("systemctl", "show", UNIT + ".service", "--property=ActiveState", "--value").stdout.strip()
    if state in ("active", "activating"):
        command = run("systemctl", "show", UNIT + ".service", "--property=ExecStart", "--value").stdout
        if str(stage) not in command:
            raise RuntimeError("A different activation worker is pending")
        # Only the waiting installer is stopped; display-manager stays running.
        run("systemctl", "stop", UNIT + ".service")
    run("systemctl", "reset-failed", UNIT + ".service", check=False)


def rearm(old_stage, uid, session, logged_out=False):
    metadata = rearm_preflight(old_stage, uid, session, logged_out)
    stage = ROOT / datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    register(stage, "Updated logout detector snapshot retaining the previously verified original backup", kind="directory")
    stage.mkdir(mode=0o700)
    for source, name in ((old_stage / "candidate.ko", "candidate.ko"),
                         (old_stage / "original-module", "original-module"),
                         (Path(__file__), "installer.py")):
        destination = stage / name
        register(destination, "Root-owned " + name + " for corrected logout activation")
        shutil.copy2(source, destination)
        os.chmod(destination, 0o600)
    # Preserve current values, including any intentional runtime batch changes.
    supported = {line.split(":", 1)[0] for line in run("modinfo", "-F", "parm", str(stage / "candidate.ko")).stdout.splitlines()}
    parameters = []
    for parameter in sorted(Path("/sys/module", MODULE, "parameters").iterdir()):
        value = parameter.read_text().strip()
        if parameter.name not in supported:
            raise RuntimeError("Candidate does not preserve loaded parameter " + parameter.name)
        if value != "(null)" and parameter.name != "motion_reuse":
            parameters.append(parameter.name + "=" + value)
    metadata.update(session=session, parameters=parameters, rearmed_from=str(old_stage))
    write_json(stage / "metadata.json", metadata, "Current desktop identity and preserved original rollback identity")
    status(old_stage, "superseded", "Closing-session detection corrected; replacement snapshot: " + str(stage))
    status(stage, "armed", "Waiting for logout of the current desktop; background closing sessions are ignored")
    run("systemd-run", "--unit=" + UNIT, "--collect", "--no-block", "--property=Type=oneshot",
        "--property=TimeoutStartSec=infinity", sys.executable, str(stage / "installer.py"), "--activate", str(stage))
    print("Activation snapshot:", stage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--arm", type=Path, metavar="VALIDATED_CANDIDATE")
    group.add_argument("--rearm", type=Path, metavar="EXISTING_ROOT_OWNED_SNAPSHOT")
    group.add_argument("--activate", type=Path, metavar="ROOT_OWNED_SNAPSHOT")
    parser.add_argument("--uid", type=int)
    parser.add_argument("--session")
    parser.add_argument("--sha256")
    parser.add_argument("--logged-out", action="store_true",
                        help="With --rearm, require no active desktop and use the current logout window")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("Run --arm through pkexec or sudo; the activation worker is root-owned")
    if args.logged_out and not args.rearm:
        parser.error("--logged-out requires --rearm")
    if args.arm or args.rearm:
        if args.uid is None or args.uid <= 0 or not args.session or (args.arm and not args.sha256):
            parser.error("--arm/--rearm requires a desktop --uid and --session; --arm also requires --sha256")
        caller = os.environ.get("PKEXEC_UID", os.environ.get("SUDO_UID"))
        if caller is not None and int(caller) != args.uid:
            parser.error("Desktop UID must match the original invoking user")
        uid = args.uid
    else:
        stage = args.activate.resolve()
        if not stage.is_relative_to(ROOT) or stage.stat().st_uid != 0:
            parser.error("Activation requires a root-owned deployment snapshot")
        uid = int(json.loads(stage.joinpath("metadata.json").read_text())["uid"])
    global REGISTRY
    REGISTRY = Path(pwd.getpwuid(uid).pw_dir) / ".local/state/codex-temp-registry.jsonl"
    if not REGISTRY.is_file():
        parser.error("The original user's persistent temporary-artifact registry must exist")
    if args.rearm:
        stage = args.rearm.resolve()
        if not stage.is_relative_to(ROOT) or stage.stat().st_uid != 0 or stage.stat().st_mode & 0o022:
            parser.error("Rearm requires an existing root-owned deployment snapshot")
        rearm_preflight(stage, args.uid, args.session, args.logged_out)
        stop_waiting_worker(stage)
    register(LOCK, "Serialize logout installer and activation workers")
    with LOCK.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if args.arm or args.rearm else 0))
        if args.arm:
            arm(args.arm.resolve(), args.uid, args.session, args.sha256)
        elif args.rearm:
            rearm(stage, args.uid, args.session, args.logged_out)
        else:
            activate(stage)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        print(error.stderr or str(error), file=sys.stderr)
        raise SystemExit(error.returncode)
