"""Conservative local repair of the installed AnduinOS EFI chain.

Firmware keys and foreign boot entries/loaders are never modified.
"""

from contextlib import ExitStack
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import struct
import tempfile
from uuid import UUID

from .inspect import Runner


ESP = Path("/boot/efi")
EFI = Path("/sys/firmware/efi")
ESP_TYPE = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
EFI_GLOBAL = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
KEYBOARD_TABLE = Path("/usr/share/anduinos-grub/unlock-keyboards.tsv")


def unlock_keyboards(path=None):
    table = path or KEYBOARD_TABLE
    if not table.is_file():
        return {}
    return {layout: name for layout, name in
            (line.split("\t") for line in table.read_text().splitlines())
            if re.fullmatch(r"[a-z]{2}", layout)}


def setup_mode(efi: Path) -> bool | None:
    try:
        data = (efi / "efivars" / f"SetupMode-{EFI_GLOBAL}").read_bytes()
        return bool(data[4]) if len(data) == 5 and data[4] in (0, 1) else None
    except OSError:
        return None


def command(runner: Runner, args: list[str]) -> str:
    result = runner.run(args, timeout=60)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"Command failed: {args[0]}")
    return result.stdout


@dataclass(frozen=True)
class BootEntry:
    number: str
    partition: int
    uuid: str
    loader: str


def entries(output: str) -> tuple[BootEntry, ...]:
    # Only the exact vendor label/path and GPT hard-drive device paths qualify.
    pattern = (
        r"^Boot([0-9A-Fa-f]{4})\*?\s+AnduinOS\s+.*?"
        r"HD\((\d+),GPT,([0-9a-fA-F-]{36}),[^)]*\)/"
        r"(?:File\()? (\\EFI\\AnduinOS(?:-P[0-9]+)?\\(?:shim|grub)(?:x64|aa64)\.efi)\)?[ \t]*$"
    )
    return tuple(BootEntry(n.upper(), int(p), u.lower(), f)
                 for n, p, u, f in re.findall(pattern, output, re.MULTILINE | re.I | re.X))


def variable(output: str, name: str) -> str:
    match = re.search(rf"^{name}:\s*([0-9A-Fa-f,]+)\s*$", output, re.MULTILINE)
    return match[1].upper() if match else ""


def current_loader(runner: Runner) -> str:
    """Read-only hint; privileged preparation performs full disk validation."""
    try:
        output = command(runner, ["efibootmgr", "--verbose"])
        if variable(output, "BootNext"):
            return "unknown"
        current = variable(output, "BootCurrent")
        boot_entries = entries(output)
        if len({e.uuid for e in boot_entries}) > 1:
            # BootCurrent may name the first stage of a chainloaded boot.
            # Never report that other installation's loader as our own.
            # This unprivileged hint must not invoke grub-probe (raw disks).
            uuid = command(runner, ["findmnt", "--noheadings", "--output", "PARTUUID",
                                    "--mountpoint", str(ESP)]).strip().lower()
            replacements = [e for e in boot_entries if e.uuid == uuid
                            and e.number in variable(output, "BootOrder").split(",")]
            if len(replacements) != 1:
                return "unknown"
            return "shim" if "\\shim" in replacements[0].loader.lower() else "grub"
        entry = next((e for e in boot_entries if e.number == current), None)
        if entry:
            # A successful repair keeps the old current entry for recovery.
            replacements = [e for e in boot_entries
                            if e.number in variable(output, "BootOrder").split(",")
                            and e.uuid == entry.uuid and e.partition == entry.partition]
            entry = replacements[0] if len(replacements) == 1 else None
        if entry:
            return "shim" if "\\shim" in entry.loader.lower() else "grub"
        if re.search(rf"^Boot{re.escape(current)}\*?\s+.*\\grub(?:x64|aa64)\.efi(?:\)|[ \t]*$)", output, re.M | re.I):
            return "grub"
    except (ValueError, OSError, KeyError, TypeError):
        pass
    return "unknown"


@dataclass(frozen=True)
class Target:
    disk: str
    entry: BootEntry
    order: str
    nvram: str
    device: str


def vendor_path(esp: Path, entry: BootEntry) -> Path:
    vendor = entry.loader.split("\\")[2]
    if not re.fullmatch(r"AnduinOS(?:-P[0-9]+)?", vendor, re.I):
        raise ValueError("Unexpected AnduinOS EFI vendor directory")
    return esp / "EFI" / vendor


def partition_number(device: str) -> int:
    # PARTN is not a lsblk column on every supported Ubuntu release.
    return int((Path("/sys/class/block") / Path(device).name / "partition").read_text())


def verify_local_esp_binding(runner: Runner, esp: Path, device: str, cfg: Path) -> tuple[str, ...]:
    """Require fstab and the standard Ubuntu EFI stub to identify this OS.

    No foreign GRUB code is executed. Nonstandard stubs require manual review;
    guessing would risk repairing the first stage of a chainloaded boot.
    """
    configured = json.loads(command(runner, [
        "findmnt", "--json", "--fstab", "--evaluate", "--mountpoint", str(esp),
        "--output", "SOURCE,TARGET,FSTYPE",
    ])).get("filesystems", [])
    if (len(configured) != 1 or configured[0].get("target") != str(esp)
            or configured[0].get("fstype") != "vfat"
            or Path(configured[0].get("source", "")).resolve() != Path(device).resolve()):
        raise ValueError("Mounted ESP does not match this system's fstab")
    uuid = command(runner, ["grub-probe", "--target=fs_uuid", "/boot/grub"]).strip()
    prefix = command(runner, ["grub-mkrelpath", "/boot/grub"]).strip()
    if not uuid or not prefix.startswith("/") or cfg.stat().st_size > 16384:
        raise ValueError("Cannot identify this system's GRUB directory")
    text = cfg.read_text()
    entries = [shlex.split(line, comments=True) for line in text.splitlines()]
    encrypted = any(entry[:1] in (["cryptomount"], ["anduinos_unlock"]) for entry in entries)
    outer = (command(runner, ["grub-probe", "--target=cryptodisk_uuid", "/boot/grub"]).strip()
             if encrypted else "")
    recovery_uuid = ""
    if any(entry[:1] == ["anduinos_unlock"] and len(entry) in (5, 6) and entry[4] != "-"
           for entry in entries):
        binding = json.loads(Path("/var/lib/anduinos-recovery-env/volume.json").read_text())
        if (binding.get("schema") != 1 or binding.get("root_uuid") != uuid
                or UUID(binding.get("luks_uuid", "")) != UUID(outer)):
            raise ValueError("EFI recovery entry does not match this system")
        recovery_uuid = str(UUID(binding["volume_uuid"]))
    keyboard = verify_grub_configuration(text, uuid, prefix, outer, recovery_uuid)
    return uuid, prefix, outer, recovery_uuid, keyboard


def verify_grub_configuration(
    text: str, filesystem_uuid: str, prefix: str, cryptodisk_uuid: str = "",
    recovery_uuid: str = "",
) -> str:
    """Bind the Ubuntu or native graphical stub without executing its contents.

    Used by both first installation and existing-system deployment. Encrypted
    grub-install emits one extra cryptomount and a cryptouuid search hint; both
    must refer to the known outer volume. The graphical entry carries those
    same identities as three arguments to a function built into the native EFI.
    """
    if recovery_uuid and prefix not in ("/@root/boot/grub", "/boot/grub"):
        raise ValueError("Independent recovery requires the installed root")
    lines = [shlex.split(line, comments=True) for line in text.splitlines()]
    lines = [line for line in lines if line]
    if len(lines) == 1 and lines[0][:1] == ["anduinos_unlock"] and cryptodisk_uuid:
        expected = ["anduinos_unlock", UUID(cryptodisk_uuid).hex, filesystem_uuid, prefix]
        keyboard = ""
        if len(lines[0]) == 6:
            keyboard = lines[0][5]
            if not re.fullmatch(r"[a-z]{2}", keyboard):
                raise ValueError("Invalid EFI unlock keyboard layout")
            expected += [str(UUID(recovery_uuid)) if recovery_uuid else "-", keyboard]
        elif len(lines[0]) == 5 and recovery_uuid:
            expected.append(str(UUID(recovery_uuid)))
        if lines[0] != expected:
            raise ValueError("EFI graphical unlock does not match this system")
        return keyboard
    crypt_hint = ""
    if cryptodisk_uuid:
        try:
            outer = UUID(cryptodisk_uuid)
            if len(lines) != 4 or lines[0][:2] != ["cryptomount", "-u"] or len(lines[0]) != 3:
                raise ValueError
            if UUID(lines[0][2]) != outer:
                raise ValueError
        except ValueError:
            raise ValueError("EFI encrypted root does not match this system") from None
        crypt_hint = "cryptouuid/" + outer.hex
        lines = lines[1:]
    if (len(lines) != 3 or len(lines[0]) < 3
            or lines[0][:3] != ["search.fs_uuid", filesystem_uuid, "root"]
            or any((not crypt_hint or hint != crypt_hint)
                   and not re.fullmatch(r"hd[0-9]+(?:,(?:gpt|msdos)[0-9]+)?", hint)
                   for hint in lines[0][3:])
            or lines[1] != ["set", f"prefix=($root){prefix}"]
            or lines[2] != ["configfile", "$prefix/grub.cfg"]):
        raise ValueError("EFI GRUB configuration does not uniquely identify this system; manual review required")
    return ""


def graphical_grub_configuration(
    text: str, filesystem_uuid: str, prefix: str, cryptodisk_uuid: str,
    recovery_uuid: str = "", keyboard: str = "",
) -> str:
    """Convert only a verified encrypted-root stub to the EFI's built-in UI.

    The caller must have the native image with graphical-unlock support. Old
    stubs remain accepted for earlier media; ordinary roots are never changed.
    No key, shell program or theme path is stored in the ESP configuration.
    """
    if not cryptodisk_uuid:
        raise ValueError("Graphical unlock requires an encrypted root")
    verify_grub_configuration(text, filesystem_uuid, prefix, cryptodisk_uuid, recovery_uuid)
    arguments = ["anduinos_unlock", UUID(cryptodisk_uuid).hex, filesystem_uuid, prefix]
    if keyboard:
        if not re.fullmatch(r"[a-z]{2}", keyboard):
            raise ValueError("Invalid EFI unlock keyboard layout")
        arguments += [str(UUID(recovery_uuid)) if recovery_uuid else "-", keyboard]
    elif recovery_uuid:
        arguments.append(str(UUID(recovery_uuid)))
    return " ".join(shlex.quote(value) for value in arguments) + "\n"


def resolve_target(runner: Runner, esp: Path = ESP) -> Target:
    mount = json.loads(command(runner, [
        "findmnt", "--json", "--mountpoint", str(esp),
        "--output", "SOURCE,TARGET,FSTYPE,OPTIONS",
    ])).get("filesystems", [])
    if (len(mount) != 1 or mount[0].get("target") != str(esp)
            or mount[0].get("fstype") != "vfat"
            or "rw" not in mount[0].get("options", "").split(",")
            or esp.resolve() != esp):
        raise ValueError("The mounted writable ESP could not be identified safely")
    disks = json.loads(command(runner, [
        "lsblk", "--json", "--paths", "--output",
        "PATH,TYPE,PARTTYPE,PARTUUID,PKNAME",
    ])).get("blockdevices", [])
    partitions = {}

    def visit(nodes):
        for node in nodes:
            if (node.get("parttype") or "").lower() == ESP_TYPE:
                partitions[node["path"]] = node
            visit(node.get("children", []))

    visit(disks)
    matching = [p for p in partitions.values()
                if Path(mount[0]["source"]).resolve() == Path(p["path"]).resolve()]
    if len(matching) != 1:
        raise ValueError("Mounted ESP is missing or ambiguous; automatic repair requires manual review")
    part = matching[0]
    partuuid = (part.get("partuuid") or "").lower()
    if not partuuid or sum((p.get("partuuid") or "").lower() == partuuid for p in partitions.values()) != 1:
        raise ValueError("Multiple or missing ESP identities; automatic repair requires manual review")
    if (part.get("type") != "part"
            or Path(mount[0]["source"]).resolve() != Path(part["path"]).resolve()
            or not (part.get("pkname") or "").startswith("/dev/")):
        raise ValueError("The ESP does not match a physical disk partition")
    output = command(runner, ["efibootmgr", "--verbose"]) if EFI.is_dir() else ""
    known_entries = entries(output)
    current = next((e for e in known_entries if e.number == variable(output, "BootCurrent")), None)
    candidates = tuple(e for e in known_entries
                       if e.number in variable(output, "BootOrder").split(",")
                       and e.uuid == partuuid
                       and e.partition == partition_number(part["path"]))
    if (len(candidates) > 1
            or (current is not None and current.uuid == partuuid
                and current.partition != partition_number(part["path"]))):
        raise ValueError("Current AnduinOS boot entry and ESP are missing or ambiguous")
    if candidates:
        entry = candidates[0]
    else:
        # BIOS and removable-media boots need no vendor NVRAM entry. This is
        # a file destination only; it must pass the local fstab/root binding
        # below and must never cause an invented firmware entry to be written.
        suffix, _, _ = efi_architecture(runner)
        entry = BootEntry("", partition_number(part["path"]), partuuid,
                          rf"\EFI\AnduinOS\shim{suffix}.efi")
    order = variable(output, "BootOrder")
    if (entry.number and order.split(",").count(entry.number) != 1) or variable(output, "BootNext"):
        raise ValueError("BootOrder or BootNext requires manual review")
    vendor = vendor_path(esp, entry)
    if vendor.resolve() != vendor or not vendor.is_dir():
        raise ValueError("AnduinOS EFI directory is missing or redirected")
    cfg = vendor / "grub.cfg"
    if cfg.is_symlink() or not cfg.is_file() or not cfg.read_text().strip():
        raise ValueError("AnduinOS EFI GRUB configuration is missing")
    if current is None or len(partitions) > 1 or current.uuid != partuuid or "-P" in vendor.name:
        verify_local_esp_binding(runner, esp, part["path"], cfg)
    return Target(part["pkname"], entry, order, output, part["path"])


def owned_fallback(runner, esp, target, shim_source):
    """Recognize the installer's direct-copy fallback without claiming foreign EFI/BOOT."""
    fallback = esp / "EFI/BOOT"
    cfg = fallback / "grub.cfg"
    if fallback.resolve() != fallback or cfg.is_symlink() or not cfg.is_file():
        return None
    try:
        verify_local_esp_binding(runner, esp, target.device, cfg)
    except (OSError, ValueError):
        return None
    suffix, _, _ = efi_architecture(runner)
    loader = fallback / f"BOOT{suffix.upper()}.EFI"
    vendor_shim = vendor_path(esp, target.entry) / f"shim{suffix}.efi"
    # A matching GRUB stub alone cannot authorize replacing an unrelated
    # fallback loader. Require the existing vendor copy or the incoming shim.
    if (loader.is_symlink() or not loader.is_file() or not any(
            path.is_file() and not path.is_symlink() and loader.read_bytes() == path.read_bytes()
            for path in (vendor_shim, shim_source))):
        raise ValueError("Fallback configuration belongs to this system, but its loader requires manual review")
    return fallback


def verify_image(path: Path, machine: int, runner: Runner) -> None:
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            raise ValueError(f"Invalid EFI executable: {path}")
        stream.seek(struct.unpack_from("<I", header, 60)[0])
        pe = stream.read(6)
    if len(pe) != 6 or pe[:4] != b"PE\0\0" or struct.unpack_from("<H", pe, 4)[0] != machine:
        raise ValueError(f"Wrong EFI architecture: {path}")
    # --list does not verify a signature. Verify the PE digest against an
    # embedded signing certificate; package integrity establishes provenance.
    with tempfile.TemporaryDirectory(prefix="anduinos-efi-verify-") as directory:
        signature = Path(directory) / "signature.der"
        command(runner, ["sbattach", "--detach", str(signature), str(path)])
        certificates = command(runner, [
            "openssl", "pkcs7", "-inform", "DER", "-in", str(signature), "-print_certs",
        ])
        for pem in re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", certificates, re.S):
            cert = Path(directory) / "certificate.pem"
            cert.write_text(pem + "\n")
            if runner.run(["sbverify", "--cert", str(cert), str(path)], timeout=30).returncode == 0:
                return
    raise ValueError(f"EFI signature verification failed: {path}")


def efi_architecture(runner: Runner) -> tuple[str, str, int]:
    """Return the native EFI suffix, GRUB platform and PE machine together."""
    architecture = command(runner, ["dpkg", "--print-architecture"]).strip()
    try:
        return {"amd64": ("x64", "x86_64", 0x8664),
                "arm64": ("aa64", "arm64", 0xAA64)}[architecture]
    except KeyError:
        raise ValueError("Unsupported EFI architecture: " + architecture) from None


def payloads(runner: Runner) -> tuple[dict[str, Path], int]:
    from .grub import source_image, payloads as own_payloads
    suffix, grub_arch, machine = efi_architecture(runner)
    if source_image(runner).is_file():
        return own_payloads(runner)
    sources = {
        f"shim{suffix}.efi": Path(f"/usr/lib/shim/shim{suffix}.efi.signed.latest").resolve(strict=True),
        f"grub{suffix}.efi": Path(f"/usr/lib/grub/{grub_arch}-efi-signed/grub{suffix}.efi.signed"),
        f"mm{suffix}.efi": Path(f"/usr/lib/shim/mm{suffix}.efi"),
    }
    packages = set()
    for path in sources.values():
        owner = command(runner, ["dpkg-query", "--search", str(path)]).strip()
        if "\n" in owner or ": /" not in owner:
            raise ValueError(f"Ambiguous package ownership: {path}")
        package = owner.split(": /", 1)[0]
        signed_package = "grub-efi-amd64-signed" if suffix == "x64" else "grub-efi-arm64-signed"
        if package.split(":")[0] not in {"shim", "shim-signed", signed_package}:
            raise ValueError(f"Unexpected EFI payload owner: {path}")
        packages.add(package)
    for package in sorted(packages):
        state = command(runner, ["dpkg-query", "--show", "--showformat=${db:Status-Status}", package])
        if state != "installed" or command(runner, ["dpkg", "--verify", package]).strip():
            raise ValueError(f"EFI package is incomplete or modified: {package}")
    for source in sources.values():
        verify_image(source, machine, runner)
    return sources, machine


def prepare_boot_chain(runner: Runner, esp: Path = ESP, *, payload_loader=None,
                       package_transaction=False) -> None:
    """Called only by the locked privileged helper; no paths come from its CLI."""
    with ExitStack() as stack:
        # Coordinate with APT/dpkg, which use POSIX record locks, not flock.
        for name in (() if package_transaction else ("lock-frontend", "lock")):
            lock = stack.enter_context(open(f"/var/lib/dpkg/{name}", "r+"))
            fcntl.lockf(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        target = resolve_target(runner, esp)
        sources, machine = (payload_loader or payloads)(runner)
        try:
            suffix = {0x8664: "x64", 0xAA64: "aa64"}[machine]
        except KeyError:
            raise ValueError("Unsupported EFI payload architecture") from None
        vendor = vendor_path(esp, target.entry)
        fallback = owned_fallback(runner, esp, target, sources[f"shim{suffix}.efi"])
        destinations = {vendor / name: source for name, source in sources.items()}
        if fallback is not None:
            destinations.update({
                fallback / (f"BOOT{suffix.upper()}.EFI" if name.startswith("shim") else name): source
                for name, source in sources.items()
            })
        loader = rf"\EFI\{vendor.name}\shim{suffix}.efi"
        if target.entry.loader.lower() not in {loader.lower(), loader.lower().replace("shim", "grub")}:
            raise ValueError("Boot entry architecture does not match the installed system")
        if target.entry.loader.lower() == loader.lower() and all(
            path.is_file() and not path.is_symlink()
            and path.read_bytes() == source.read_bytes()
            for path, source in destinations.items()
        ):
            # A matching deployed chain has just been verified through the
            # package payloads. MOK preparation needs no EFI writes in this case.
            return
        with tempfile.TemporaryDirectory(prefix=".secureboot-", dir=vendor) as directory:
            staging = Path(directory)
            previous = {}
            staged_files = {}
            for index, (destination, source) in enumerate(destinations.items()):
                if destination.is_symlink() or (destination.exists() and not destination.is_file()):
                    raise ValueError(f"Unsafe EFI destination: {destination}")
                previous[destination] = destination.read_bytes() if destination.exists() else None
                staged = staging / str(index)
                staged_files[destination] = staged
                shutil.copyfile(source, staged)
                verify_image(staged, machine, runner)
                with staged.open("rb") as stream:
                    os.fsync(stream.fileno())
            # Recheck identity after verification and before any boot mutation.
            if resolve_target(runner, esp) != target:
                raise ValueError("ESP or firmware boot entries changed during preparation")
            if owned_fallback(runner, esp, target, sources[f"shim{suffix}.efi"]) != fallback:
                raise ValueError("Fallback ownership changed during preparation")
            new_number = None
            written = []
            try:
                # Install shim/BOOT*.EFI last so companion files (including bootnext) land first.
                last_names = {f"shim{suffix}.efi", f"boot{suffix}.efi"}
                for path in sorted(destinations, key=lambda p: p.name.lower() in last_names):
                    staged_files[path].replace(path)
                    written.append(path)
                for parent in {path.parent for path in destinations}:
                    descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(descriptor)
                    finally:
                        os.close(descriptor)
                # An ESP is FAT, not a journaling filesystem. Flush the whole
                # filesystem (including allocation tables) before selecting
                # the new loader or reporting successful deployment.
                command(runner, ["sync", "-f", str(esp)])
                if target.entry.loader.lower() != loader.lower():
                    command(runner, ["efibootmgr", "--create-only", "--disk", target.disk,
                                     "--part", str(target.entry.partition), "--label", "AnduinOS", "--loader", loader])
                    updated = command(runner, ["efibootmgr", "--verbose"])
                    old_numbers = {n.upper() for n in re.findall(r"^Boot([0-9A-Fa-f]{4})", target.nvram, re.M)}
                    created = [e for e in entries(updated) if e.number not in old_numbers
                               and e.uuid == target.entry.uuid and e.partition == target.entry.partition
                               and e.loader.lower() == loader.lower()]
                    if len(created) != 1:
                        raise ValueError("Could not verify the new shim boot entry")
                    new_number = created[0].number
                    order = ",".join(new_number if n == target.entry.number else n for n in target.order.split(","))
                    command(runner, ["efibootmgr", "--bootorder", order])
                    if variable(command(runner, ["efibootmgr", "--verbose"]), "BootOrder") != order:
                        raise ValueError("Firmware did not retain the shim boot order")
                    # Keep the old entry as a recovery option, outside BootOrder.
            except Exception as error:
                if new_number:
                    try:
                        command(runner, ["efibootmgr", "--bootorder", target.order])
                        if variable(command(runner, ["efibootmgr", "--verbose"]), "BootOrder") != target.order:
                            raise ValueError("Original BootOrder was not restored")
                        command(runner, ["efibootmgr", "--bootnum", new_number, "--delete-bootnum"])
                    except (OSError, ValueError) as rollback_error:
                        # The new entry may still be selected: retain its verified
                        # files rather than leaving firmware pointing at nothing.
                        raise ValueError(f"{error}; firmware rollback failed: {rollback_error}. Signed files retained; manual review required") from error
                for path in written:
                    if previous[path] is None:
                        path.unlink(missing_ok=True)
                    else:
                        backup = staged_files[path]
                        backup.write_bytes(previous[path])
                        backup.replace(path)
                command(runner, ["sync", "-f", str(esp)])
                raise
        # Temporary-directory removal also changes FAT metadata.
        command(runner, ["sync", "-f", str(esp)])
