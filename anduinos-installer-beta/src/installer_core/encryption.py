"""Small cryptsetup boundary for new, whole-disk encrypted installations.

Policy is serialized in InstallPlan; credentials are not. Human credentials
arrive through a separate pipe and new key material is passed through anonymous
RAM files. Only the random machine credential is persisted, inside encrypted
root, for the boot-tools Dracut handoff. Nothing is written to ESP or recovery.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from anduinos_secureboot.unlock_keymap import (
    MODERN_RECOVERY_KEY_RE,
    format_layout_id,
    generate_recovery_key as _generate_recovery_key,
    inspect_passphrase_keymap,
)

from .command import CommandRunner
from .storage_graph import EncryptedVolumeType

if TYPE_CHECKING:
    from .steps import InstallContext
    from .storage_commands import EncryptedVolumeCommandPlan


# Bound the memory cost even on large Live machines. cryptsetup calibrates the
# iteration count on the actual CPU; GRUB/input performance remains a later
# boot-chain acceptance gate, not a reason to downgrade human slots to PBKDF2.
HUMAN_PBKDF = (
    "--pbkdf", "argon2id", "--pbkdf-memory", "65536",
    "--pbkdf-parallel", "1", "--iter-time", "1000",
)
MACHINE_PBKDF = ("--pbkdf", "pbkdf2", "--pbkdf-force-iterations", "1000")
MACHINE_KEY_PATH = Path("etc/anduinos-luks/machine.key")
ROOT_BOOT_MAPPING = "anduinos-root"
SWAP_BOOT_MAPPING = "anduinos-swap"
SWAP_CIPHER = "aes-xts-plain64"
SWAP_KEY_BITS = "512"
SYSFS_BLOCK_ROOT = Path("/sys/class/block")
ROOT_CRYPTTAB_BASE_OPTIONS = ("luks", "discard", "x-initrd.attach")
ROOT_CRYPTTAB_SSD_OPTIONS = (
    "luks",
    "discard",
    "no-read-workqueue",
    "no-write-workqueue",
    "x-initrd.attach",
)
_PARTITION_TO_DISK_PATTERNS = (
    re.compile(r"^(nvme\d+n\d+)p\d+$"),
    re.compile(r"^(mmcblk\d+)p\d+$"),
    re.compile(r"^((?:sd|vd|xvd)[a-z]+)\d+$"),
)


def _parent_whole_disk_name(block_name: str) -> str | None:
    for pattern in _PARTITION_TO_DISK_PATTERNS:
        match = pattern.fullmatch(block_name)
        if match:
            return match.group(1)
    return None


def is_non_rotational_device(
    device_path: str,
    *,
    sysfs_root: Path | None = None,
) -> bool:
    """Return True iff sysfs explicitly reports rotational == 0 for this block device.

    Fail-safe: returns False when sysfs cannot be read, the device is rotational,
    or the topology cannot be resolved cleanly.
    """
    if not device_path:
        return False
    root = SYSFS_BLOCK_ROOT if sysfs_root is None else sysfs_root
    resolved = (
        os.path.realpath(device_path)
        if sysfs_root is None and device_path.startswith("/dev/")
        else device_path
    )
    block_name = Path(resolved).name
    if not block_name or block_name in {".", ".."}:
        return False

    candidates: list[Path] = [root / block_name / "queue" / "rotational"]
    entry = root / block_name
    try:
        if entry.exists():
            candidates.append(entry.resolve().parent / "queue" / "rotational")
    except OSError:
        pass
    parent = _parent_whole_disk_name(block_name)
    if parent:
        candidates.append(root / parent / "queue" / "rotational")

    for candidate in candidates:
        try:
            if not candidate.is_file():
                continue
            return candidate.read_text(encoding="ascii", errors="ignore").strip() == "0"
        except OSError:
            continue
    return False


def root_crypttab_options(
    device_path: str,
    *,
    non_rotational: bool | None = None,
) -> str:
    """Return crypttab options for the encrypted root mapping."""
    is_ssd = (
        is_non_rotational_device(device_path)
        if non_rotational is None
        else bool(non_rotational)
    )
    options = ROOT_CRYPTTAB_SSD_OPTIONS if is_ssd else ROOT_CRYPTTAB_BASE_OPTIONS
    return ",".join(options)


class UnmappablePassphraseError(ValueError):
    """Raised when a passphrase contains characters that cannot be mapped across layouts."""

    def __init__(self, unmappable_chars: tuple[str, ...]):
        self.unmappable_chars = tuple(unmappable_chars)
        joined = " ".join(self.unmappable_chars)
        super().__init__(
            f"Disk password contains characters that cannot be typed at startup with this keyboard layout: {joined}"
        )


@dataclass
class EncryptionCredentials:
    passphrase: str = field(repr=False)
    recovery_key: str = field(repr=False)

    def validate(self, *, keyboard_layout: str = "", keyboard_variant: str = "") -> None:
        if not isinstance(self.passphrase, str) or any(
            ord(ch) < 0x20 or ord(ch) > 0x7E for ch in self.passphrase
        ):
            raise ValueError("Disk password must contain 8 to 128 printable ASCII characters")
        analysis = None
        if keyboard_layout and self.passphrase:
            analysis = inspect_passphrase_keymap(
                self.passphrase, keyboard_layout, keyboard_variant,
            )
            if analysis.unmappable_chars:
                raise UnmappablePassphraseError(analysis.unmappable_chars)
        if not (8 <= len(self.passphrase) <= 128):
            raise ValueError("Disk password must contain 8 to 128 printable ASCII characters")
        if (not isinstance(self.recovery_key, str)
                or not MODERN_RECOVERY_KEY_RE.fullmatch(self.recovery_key)):
            raise ValueError("A generated 48-character recovery key is required")
        if self.passphrase == self.recovery_key:
            raise ValueError("Disk password and recovery key must differ")
        if analysis is not None and analysis.needs_keymap_slot and analysis.us_equivalent == self.recovery_key:
            raise ValueError("Disk password and recovery key must differ")

    def clear(self) -> None:
        # Drop retained references; Python cannot promise physical memory erasure.
        self.passphrase = ""
        self.recovery_key = ""


def generate_recovery_key() -> str:
    return _generate_recovery_key()


def read_encryption_credentials(stream: TextIO) -> EncryptionCredentials:
    """Read one bounded private line, never include its content in an error."""
    try:
        line = stream.readline(4097)
        if not line or len(line) > 4096:
            raise ValueError
        value = json.loads(line)
        if not isinstance(value, dict) or set(value) != {"passphrase", "recovery_key"}:
            raise ValueError
        result = EncryptionCredentials(value["passphrase"], value["recovery_key"])
    except (ValueError, TypeError):
        raise ValueError("Invalid or missing disk encryption credentials") from None
    result.validate()
    return result


@contextmanager
def _key_file(data: bytes):
    """Expose a key to cryptsetup without a pathname on a mounted filesystem."""
    descriptor = os.memfd_create("anduinos-install-key", os.MFD_CLOEXEC)
    try:
        os.fchmod(descriptor, 0o600)
        if os.write(descriptor, data) != len(data):
            raise RuntimeError("Could not prepare disk encryption credentials")
        os.lseek(descriptor, 0, os.SEEK_SET)
        yield descriptor, f"/proc/self/fd/{descriptor}"
    finally:
        os.close(descriptor)


def _add_key(
    runner: CommandRunner,
    source: str,
    passphrase: str,
    new_key: bytes,
    pbkdf: tuple[str, ...],
    slot: int,
) -> None:
    with _key_file(new_key) as (descriptor, key_path):
        runner.run(
            ("cryptsetup", "luksAddKey", "--batch-mode", "--key-file", "-",
             *pbkdf, "--new-key-slot", str(slot), source, key_path),
            input_text=passphrase, pass_fds=(descriptor,),
            log_output=False, timeout=180,
        )
        # Verify before proceeding. A successful add-key exit alone is not
        # evidence that the supplied recovery/machine credential can unlock.
        os.lseek(descriptor, 0, os.SEEK_SET)
        runner.run(
            ("cryptsetup", "open", "--test-passphrase", "--key-slot", str(slot),
             "--key-file", key_path, source),
            pass_fds=(descriptor,), log_output=False, timeout=180,
        )


def preflight_encryption(
    context: InstallContext,
    runner: CommandRunner,
    volumes: tuple[EncryptedVolumeCommandPlan, ...],
) -> None:
    if not volumes:
        if context.encryption_credentials is not None:
            raise ValueError("Disk credentials require an encrypted installation")
        return
    credentials = context.encryption_credentials
    if not isinstance(credentials, EncryptionCredentials):
        raise ValueError("Disk encryption credentials are required before writing the disk")
    keyboard = context.plan.regional.keyboard
    credentials.validate(keyboard_layout=keyboard.layout, keyboard_variant=keyboard.variant)
    runner.require_commands(("cryptsetup", "blkid"))
    for volume in volumes:
        if os.path.lexists(volume.device):
            raise RuntimeError("Installation mapping is already in use: " + volume.device)


def prepare_encrypted_volume(
    context: InstallContext,
    runner: CommandRunner,
    volume: EncryptedVolumeCommandPlan,
) -> None:
    """Create/open immediately before its declared inner filesystem format."""
    if os.path.lexists(volume.device):
        raise RuntimeError("Installation mapping became occupied: " + volume.device)
    if volume.volume_type is EncryptedVolumeType.LUKS2:
        credentials = context.encryption_credentials
        if not isinstance(credentials, EncryptionCredentials):
            raise RuntimeError("Disk encryption credentials are unavailable")
        runner.run(
            ("cryptsetup", "luksFormat", "--batch-mode", "--type", "luks2",
             "--cipher", "aes-xts-plain64", "--key-size", "512",
             *HUMAN_PBKDF, "--key-slot", "0", "--key-file", "-", volume.source),
            input_text=credentials.passphrase, log_output=False, timeout=180,
        )
        _add_key(runner, volume.source, credentials.passphrase,
                 credentials.recovery_key.encode("ascii"), HUMAN_PBKDF, 1)
        non_rotational = is_non_rotational_device(volume.source)
        context.values["root_non_rotational"] = non_rotational
        open_command = ["cryptsetup", "open", "--type", "luks2", "--allow-discards"]
        if non_rotational:
            open_command.extend(("--perf-no_read_workqueue", "--perf-no_write_workqueue"))
        open_command.extend(("--key-file", "-", volume.source, volume.mapper_name))
        runner.run(
            tuple(open_command),
            input_text=credentials.passphrase, log_output=False, timeout=180,
        )
    elif volume.volume_type is EncryptedVolumeType.RANDOM_SWAP:
        # No LUKS header or persistent key: systemd creates a new swap cipher
        # and runs mkswap at every boot. This deliberately excludes hibernation.
        runner.run(
            ("cryptsetup", "open", "--batch-mode", "--type", "plain", "--allow-discards",
             "--cipher", SWAP_CIPHER, "--key-size", SWAP_KEY_BITS,
             "--key-file", "/dev/urandom", volume.source, volume.mapper_name),
            # A previous layout can leave a recognizable signature at this
            # location. The declared inner FORMAT is destructive already;
            # plain-open must not wait for a second, invisible TTY confirmation.
            input_text="", log_output=False, timeout=30,
        )
    else:
        raise ValueError("Unsupported encrypted volume type")
    context.values.setdefault("opened_encrypted_volumes", []).append(volume)


def install_machine_key(
    context: InstallContext, runner: CommandRunner, target: Path,
) -> None:
    """Provision the random slot only after the encrypted target is mounted."""
    credentials = context.encryption_credentials
    if not isinstance(credentials, EncryptionCredentials):
        raise RuntimeError("Disk encryption credentials are unavailable")
    volume = next(item for item in context.values["opened_encrypted_volumes"]
                  if item.volume_type is EncryptedVolumeType.LUKS2)
    directory = target / MACHINE_KEY_PATH.parent
    if directory.is_symlink():
        raise RuntimeError("The target encryption directory must not be a symbolic link")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    key = secrets.token_bytes(64)
    # Refuse inherited identity. CopySystem excludes this directory, so an
    # existing file means this installation step is being replayed incorrectly.
    descriptor = os.open(target / MACHINE_KEY_PATH,
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(key)
            output.flush()
            os.fsync(output.fileno())
        _add_key(runner, volume.source, credentials.passphrase, key, MACHINE_PBKDF, 2)
        keyboard = context.plan.regional.keyboard
        layout_id = format_layout_id(keyboard.layout, keyboard.variant)
        analysis = inspect_passphrase_keymap(
            credentials.passphrase, keyboard.layout, keyboard.variant,
        )
        if analysis.unmappable_chars:
            raise UnmappablePassphraseError(analysis.unmappable_chars)
        roles = dict(password="0", recovery="1", machine="2")
        keyslots = ["0", "1", "2"]
        if analysis.needs_keymap_slot:
            # The keymap slot carries the same human-passphrase entropy as slot 0,
            # so it must keep full HUMAN_PBKDF (Argon2id) rather than PBKDF2.
            _add_key(
                runner, volume.source, credentials.passphrase,
                analysis.us_equivalent.encode("ascii"), HUMAN_PBKDF, 3,
            )
            roles["password_keymap"] = "3"
            keyslots.append("3")
        # LUKS2 owns credential roles, so rolling root back cannot resurrect an
        # obsolete password policy. No secret is stored in this token.
        token = dict(
            type="anduinos-credentials",
            version=2,
            keyslots=keyslots,
            roles=roles,
            keymap_layout=layout_id,
            recovery_format="alpha48",
            pending=None,
        )
        runner.run(
            ("cryptsetup", "token", "import", "--token-id", "0", "--json-file", "-", volume.source),
            input_text=json.dumps(token), log_output=False, timeout=30,
        )
        metadata = runner.run(
            ("cryptsetup", "luksDump", "--dump-json-metadata", volume.source),
            log_output=False, timeout=30,
        )
        if json.loads(metadata.stdout).get("tokens", {}).get("0") != token:
            raise RuntimeError("Could not verify disk credential roles")
    except Exception:
        (target / MACHINE_KEY_PATH).unlink()
        raise
    credentials.clear()
    context.encryption_credentials = None


def close_encrypted_volumes(
    context: InstallContext, runner: CommandRunner, *, strict: bool,
) -> None:
    """Only successful opens from this context are ours to close."""
    for volume in reversed(tuple(context.values.get("opened_encrypted_volumes", []))):
        result = runner.run(("cryptsetup", "close", volume.mapper_name),
                            check=False, timeout=30)
        if result.returncode == 0:
            context.values["opened_encrypted_volumes"].remove(volume)
        elif strict:
            raise RuntimeError("Could not close installation mapping: " + volume.mapper_name)
        else:
            context.log("Installation mapping could not be closed: " + volume.mapper_name)
