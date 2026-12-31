"""Replace managed LUKS credentials without rolling their state back with root.

The LUKS2 token stores roles and one interrupted transaction, never a secret.
A prepare record may be abandoned while the old credential is still intact.
A promoted record is durable evidence that the new slot was tested, so its old
slot can be retired. The machine slot and key never rotate here.
"""

from contextlib import contextmanager
import copy
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from anduinos_secureboot.grub import (
    clear_legacy_unlock_keyboard,
    read_legacy_unlock_keyboard,
)
from anduinos_secureboot.unlock_keymap import (
    MODERN_RECOVERY_KEY_RE,
    detect_system_xkb_layout,
    format_layout_id,
    inspect_passphrase_keymap,
    layout_differs_from_us,
    parse_layout_id,
)

from .encryption import encryption_state

TOKEN_TYPE = "anduinos-credentials"
ROLES = {"password", "recovery", "machine"}
OPTIONAL_ROLES = {"password_keymap"}
ALL_ROLES = ROLES | OPTIONAL_ROLES
RECOVERY_FORMATS = {"hex48", "alpha48"}
SLOT_RE = re.compile(r"[0-9]|[12][0-9]|3[01]")
LAYOUT_ID_RE = re.compile(
    r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,31}"
    r"(?:\([A-Za-z0-9_][A-Za-z0-9_-]{0,31}\)|\+[A-Za-z0-9_][A-Za-z0-9_-]{0,31})?$"
)
HUMAN_PBKDF = (
    "--pbkdf", "argon2id", "--pbkdf-memory", "65536",
    "--pbkdf-parallel", "1", "--iter-time", "1000",
)


class CredentialError(RuntimeError):
    """Only fixed public codes cross the privileged boundary."""

    def __init__(self, code: str, extra: dict | None = None):
        super().__init__(code)
        self.code = code
        self.extra = dict(extra) if extra else {}


@contextmanager
def key_file(value):
    descriptor = os.memfd_create("anduinos-credential", os.MFD_CLOEXEC)
    try:
        os.fchmod(descriptor, 0o600)
        data = value.encode("ascii") if isinstance(value, str) else value
        if os.write(descriptor, data) != len(data):
            raise CredentialError("operation-failed")
        os.lseek(descriptor, 0, os.SEEK_SET)
        yield descriptor, f"/proc/self/fd/{descriptor}"
    finally:
        os.close(descriptor)


class Volume:
    def __init__(self, device, machine):
        self.device = device
        self.machine = machine

    def run(self, arguments, *, data=None, pass_fds=(), accepted=(0,)):
        result = subprocess.run(
            ["cryptsetup", *arguments], input=data, capture_output=True,
            timeout=180, check=False, pass_fds=pass_fds,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"},
        )
        # Cryptsetup output may contain file paths or diagnostic context. It is
        # never forwarded to a desktop dialog or the generic helper log.
        if result.returncode not in accepted:
            raise CredentialError("operation-failed")
        return result

    def header(self):
        result = self.run(["luksDump", "--dump-json-metadata", self.device])
        return json.loads(result.stdout)

    def test(self, slot, value):
        with key_file(value) as (descriptor, name):
            result = self.run(
                ["open", "--type", "luks2", "--test-passphrase", "--key-slot", str(slot),
                 "--key-file", name, self.device],
                pass_fds=(descriptor,), accepted=(0, 2),
            )
        return result.returncode == 0

    def store(self, token_id, token, header):
        # Detect external edits between our commands. Cryptsetup still provides
        # each header operation's own locking; concurrent external editing is
        # not a supported management workflow.
        if self.header() != header:
            raise CredentialError("layout-changed")
        self.run(
            ["token", "import", "--token-id", str(token_id), "--token-replace",
             "--json-file", "-", self.device],
            data=json.dumps(token).encode(),
        )

    def add(self, slot, authentication_slot, current, replacement, *, pbkdf=HUMAN_PBKDF):
        with key_file(replacement) as (descriptor, name):
            self.run(
                ["luksAddKey", "--batch-mode", "--key-file", "-",
                 "--key-slot", str(authentication_slot), "--new-key-slot", str(slot),
                 *pbkdf, self.device, name],
                data=current.encode("ascii"), pass_fds=(descriptor,),
            )

    def remove(self, slot):
        self.run(["luksKillSlot", "--batch-mode", self.device, str(slot)], data=b"")


def current_volume():
    """Bind privileged actions to the actual root and its one LUKS2 parent."""
    root = encryption_state().root
    if root.encrypted is not True or root.filesystem not in {"btrfs", "ext4"}:
        raise CredentialError("unsupported-layout")
    info = os.stat(root.device)
    if not stat.S_ISBLK(info.st_mode):
        raise CredentialError("unsupported-layout")
    node = Path(f"/sys/dev/block/{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}")
    dm_uuid = (node / "dm/uuid").read_text().strip()
    parents = list((node / "slaves").iterdir())
    if not dm_uuid.startswith("CRYPT-LUKS2-") or len(parents) != 1:
        raise CredentialError("unsupported-layout")
    parent = parents[0]
    if not (parent / "partition").exists():
        raise CredentialError("unsupported-layout")
    try:
        descriptor = os.open("/etc/anduinos-luks/machine.key", os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise CredentialError("machine-unavailable") from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
            raise CredentialError("machine-unavailable")
        machine = os.read(descriptor, 65)
    finally:
        os.close(descriptor)
    if len(machine) != 64:
        raise CredentialError("machine-unavailable")
    volume = Volume("/dev/" + parent.name, machine)
    uuid = volume.run(["luksUUID", volume.device]).stdout.decode().strip()
    if not dm_uuid.startswith("CRYPT-LUKS2-" + uuid.replace("-", "") + "-"):
        raise CredentialError("layout-changed")
    return volume


def _valid_slot(value):
    return type(value) is str and bool(SLOT_RE.fullmatch(value))


def _read_legacy_keyboard() -> str:
    try:
        return read_legacy_unlock_keyboard()
    except OSError:
        return ""


def _clear_legacy_keyboard() -> bool:
    if not _read_legacy_keyboard():
        return False
    result = clear_legacy_unlock_keyboard()
    return bool(result.get("cleared"))


def _safe_layout_differs_from_us(layout: str, variant: str = "") -> bool:
    try:
        return layout_differs_from_us(layout, variant)
    except ValueError:
        return False


def _parse_requested_layout(request):
    """Strictly validate an optional desktop-session XKB layout ID from the frontend."""
    if request is None:
        return None
    if not isinstance(request, dict):
        raise CredentialError("invalid-request")
    raw = request.get("keyboard_layout", "")
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str) or not LAYOUT_ID_RE.fullmatch(raw):
        raise CredentialError("invalid-request")
    if "+" in raw and "(" not in raw:
        layout, variant = raw.split("+", 1)
    else:
        layout, variant = parse_layout_id(raw)
    try:
        # Verify the requested layout compiles against installed XKB data.
        layout_differs_from_us(layout, variant)
    except ValueError:
        raise CredentialError("invalid-request") from None
    return layout, variant


def _resolve_target_layout(requested_layout=None):
    legacy_keyboard = _read_legacy_keyboard()
    if requested_layout is not None:
        target_layout, target_variant = requested_layout
        target_layout_id = format_layout_id(target_layout, target_variant)
        return legacy_keyboard, target_layout_id, target_layout, target_variant, target_layout_id
    system_layout, system_variant = detect_system_xkb_layout()
    system_layout_id = format_layout_id(system_layout, system_variant)
    if _safe_layout_differs_from_us(system_layout, system_variant):
        target_layout, target_variant = system_layout, system_variant
    elif legacy_keyboard:
        target_layout, target_variant = parse_layout_id(legacy_keyboard)
    else:
        target_layout, target_variant = system_layout, system_variant
    target_layout_id = format_layout_id(target_layout, target_variant)
    return legacy_keyboard, system_layout_id, target_layout, target_variant, target_layout_id


def managed_token(header):
    tokens = header.get("tokens", {})
    found = [(number, token) for number, token in tokens.items() if token.get("type") == TOKEN_TYPE]
    if not found:
        if tokens:
            raise CredentialError("unsupported-layout")
        return None, None
    if len(found) != 1 or len(tokens) != 1:
        raise CredentialError("unsupported-layout")
    token_id, token = found[0]
    version = token.get("version")
    roles, pending = token.get("roles"), token.get("pending")
    if version == 1:
        if not isinstance(roles, dict) or set(roles) != ROLES:
            raise CredentialError("unsupported-layout")
    elif version == 2:
        if not isinstance(roles, dict) or not (ROLES <= set(roles) <= ALL_ROLES):
            raise CredentialError("unsupported-layout")
        if not isinstance(token.get("keymap_layout", ""), str):
            raise CredentialError("unsupported-layout")
        if token.get("recovery_format") not in RECOVERY_FORMATS:
            raise CredentialError("unsupported-layout")
    else:
        raise CredentialError("unsupported-layout")
    slots = header["keyslots"]
    values = list(roles.values())
    if (any(not _valid_slot(value) for value in values)
            or len(set(values)) != len(values) or not set(values) <= set(slots)):
        raise CredentialError("unsupported-layout")
    allowed = set(values)
    if pending is not None:
        if not isinstance(pending, dict) or set(pending) != {"role", "old", "new", "phase"}:
            raise CredentialError("unsupported-layout")
        role, phase = pending["role"], pending["phase"]
        valid_roles = {"password", "recovery"} if version == 1 else {"password", "recovery", "password_keymap"}
        if role not in valid_roles or phase not in {"prepare", "promote"}:
            raise CredentialError("unsupported-layout")
        old, new = pending["old"], pending["new"]
        if role == "password_keymap":
            if (old is not None and not _valid_slot(old)) or (new is not None and not _valid_slot(new)):
                raise CredentialError("unsupported-layout")
            if (old is None and new is None) or old == new:
                raise CredentialError("unsupported-layout")
            current_role_slot = roles.get("password_keymap")
            protected = set(values) - ({current_role_slot} if current_role_slot is not None else set())
            touched = {slot for slot in (old, new) if slot is not None}
            if touched & protected:
                raise CredentialError("unsupported-layout")
            if phase == "prepare" and (new is None or current_role_slot != old):
                raise CredentialError("unsupported-layout")
            if phase == "promote" and current_role_slot != new:
                raise CredentialError("unsupported-layout")
            allowed.update(touched)
        else:
            if not _valid_slot(old) or not _valid_slot(new):
                raise CredentialError("unsupported-layout")
            protected = set(values) - {roles[role]}
            if (old == new or roles[role] != (old if phase == "prepare" else new)
                    or {old, new} & protected):
                raise CredentialError("unsupported-layout")
            allowed.update((old, new))
    if not set(slots) <= allowed or set(token.get("keyslots", [])) != set(values):
        raise CredentialError("unsupported-layout")
    return token_id, copy.deepcopy(token)


def initialize(volume, current, recovery, authentication="password"):
    """Adopt only the documented initial preview layout, never arbitrary slots.

    Password-authenticated adoption still checks the original emergency key.
    A forgotten-password reset cannot ask for the forgotten password: instead
    verify the emergency key in preview slot 1 and the local machine key in
    slot 2, with no duplicate use in any other slot. The only remaining slot
    is the preview's password slot 0, which the user explicitly replaces.
    """
    header = volume.header()
    token_id, token = managed_token(header)
    if token is not None:
        return token_id, token
    if set(header["keyslots"]) != {"0", "1", "2"}:
        raise CredentialError("unsupported-layout")
    authentication_slot = "1" if authentication == "recovery" else "0"
    error = "wrong-recovery-key" if authentication == "recovery" else "wrong-password"
    if not volume.test(authentication_slot, current):
        raise CredentialError(error)
    if authentication == "password":
        if not recovery:
            raise CredentialError("setup-required")
        if not volume.test("1", recovery):
            raise CredentialError("wrong-recovery-key")
        if volume.test("0", recovery) or volume.test("2", recovery):
            raise CredentialError("unsupported-layout")
    if not volume.test("2", volume.machine):
        raise CredentialError("machine-unavailable")
    if (any(volume.test(slot, current) for slot in ("0", "1", "2") if slot != authentication_slot)
            or any(volume.test(slot, volume.machine) for slot in ("0", "1"))):
        raise CredentialError("unsupported-layout")
    token = dict(type=TOKEN_TYPE, version=1, keyslots=["0", "1", "2"],
                 roles=dict(password="0", recovery="1", machine="2"), pending=None)
    volume.store("0", token, header)
    return "0", token


def save(volume, token_id, token, previous):
    token["keyslots"] = sorted(token["roles"].values(), key=int)
    header = volume.header()
    if managed_token(header) != (token_id, previous):
        raise CredentialError("layout-changed")
    volume.store(token_id, token, header)


def retire(volume, token_id, token, obsolete):
    header = volume.header()
    if managed_token(header) != (token_id, token) or obsolete in token["roles"].values():
        raise CredentialError("layout-changed")
    if obsolete in header["keyslots"]:
        volume.remove(obsolete)


def resume(volume, token_id, token):
    pending = token["pending"]
    if pending is None:
        return
    previous = copy.deepcopy(token)
    header = volume.header()
    if managed_token(header) != (token_id, token):
        raise CredentialError("layout-changed")
    # prepare: the original role is intact; discard only the unfinished new
    # slot. promote: the new role was tested before the durable promotion.
    obsolete = pending["new"] if pending["phase"] == "prepare" else pending["old"]
    if obsolete is not None:
        retire(volume, token_id, token, obsolete)
    token["pending"] = None
    save(volume, token_id, token, previous)


def _upgrade_token_v2(token, *, keymap_layout=None, recovery_format=None):
    token["version"] = 2
    if keymap_layout is not None:
        token["keymap_layout"] = keymap_layout
    elif "keymap_layout" not in token:
        token["keymap_layout"] = ""
    if recovery_format is not None:
        token["recovery_format"] = recovery_format
    elif "recovery_format" not in token:
        token["recovery_format"] = "hex48"


def _sync_keymap_slot(volume, token_id, token, auth_slot, auth_secret, analysis, layout_id):
    """Add, replace, or remove the Argon2id keymap slot across power-loss boundaries."""
    existing = token["roles"].get("password_keymap")
    if analysis.needs_keymap_slot:
        if existing is not None and volume.test(existing, analysis.us_equivalent):
            previous = copy.deepcopy(token)
            _upgrade_token_v2(token, keymap_layout=layout_id)
            if token != previous:
                save(volume, token_id, token, previous)
            return
        header = volume.header()
        if managed_token(header)[1] != token:
            raise CredentialError("layout-changed")
        for slot in header["keyslots"]:
            if slot != existing and volume.test(slot, analysis.us_equivalent):
                raise CredentialError("credential-reused")
        free = next((str(number) for number in range(32) if str(number) not in header["keyslots"]), None)
        if free is None:
            raise CredentialError("no-free-slot")
        previous = copy.deepcopy(token)
        _upgrade_token_v2(token)
        token["pending"] = dict(role="password_keymap", old=existing, new=free, phase="prepare")
        save(volume, token_id, token, previous)
        previous = copy.deepcopy(token)
        # The keymap slot carries the exact same human-passphrase entropy as the
        # primary password slot, so it must keep full HUMAN_PBKDF (Argon2id).
        volume.add(free, auth_slot, auth_secret, analysis.us_equivalent, pbkdf=HUMAN_PBKDF)
        if not volume.test(free, analysis.us_equivalent):
            raise CredentialError("verification-failed")
        token["roles"]["password_keymap"] = free
        token["keymap_layout"] = layout_id
        token["pending"]["phase"] = "promote"
        save(volume, token_id, token, previous)
        previous = copy.deepcopy(token)
        if existing is not None:
            retire(volume, token_id, token, existing)
        token["pending"] = None
        save(volume, token_id, token, previous)
    else:
        if existing is not None:
            previous = copy.deepcopy(token)
            _upgrade_token_v2(token, keymap_layout=layout_id)
            token["roles"].pop("password_keymap")
            token["pending"] = dict(role="password_keymap", old=existing, new=None, phase="promote")
            save(volume, token_id, token, previous)
            previous = copy.deepcopy(token)
            retire(volume, token_id, token, existing)
            token["pending"] = None
            save(volume, token_id, token, previous)
        else:
            previous = copy.deepcopy(token)
            _upgrade_token_v2(token, keymap_layout=layout_id)
            if token != previous:
                save(volume, token_id, token, previous)


def inspect_volume(volume, request=None):
    if request is not None:
        if not isinstance(request, dict) or set(request) - {"keyboard_layout"}:
            raise CredentialError("invalid-request")
    requested_layout = _parse_requested_layout(request)
    header = volume.header()
    _, token = managed_token(header)
    if token is None and set(header["keyslots"]) != {"0", "1", "2"}:
        raise CredentialError("unsupported-layout")
    legacy_keyboard, system_layout_id, target_layout, target_variant, target_layout_id = _resolve_target_layout(
        requested_layout
    )
    token_keymap_layout = token.get("keymap_layout", "") if token is not None else ""
    recovery_format = token.get("recovery_format", "hex48") if token is not None else "hex48"
    differs = _safe_layout_differs_from_us(target_layout, target_variant)
    needs_migration = bool(legacy_keyboard) or (
        differs and token_keymap_layout != target_layout_id
    )
    return {
        "managed": token is not None,
        "pending": token is not None and token["pending"] is not None,
        "has_legacy_boot_keyboard": bool(legacy_keyboard),
        "legacy_boot_keyboard": legacy_keyboard,
        "system_layout": system_layout_id,
        "target_layout": target_layout_id,
        "token_keymap_layout": token_keymap_layout,
        "recovery_format": recovery_format,
        "layout_differs_from_us": differs,
        "needs_keymap_migration": needs_migration,
    }


def migrate_keymap(volume, request):
    required = {"current", "legacy_recovery"}
    if not isinstance(request, dict) or not required <= set(request) or set(request) - required - {"keyboard_layout"}:
        raise CredentialError("invalid-request")
    if any(not isinstance(request[key], str) for key in required):
        raise CredentialError("invalid-request")
    requested_layout = _parse_requested_layout(request)
    current = request["current"]
    if not re.fullmatch(r"[ -~]{8,128}", current) or len(request["legacy_recovery"]) > 128:
        raise CredentialError("invalid-request")
    token_id, token = initialize(volume, current, request["legacy_recovery"], "password")
    if not volume.test(token["roles"]["password"], current):
        raise CredentialError("wrong-password")
    if not volume.test(token["roles"]["machine"], volume.machine):
        raise CredentialError("machine-unavailable")
    for slot in volume.header()["keyslots"]:
        if slot != token["roles"]["password"] and volume.test(slot, current):
            raise CredentialError("unsupported-layout")
    legacy_keyboard, _, target_layout, target_variant, target_layout_id = _resolve_target_layout(
        requested_layout
    )
    analysis = inspect_passphrase_keymap(current, target_layout, target_variant)
    if analysis.unmappable_chars:
        raise CredentialError(
            "unmappable-characters",
            {"unmappable_chars": list(analysis.unmappable_chars)},
        )
    resume(volume, token_id, token)
    _sync_keymap_slot(
        volume, token_id, token, token["roles"]["password"], current,
        analysis, target_layout_id,
    )
    if managed_token(volume.header())[1] != token:
        raise CredentialError("verification-failed")
    cleared = _clear_legacy_keyboard()
    if legacy_keyboard and not cleared:
        raise CredentialError("operation-failed")
    return {
        "migrated": True,
        "layout": target_layout_id,
        "keymap_slot": token["roles"].get("password_keymap"),
        "legacy_keyboard_cleared": cleared,
    }


def change(volume, request):
    required = {"role", "current", "replacement", "legacy_recovery"}
    if (not isinstance(request, dict) or not required <= set(request)
            or set(request) - required - {"authentication", "keyboard_layout"}):
        raise CredentialError("invalid-request")
    role = request["role"]
    if role not in {"password", "recovery"} or any(not isinstance(request[key], str) for key in ("current", "replacement", "legacy_recovery")):
        raise CredentialError("invalid-request")
    authentication = request.get("authentication", "password")
    if (not isinstance(authentication, str) or authentication not in {"password", "recovery"}
            or (authentication == "recovery" and role != "password")):
        raise CredentialError("invalid-request")
    requested_layout = _parse_requested_layout(request)
    current, replacement = request["current"], request["replacement"]
    replacement_ok = (
        bool(re.fullmatch(r"[ -~]{8,128}", replacement))
        if role == "password"
        else bool(MODERN_RECOVERY_KEY_RE.fullmatch(replacement))
    )
    if (not re.fullmatch(r"[ -~]{8,128}", current)
            or not replacement_ok
            or len(request["legacy_recovery"]) > 128):
        raise CredentialError("invalid-request")
    analysis = None
    target_layout_id = ""
    if role == "password":
        _, _, target_layout, target_variant, target_layout_id = _resolve_target_layout(
            requested_layout
        )
        analysis = inspect_passphrase_keymap(replacement, target_layout, target_variant)
        if analysis.unmappable_chars:
            raise CredentialError(
                "unmappable-characters",
                {"unmappable_chars": list(analysis.unmappable_chars)},
            )
    token_id, token = initialize(volume, current, request["legacy_recovery"], authentication)
    if not volume.test(token["roles"][authentication], current):
        raise CredentialError("wrong-recovery-key" if authentication == "recovery" else "wrong-password")
    if not volume.test(token["roles"]["machine"], volume.machine):
        raise CredentialError("machine-unavailable")
    for slot in volume.header()["keyslots"]:
        if slot != token["roles"][authentication] and volume.test(slot, current):
            raise CredentialError("unsupported-layout")
    # Reject credential reuse before any recovery of an interrupted operation.
    existing_keymap = token["roles"].get("password_keymap")
    for slot in volume.header()["keyslots"]:
        if token["pending"] and token["pending"]["phase"] == "prepare" and slot == token["pending"]["new"]:
            continue
        if volume.test(slot, replacement):
            raise CredentialError("credential-reused")
        if analysis is not None and analysis.needs_keymap_slot and slot != existing_keymap:
            if volume.test(slot, analysis.us_equivalent):
                raise CredentialError("credential-reused")
    resume(volume, token_id, token)
    header = volume.header()
    if managed_token(header)[1] != token:
        raise CredentialError("layout-changed")
    free = next((str(number) for number in range(32) if str(number) not in header["keyslots"]), None)
    if free is None:
        raise CredentialError("no-free-slot")
    old = token["roles"][role]
    previous = copy.deepcopy(token)
    token["pending"] = dict(role=role, old=old, new=free, phase="prepare")
    save(volume, token_id, token, previous)
    previous = copy.deepcopy(token)
    # Authentication and replacement are independent roles. Emergency reset
    # authenticates with the recovery slot; only the password slot is retired.
    volume.add(free, token["roles"][authentication], current, replacement)
    if not volume.test(free, replacement):
        raise CredentialError("verification-failed")
    token["roles"][role] = free
    if role == "recovery":
        _upgrade_token_v2(token, recovery_format="alpha48")
    token["pending"]["phase"] = "promote"
    save(volume, token_id, token, previous)
    previous = copy.deepcopy(token)
    retire(volume, token_id, token, old)
    token["pending"] = None
    save(volume, token_id, token, previous)
    if role == "password":
        _sync_keymap_slot(
            volume, token_id, token, token["roles"]["password"], replacement,
            analysis, target_layout_id,
        )
        try:
            _clear_legacy_keyboard()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            pass
    if managed_token(volume.header())[1] != token:
        raise CredentialError("verification-failed")
    return {"changed": role}


def main(operation, stream):
    """Reuse the existing polkit helper; secrets arrive only via bounded stdin."""
    try:
        if operation not in {"inspect", "change", "migrate-keymap"}:
            raise CredentialError("invalid-request")
        descriptor = os.open("/run/lock/anduinos-encryption-credentials.lock",
                             os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(descriptor, "r+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise CredentialError("busy") from None
            volume = current_volume()
            if operation == "inspect":
                raw = stream.readline(1025) if stream is not None else ""
                if len(raw) > 1024:
                    raise CredentialError("invalid-request")
                payload = json.loads(raw) if raw.strip() else None
                result = inspect_volume(volume, payload)
            else:
                raw = stream.readline(8193)
                if not raw or len(raw) > 8192:
                    raise CredentialError("invalid-request")
                payload = json.loads(raw)
                result = change(volume, payload) if operation == "change" else migrate_keymap(volume, payload)
        print(json.dumps(result), flush=True)
        return 0
    except CredentialError as error:
        payload = {"error": error.code, **error.extra}
        print(json.dumps(payload), flush=True)
        return 1
    except Exception:
        code = "operation-failed"
    print(json.dumps({"error": code}), flush=True)
    return 1
