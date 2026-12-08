#!/usr/bin/python3
"""Deploy only to the explicitly provisioned recovery filesystem."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from uuid import UUID


LABEL = "AOS_RECOVERY"
PAYLOAD = Path("/usr/lib/anduinos-recovery-env")
KEYRING = Path("/usr/share/keyrings/anduinos-re-env.gpg")
STATE = Path("/var/lib/anduinos-recovery-env/volume.json")
DIRECTORY = "anduinos-recovery-env"
FILES = ("vmlinuz", "initrd.img")
PAYLOAD_ARTIFACTS = ("vmlinuz", "initrd.img", "manifest.json", "SHA256SUMS", "SHA256SUMS.sig")


def run(*args, check=True):
    result = subprocess.run(args, check=check, text=True, capture_output=True)
    return result.stdout.strip()


def read_uuid(value):
    return str(UUID(value))


def read_binding(path):
    value = json.loads(path.read_text())
    if value.get("schema") != 1:
        raise RuntimeError("Unsupported recovery volume binding")
    binding = {"schema": 1, "root_uuid": read_uuid(value["root_uuid"]),
               "volume_uuid": read_uuid(value["volume_uuid"])}
    if "luks_uuid" in value:
        binding["luks_uuid"] = read_uuid(value["luks_uuid"])
    return binding


def encrypted_root(device):
    """Accept the installer's single LUKS2 partition, not arbitrary DM stacks."""
    rows = [line.split() for line in run(
        "lsblk", "--raw", "-s", "-n", "-p", "-o", "NAME,TYPE", device).splitlines()]
    types = [row[1] for row in rows]
    if all(kind in ("disk", "part") for kind in types):
        return {}
    if types != ["crypt", "part", "disk"]:
        raise RuntimeError("Recovery requires a partition or one LUKS2 partition")
    container = rows[1][0]
    run("cryptsetup", "isLuks", "--type", "luks2", container)
    uuid = read_uuid(run("cryptsetup", "luksUUID", container))
    entries = [line.split() for line in Path("/etc/crypttab").read_text().splitlines()
               if line.strip() and not line.lstrip().startswith("#")]
    selected = [entry for entry in entries if entry[0] == "anduinos-root"]
    if (len(selected) != 1 or len(selected[0]) != 4
            or selected[0][1:3] != [f"UUID={uuid}", "none"]
            or not {"luks", "x-initrd.attach"}.issubset(selected[0][3].split(","))):
        raise RuntimeError("Encrypted recovery requires the installer's root binding")
    key = Path("/etc/anduinos-luks/machine.key")
    if key.is_symlink() or not key.is_file() or key.stat().st_size != 64:
        raise RuntimeError("The installed root machine credential is missing or invalid")
    if key.stat().st_uid != 0 or key.stat().st_mode & 0o777 != 0o600:
        raise RuntimeError("The installed root machine credential must be root-owned mode 0600")
    run("cryptsetup", "open", "--type", "luks2", "--test-passphrase",
        "--key-file", str(key), container)
    return {"luks_uuid": uuid}


def atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
            os.chmod(temporary, 0o644)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def atomic_json(path, value):
    atomic_write(path, json.dumps(value) + "\n")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def parse_sha256sums(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
        raise RuntimeError("Invalid recovery SHA256SUMS manifest")
    entries = {}
    for line in path.read_text(encoding="ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9._-]+)", line)
        if match is None:
            raise RuntimeError(f"Malformed SHA256SUMS entry: {line!r}")
        checksum, name = match.groups()
        if name in entries:
            raise RuntimeError(f"Duplicate SHA256SUMS entry: {name}")
        entries[name] = checksum
    return entries


def verify_payload(path, keyring=KEYRING, expected_arch=None):
    manifest_path = path / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise RuntimeError("Missing recovery payload manifest")
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("schema") != 1 or set(manifest.get("files", {})) != set(FILES):
        raise RuntimeError("Invalid recovery payload manifest")
    arch = expected_arch if expected_arch is not None else run("dpkg", "--print-architecture")
    if manifest.get("architecture") != arch:
        raise RuntimeError("Recovery payload architecture differs from the installed system")
    sha256sums = path / "SHA256SUMS"
    signature = path / "SHA256SUMS.sig"
    if signature.is_symlink() or not signature.is_file() or signature.stat().st_size == 0:
        raise RuntimeError("Missing recovery payload signature: SHA256SUMS.sig")
    if keyring.is_symlink() or not keyring.is_file() or keyring.stat().st_size == 0:
        raise RuntimeError(f"Missing recovery signing keyring: {keyring}")
    verified = subprocess.run(
        ["gpgv", "--keyring", str(keyring), str(signature), str(sha256sums)],
        capture_output=True, text=True,
    )
    if verified.returncode != 0:
        raise RuntimeError("Recovery payload signature verification failed")
    signed_hashes = parse_sha256sums(sha256sums)
    if set(signed_hashes) != set(FILES):
        raise RuntimeError("Signed SHA256SUMS does not match expected recovery payload files")
    for name in FILES:
        file = path / name
        if file.is_symlink() or not file.is_file():
            raise RuntimeError(f"Recovery payload file is missing: {name}")
        actual = digest(file)
        if actual != manifest["files"][name] or actual != signed_hashes[name]:
            raise RuntimeError(f"Recovery payload checksum failed: {name}")
    return manifest


def prune_unselected_payloads(owned):
    """Reclaim interrupted staging directories without changing the boot target."""
    current = owned / "current"
    selected = None
    if current.is_symlink():
        name = os.readlink(current)
        selected = owned / name
        if (not re.fullmatch(r"payload-[a-z0-9_]{8}", name)
                or selected.is_symlink() or not selected.is_dir()):
            return  # An unfamiliar selector needs inspection, not cleanup.
    elif current.exists():
        return
    # The caller has verified this installation's owner binding. Only our
    # generated directory names are eligible, including an interrupted first
    # deployment with no current selector yet. Leave other volume files alone.
    for old in owned.iterdir():
        if (old != selected and re.fullmatch(r"payload-[a-z0-9_]{8}", old.name)
                and not old.is_symlink() and old.is_dir()):
            shutil.rmtree(old)


def target(volume_uuid=None, *, if_present=False):
    binding = read_binding(STATE) if STATE.exists() else None
    root_mount = run("findmnt", "--json", "--output", "FSTYPE,UUID,FSROOT", "--target", "/", check=False)
    if not root_mount:
        if if_present and binding is None:
            return None  # An image assembly chroot need not have its own mount.
        raise RuntimeError("Cannot identify the installed root filesystem")
    root = json.loads(root_mount)["filesystems"][0]
    supported = (root["fstype"] == "btrfs" and root["fsroot"] == "/@root") or (
        root["fstype"] in ("ext4", "xfs", "f2fs") and root["fsroot"] == "/")
    if not supported:
        if if_present and binding is None:
            return None  # Building the ISO or running Live must never deploy.
        raise RuntimeError("Recovery requires an installed Btrfs, ext4, XFS or F2FS root")
    if root["fstype"] != "btrfs" and binding is None and volume_uuid is None:
        if if_present:
            return None  # A non-Btrfs installation must explicitly opt into RE.
        raise RuntimeError("Select a dedicated recovery volume for this installation")
    root_uuid = read_uuid(root["uuid"])
    root_devices = run("blkid", "-c", "/dev/null", "-t", f"UUID={root_uuid}", "-o", "device").splitlines()
    if len(root_devices) != 1:
        raise RuntimeError("Recovery requires a single, unambiguous root device")
    encryption = encrypted_root(root_devices[0])
    if volume_uuid is not None:
        volume_uuid = read_uuid(volume_uuid)
        if binding is not None and binding["volume_uuid"] != volume_uuid:
            raise RuntimeError("Requested recovery volume differs from the installed binding")
    selected_uuid = volume_uuid or (binding["volume_uuid"] if binding else None)
    query = f"UUID={selected_uuid}" if selected_uuid else f"LABEL={LABEL}"
    devices = run("blkid", "-c", "/dev/null", "-t", query, "-o", "device", check=False).splitlines()
    if not devices and if_present and binding is None and volume_uuid is None:
        return None
    if len(devices) != 1:
        raise RuntimeError(f"Expected one dedicated {LABEL} recovery volume; found {len(devices)}")
    device = devices[0]
    if if_present and binding is None:
        # Automatic discovery must not claim a spare volume on another disk.
        root_disks = run("lsblk", "--raw", "-s", "-n", "-o", "NAME,TYPE", "-p", root_devices[0]).splitlines()
        volume_disks = run("lsblk", "--raw", "-s", "-n", "-o", "NAME,TYPE", "-p", device).splitlines()
        disks = lambda rows: {row.split()[0] for row in rows if row.split()[-1] == "disk"}
        if disks(root_disks) != disks(volume_disks) or not disks(root_disks):
            raise RuntimeError("Automatic recovery deployment requires a volume on the system disk")
    info = dict(line.split("=", 1) for line in run("blkid", "-p", "-o", "export", device).splitlines() if "=" in line)
    if info.get("TYPE") != "ext4" or info.get("LABEL") != LABEL:
        raise RuntimeError(f"Recovery volume must be ext4 and labelled {LABEL}")
    selected = {"schema": 1, "root_uuid": root_uuid,
                "volume_uuid": read_uuid(info["UUID"]), **encryption}
    if binding is not None and binding != selected:
        raise RuntimeError("Recovery volume belongs to another installation")
    mounts = run("findmnt", "--json", "--output", "TARGET", "--source", device, check=False)
    if mounts:
        paths = [entry["target"] for entry in json.loads(mounts)["filesystems"]]
        commands = "\n".join(f"  sudo umount -- {shlex.quote(path)}" for path in paths)
        raise RuntimeError(
            "Recovery update paused: the recovery volume is already mounted at "
            + ", ".join(repr(path) for path in paths)
            + ".\nThe existing recovery environment has not been changed. "
            "Package configuration is incomplete.\n"
            "Close file managers and move all terminals out of this volume, then run:\n"
            "  cd ~\n" + commands + "\n  sudo dpkg --configure -a\n"
            "If unmount reports that the volume is busy, close the remaining users "
            "and retry; do not force or lazily unmount it."
        )
    return device, selected


def deploy(volume_uuid=None, *, if_present=False):
    if os.geteuid() != 0:
        raise RuntimeError("Recovery deployment must run as root")
    selected = target(volume_uuid, if_present=if_present)
    if selected is None:
        print("No recovery deployment is configured for this system.")
        return
    verify_payload(PAYLOAD)
    device, binding = selected
    # The public menu is bound to this installation and uses only the RE's
    # own kernel/initrd. It remains usable when the installed /boot is lost.
    configured = run("sh", "-c", """
if [ -f /etc/default/grub ]; then . /etc/default/grub; fi
for file in /etc/default/grub.d/*.cfg; do
    if [ -f "$file" ]; then . "$file"; fi
done
printf '%s\\n' "${GRUB_CMDLINE_LINUX:-}" "${GRUB_CMDLINE_LINUX_DEFAULT:-}"
""")
    recovery_config = ("set timeout=-1\nset timeout_style=menu\nset default=0\n"
                       + recovery_menu(binding, configured))
    mount = Path(tempfile.mkdtemp(prefix="anduinos-recovery-", dir="/run"))
    try:
        run("mount", "-t", "ext4", "-o", "nodev,nosuid,noexec", device, str(mount))
        try:
            owned = mount / DIRECTORY
            if owned.is_symlink():
                raise RuntimeError("Recovery directory must not be a symbolic link")
            if owned.exists():
                if read_binding(owned / "owner.json") != binding:
                    raise RuntimeError("Recovery files belong to another installation")
            elif any(p.name != "lost+found" for p in mount.iterdir()):
                raise RuntimeError("The recovery volume is not empty; refusing to overwrite it")
            owned.mkdir(exist_ok=True)
            atomic_json(owned / "owner.json", binding)
            # SIGKILL/power loss bypasses the staging exception handler. Reclaim
            # those unselected copies before checking space, or repeated
            # interruptions can make every later update fail on a full volume.
            prune_unselected_payloads(owned)
            required = sum((PAYLOAD / name).stat().st_size for name in PAYLOAD_ARTIFACTS) + 4 * 1024 * 1024
            if shutil.disk_usage(mount).free < required:
                raise RuntimeError("Not enough recovery space to stage an update while preserving the current image")
            candidate = Path(tempfile.mkdtemp(prefix="payload-", dir=owned))
            try:
                for name in PAYLOAD_ARTIFACTS:
                    shutil.copyfile(PAYLOAD / name, candidate / name)
                    with (candidate / name).open("rb") as stream:
                        os.fsync(stream.fileno())
                candidate.chmod(0o755)
                verify_payload(candidate)
                # Stage the independent menu before selecting the new payload.
                # Its binding is unchanged across updates and current selects
                # both boot files, so either payload remains a coherent target.
                menu = owned / "grub.cfg"
                if menu.is_symlink() or (menu.exists() and not menu.is_file()):
                    raise RuntimeError("Recovery menu is redirected or not a regular file")
                atomic_write(menu, recovery_config)
                if menu.read_text() != recovery_config:
                    raise RuntimeError("Recovery menu read-back failed")
                run("sync", "-f", str(mount))
                # One directory pointer selects all verified files. Never delete
                # the previous bootable signed image before the replacement is
                # completely staged, verified, and read back.
                link = owned / "current.new"
                link.unlink(missing_ok=True)
                link.symlink_to(candidate.name)
                os.replace(link, owned / "current")
                run("sync", "-f", str(mount))
            except BaseException:
                if not (owned / "current").is_symlink() or os.readlink(owned / "current") != candidate.name:
                    shutil.rmtree(candidate)
                raise
            prune_unselected_payloads(owned)
            run("sync", "-f", str(mount))
        finally:
            run("umount", str(mount))
    finally:
        # Never recursively clean a mount point: a failed unmount must leave
        # the volume and its evidence intact.
        if not os.path.ismount(mount):
            mount.rmdir()
    atomic_json(STATE, binding)
    run("sync", "-f", str(STATE.parent))
    print("Recovery environment deployed and volume unmounted.")


def _boot_lines(binding, configured, indent):
    configured = shlex.split(configured)
    platform = "".join(" " + flag for flag in
                       ("clk_ignore_unused", "pd_ignore_unused", "arm64.nopauth")
                       if flag in configured)
    luks = binding.get("luks_uuid")
    unlock = f" anduinos.recovery.luks={luks}" if luks else ""
    linux_line = (
        f"{indent}linux ($recovery)/{DIRECTORY}/current/vmlinuz "
        f"anduinos.recovery.root={binding['root_uuid']}{unlock} "
        f"console=tty0 loglevel=3{platform}"
    )
    initrd_base = f"{indent}initrd ($recovery)/{DIRECTORY}/current/initrd.img"
    if luks:
        initrd_block = "\n".join([
            f"{indent}search --no-floppy --fs-uuid --set=system {binding['root_uuid']}",
            f"{indent}probe --fs --set=system_fs ($system)",
            f"{indent}set machine_key=/etc/anduinos-luks/machine.key",
            f'{indent}if [ "$system_fs" = btrfs ]; then',
            f"{indent}    set machine_key=/@root/etc/anduinos-luks/machine.key",
            f"{indent}fi",
            f"{indent}if [ -f ($system)$machine_key ]; then",
            f"{indent}    initrd ($recovery)/{DIRECTORY}/current/initrd.img newc:/anduinos-unlock.key:($system)$machine_key",
            f"{indent}else",
            f"{indent}    initrd ($recovery)/{DIRECTORY}/current/initrd.img",
            f"{indent}fi",
        ])
    else:
        initrd_block = initrd_base
    return linux_line + "\n" + initrd_block


def recovery_menu(binding, configured):
    """One boot recipe for the installed and independent recovery menus."""
    # grub-mkconfig exports the target's configured arguments, including in
    # installer chroots. Never copy root flags or the running Live command line.
    efi_boot = _boot_lines(binding, configured, "            ")
    bios_boot = _boot_lines(binding, configured, "        ")
    return f'''menuentry 'AnduinOS Recovery Environment' --class recovery --id anduinos-recovery-env {{
    insmod part_gpt
    insmod ext2
    search --no-floppy --fs-uuid --set=recovery {binding["volume_uuid"]}
    if [ "$grub_platform" = "efi" ]; then
        if anduinos_verify_recovery "($recovery)/{DIRECTORY}/current"; then
{efi_boot}
        else
            echo 'Refusing to boot unverified AnduinOS Recovery Environment.'
            sleep 5
        fi
    else
{bios_boot}
    fi
}}\n'''


def grub():
    if not STATE.exists():
        return  # Installing other packages before initial deployment is harmless.
    configured = (os.environ.get("GRUB_CMDLINE_LINUX", "") + " "
                  + os.environ.get("GRUB_CMDLINE_LINUX_DEFAULT", ""))
    print(recovery_menu(read_binding(STATE), configured), end="")


def bounded_json(path, limit=1024 * 1024):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise RuntimeError(f"Invalid recovery record: {path}")
    return json.loads(path.read_text())


def boot_candidate(store, started):
    """Use the current branch, not a newer snapshot from an abandoned branch."""
    lineage = bounded_json(store / "history/system-lineage.json", 4 * 1024 * 1024)
    if lineage["schema_version"] != 1:
        raise RuntimeError("Unsupported system snapshot history")
    nodes = {node["recovery_point_id"]: node for node in lineage["nodes"]}
    head, seen = lineage["current_head_id"], set()
    while head:
        head = read_uuid(head)
        if head in seen:
            raise RuntimeError("Snapshot history contains a cycle")
        seen.add(head)
        node = nodes[head]
        if node["snapshot_available"] and datetime.fromisoformat(node["created_at"]) <= started:
            record = bounded_json(store / "metadata" / (head + ".json"))
            if (record["schema_version"] == 1 and record["id"] == head
                    and record["state"] == "ready" and not record.get("failure")
                    and datetime.fromisoformat(record["created_at"]) <= started):
                read_uuid(record["snapshot_uuid"])
                return record
        # Legacy history cannot prove ancestry; leave the badge absent.
        head = node["parent_id"] if node["relation"] == "exact" else None
    return None


def graphical_session_ready():
    for line in run("loginctl", "list-sessions", "--no-legend", check=False).splitlines():
        fields = run("loginctl", "show-session", line.split()[0],
                     "-p", "Type", "-p", "State", "-p", "Class", "-p", "Remote", check=False)
        state = dict(part.split("=", 1) for part in fields.splitlines() if "=" in part)
        if (state.get("Type") in ("x11", "wayland") and state.get("State") == "active"
                and state.get("Class") in ("greeter", "user") and state.get("Remote") == "no"):
            return True
    return False


def record_boot():
    """One advisory checkpoint per successful boot; never write to recovery media."""
    binding = read_binding(STATE)
    root = json.loads(run("findmnt", "--json", "-o", "FSTYPE,UUID,FSROOT", "--target", "/"))["filesystems"][0]
    snapshots = json.loads(run("findmnt", "--json", "-o", "FSTYPE,UUID,FSROOT", "--target", "/.snapshots"))["filesystems"][0]
    if (root["fstype"] != "btrfs" or root["fsroot"] != "/@root"
            or snapshots["fsroot"] != "/@snapshots"
            or root["uuid"] != binding["root_uuid"] or snapshots["uuid"] != root["uuid"]):
        raise RuntimeError("The snapshot store does not belong to the configured system")
    store = Path("/.snapshots/anduinos-btrfs-snapshots-manager")
    if store.resolve() != store:
        raise RuntimeError("The snapshot store must not be a symbolic link")
    if any((store / name).exists() for name in ("transactions/pending-rollback.json", "offline-transactions/pending.json")):
        return  # Unfinished recovery is not evidence of a successful new boot.
    marker = store / "last-successful-boot.json"
    boot_id = read_uuid(Path("/proc/sys/kernel/random/boot_id").read_text().strip())
    if marker.exists():
        try:
            if bounded_json(marker, 4096).get("boot_id") == boot_id:
                return
        except (OSError, ValueError, RuntimeError):
            pass  # A damaged advisory marker may be replaced by fresh evidence.
    epoch = next(line.split()[1] for line in Path("/proc/stat").read_text().splitlines() if line.startswith("btime "))
    record = boot_candidate(store, datetime.fromtimestamp(int(epoch), timezone.utc))
    if record is None:
        return
    for _ in range(120):
        if graphical_session_ready():
            break
        time.sleep(5)
    else:
        return  # Failed or non-graphical boot: preserve the previous checkpoint.
    snapshot = store / "deployments" / record["id"] / "root"
    if snapshot.resolve() != snapshot:
        raise RuntimeError("Snapshot path must not contain symbolic links")
    actual = re.search(r"(?m)^\s*UUID:\s*(\S+)", run("btrfs", "subvolume", "show", str(snapshot)))
    if not actual or actual[1] != record["snapshot_uuid"] or run("btrfs", "property", "get", "-ts", str(snapshot), "ro") != "ro=true":
        raise RuntimeError("The boot checkpoint snapshot is missing or has changed")
    atomic_json(marker, {"schema": 1, "root_uuid": root["uuid"], "boot_id": boot_id,
                         "snapshot_id": record["id"], "snapshot_uuid": record["snapshot_uuid"]})
    run("sync", "-f", str(store))
    print("Recorded the recovery point available at the last successful graphical boot.")


if __name__ == "__main__":
    try:
        if len(sys.argv) >= 2 and sys.argv[1] == "deploy":
            import argparse
            parser = argparse.ArgumentParser()
            parser.add_argument("command", choices=("deploy",))
            parser.add_argument("--volume-uuid")
            parser.add_argument("--if-present", action="store_true")
            args = parser.parse_args()
            with open("/run/anduinos-recovery-env.lock", "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                deploy(args.volume_uuid, if_present=args.if_present)
        elif sys.argv[1:] == ["grub"]:
            grub()
        elif sys.argv[1:] == ["record-boot"]:
            with open("/run/anduinos-recovery-boot.lock", "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                record_boot()
        else:
            raise RuntimeError("Usage: anduinos-recovery-env {deploy|grub|record-boot}")
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"AnduinOS recovery: {error}", file=sys.stderr)
        sys.exit(1)
