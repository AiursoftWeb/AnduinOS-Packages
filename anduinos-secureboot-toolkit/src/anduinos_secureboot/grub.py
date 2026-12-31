"""Sign pristine package GRUB and deploy through the existing ESP boundary.

No generic signing arguments, certificate generation, fallback-loader writes,
or deletion of firmware trust. Package hooks and interactive repairs share this
implementation. Generated EFI and public certificates are not signing keys.
"""
from contextlib import ExitStack
from dataclasses import replace
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from . import boot_chain, identity
from .defaults import atomic_write, safe_path
from .firmware import probe_firmware
from .inspect import SubprocessRunner
from .model import GrubState, SecureBootStatus

SOURCE_DIRECTORY = Path("/usr/lib/anduinos-grub")
STORE = Path("/var/lib/anduinos-grub")
PROBE = "/usr/libexec/anduinos-grub-probe"
PACKAGES = ("anduinos-grub", "anduinos-shim-signed")


def source_image(runner):
    suffix, _, _ = boot_chain.efi_architecture(runner)
    return SOURCE_DIRECTORY / f"grub{suffix}.efi"


def bootnext_source_image(runner, *, source=None):
    suffix, _, _ = boot_chain.efi_architecture(runner)
    directory = source.parent if source is not None else source_image(runner).parent
    return directory / f"bootnext{suffix}.efi"


def _optional_bootnext_source(runner, *, source=None):
    path = bootnext_source_image(runner, source=source)
    safe_path(path)
    return path if path.is_file() else None


def shim_companions(runner):
    suffix, _, _ = boot_chain.efi_architecture(runner)
    return {f"shim{suffix}.efi": Path(f"/usr/lib/shim/shim{suffix}.efi.signed.latest"),
            f"mm{suffix}.efi": Path(f"/usr/lib/shim/mm{suffix}.efi")}


def _native_architecture(runner):
    suffix, platform, _ = boot_chain.efi_architecture(runner)
    return "amd64" if suffix == "x64" else platform


def old_packages(runner):
    architecture = _native_architecture(runner)
    packages = {
        "grub-common",
        "grub2-common",
        "grub-efi",
        "grub-theme-starfield",
        "shim-signed",
        "shim",
        "shim-dbg",
    }
    packages.update(
        f"grub-efi-{architecture}{ending}"
        for ending in ("", "-bin", "-unsigned", "-signed", "-dbg")
    )
    if architecture == "amd64":
        packages.update(
            ("grub-pc", "grub-pc-bin", "grub-pc-dbg", "grub-gfxpayload-lists", "grub2")
        )
    return packages


def _normalize_removal(package, architecture):
    suffix = f":{architecture}"
    return package[:-len(suffix)] if package.endswith(suffix) else package


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def packages_installed(runner):
    return all(runner.run(["dpkg-query", "--show", "--showformat=${db:Status-Status}", package]).stdout.strip()
               == "installed" for package in PACKAGES)


def signing_material(runner, *, first_install=False):
    evidence = probe_firmware(run=lambda command, **kwargs: runner.run(command))
    if evidence.status is SecureBootStatus.UNKNOWN:
        raise ValueError("Secure Boot state could not be determined")
    key, cert = identity.selected_paths(runner=runner)
    safe_path(key)
    safe_path(cert)
    identity.check_unified_pair(key, cert, runner.run)
    if (evidence.status is SecureBootStatus.ENABLED and not first_install
            and identity.enrollment_state(cert, runner) != "enrolled"):
        raise ValueError("Enroll the unified certificate before replacing the bootloader")
    return key, cert


def package_payload(path, runner, owners, *, _verified_packages=None):
    """Refuse locally modified inputs; verify only the immutable EFI payload."""
    safe_path(path)
    owner = boot_chain.command(runner, ["dpkg-query", "--search", str(path)]).strip()
    if "\n" in owner or ": /" not in owner:
        raise ValueError(f"Ambiguous package ownership: {path}")
    package = owner.split(": /", 1)[0]
    if package.split(":")[0] not in owners:
        raise ValueError(f"Unexpected bootloader payload owner: {path}")
    if _verified_packages is not None and package in _verified_packages:
        checked = _verified_packages[package]
    else:
        checked = runner.run(["dpkg", "--verify", package], timeout=90)
        if _verified_packages is not None:
            _verified_packages[package] = checked
    if checked.returncode:
        detail = (checked.stderr or checked.stdout).strip()
        suffix = f": {detail}" if detail else f" (exit {checked.returncode})"
        raise ValueError(f"Bootloader package verification failed for {package}{suffix}")
    if any(str(path) in line for line in checked.stdout.splitlines()):
        raise ValueError(f"Package bootloader payload was modified: {path}")
    if not path.is_file():
        raise ValueError(f"Bootloader payload is missing: {path}")


def verify_signature(image, certificate, runner):
    with tempfile.TemporaryDirectory(prefix="anduinos-grub-verify-") as directory:
        pem = Path(directory) / "certificate.pem"
        boot_chain.command(runner, ["openssl", "x509", "-inform", "DER", "-in",
                                   str(certificate), "-out", str(pem)])
        boot_chain.command(runner, ["sbverify", "--cert", str(pem), str(image)])
    _, _, machine = boot_chain.efi_architecture(runner)
    boot_chain.verify_image(image, machine, runner)


def _companion_record_matches(recorded, name, source, signed):
    companions = recorded.get("companions")
    if not isinstance(companions, dict):
        return False
    entry = companions.get(name)
    return (isinstance(entry, dict)
            and entry.get("source_sha256") == digest(source)
            and entry.get("image_sha256") == digest(signed))


def prepare_image(runner, *, first_install=False, source=None, store=STORE):
    source = source if source is not None else source_image(runner)
    suffix, _, _ = boot_chain.efi_architecture(runner)
    key, certificate = signing_material(runner, first_install=first_install)
    verified_packages = {}
    package_payload(source, runner, {"anduinos-grub"}, _verified_packages=verified_packages)
    bootnext_src = _optional_bootnext_source(runner, source=source)
    if bootnext_src is not None:
        package_payload(bootnext_src, runner, {"anduinos-grub"}, _verified_packages=verified_packages)
    safe_path(store)
    store.mkdir(parents=True, exist_ok=True, mode=0o755)
    image, public = store / f"grub{suffix}.efi", store / "certificate.der"
    manifest = store / "image.json"
    bootnext_image = store / bootnext_src.name if bootnext_src is not None else None
    expected = {"source_sha256": digest(source), "certificate_sha256": digest(certificate)}
    for path in (image, public, manifest, *(p for p in (bootnext_image,) if p is not None)):
        safe_path(path)
    cached = False
    if image.is_file() and public.is_file() and manifest.is_file():
        try:
            recorded = json.loads(manifest.read_text())
            cached = (isinstance(recorded, dict)
                      and all(recorded.get(k) == v for k, v in expected.items())
                      and recorded.get("image_sha256") == digest(image)
                      and digest(public) == expected["certificate_sha256"])
            if cached and bootnext_src is not None:
                cached = (bootnext_image.is_file()
                          and _companion_record_matches(recorded, bootnext_image.name, bootnext_src, bootnext_image))
            elif cached and recorded.get("companions"):
                cached = False
            if cached:
                verify_signature(image, certificate, runner)
                if bootnext_image is not None:
                    verify_signature(bootnext_image, certificate, runner)
        except (OSError, ValueError):
            # Only derived cache validation is recoverable. Authority and
            # pristine package checks above must still fail before signing.
            cached = False
    if cached:
        _compatibility_image(image, runner)
        return image
    # Sign only package-owned pristine templates. Never bless an ESP file.
    with tempfile.TemporaryDirectory(prefix=".candidate-", dir=store) as directory:
        candidate = Path(directory) / image.name
        pem = Path(directory) / "certificate.pem"
        boot_chain.command(runner, ["openssl", "x509", "-inform", "DER", "-in",
                                   str(certificate), "-out", str(pem)])
        boot_chain.command(runner, ["sbsign", "--key", str(key), "--cert", str(pem),
                                   "--output", str(candidate), str(source)])
        verify_signature(candidate, certificate, runner)
        image_bytes = candidate.read_bytes()
        expected["image_sha256"] = hashlib.sha256(image_bytes).hexdigest()
        bootnext_bytes = None
        if bootnext_src is not None:
            bn_candidate = Path(directory) / bootnext_image.name
            boot_chain.command(runner, ["sbsign", "--key", str(key), "--cert", str(pem),
                                       "--output", str(bn_candidate), str(bootnext_src)])
            verify_signature(bn_candidate, certificate, runner)
            bootnext_bytes = bn_candidate.read_bytes()
            expected["companions"] = {
                bootnext_image.name: {
                    "source_sha256": digest(bootnext_src),
                    "image_sha256": hashlib.sha256(bootnext_bytes).hexdigest(),
                },
            }
        atomic_write(image, image_bytes, 0o644)
        if bootnext_image is not None and bootnext_bytes is not None:
            atomic_write(bootnext_image, bootnext_bytes, 0o644)
        atomic_write(public, certificate.read_bytes(), 0o644)
        atomic_write(manifest, json.dumps(expected).encode(), 0o644)
    # Compatibility with grub-install's --uefi-secure-boot and the installer.
    _compatibility_image(image, runner)
    return image


def _compatibility_image(image, runner):
    suffix, platform, _ = boot_chain.efi_architecture(runner)
    compatibility = Path(f"/usr/lib/grub/{platform}-efi-signed")
    safe_path(compatibility)
    compatibility.mkdir(parents=True, exist_ok=True, mode=0o755)
    destination = compatibility / f"grub{suffix}.efi.signed"
    safe_path(destination)
    atomic_write(destination, image.read_bytes(), 0o644)


def payloads(runner):
    image = prepare_image(runner)
    _, _, machine = boot_chain.efi_architecture(runner)
    items = {image.name: image}
    bootnext_src = _optional_bootnext_source(runner)
    if bootnext_src is not None:
        bootnext = image.parent / bootnext_src.name
        safe_path(bootnext)
        boot_chain.verify_image(bootnext, machine, runner)
        items[bootnext.name] = bootnext
    companions = shim_companions(runner)
    for path in companions.values():
        package_payload(path, runner, {"anduinos-shim-signed"})
        boot_chain.verify_image(path, machine, runner)
    return {**items, **companions}, machine


def _first_install_certificate(runner):
    certificate = identity.LEGACY_CERTIFICATE
    if identity.current_identity(identity.ROOT):
        _, certificate = identity.selected_paths(identity.ROOT, runner=runner)
    return certificate


def deploy_first_install_companions(runner, esp=boot_chain.ESP, *, store=STORE):
    """Deploy signed GRUB companion EFI images that grub-install does not copy."""
    bootnext_src = _optional_bootnext_source(runner)
    if bootnext_src is None:
        return
    package_payload(bootnext_src, runner, {"anduinos-grub"})
    certificate = _first_install_certificate(runner)
    signed = store / bootnext_src.name
    manifest = store / "image.json"
    safe_path(signed)
    safe_path(manifest)
    if not signed.is_file() or not manifest.is_file():
        raise ValueError(f"Signed BootNext helper has not been prepared: {signed}")
    recorded = json.loads(manifest.read_text())
    if (not isinstance(recorded, dict)
            or recorded.get("certificate_sha256") != digest(certificate)
            or not _companion_record_matches(recorded, signed.name, bootnext_src, signed)):
        raise ValueError("Prepared BootNext helper does not match the installed package")
    verify_signature(signed, certificate, runner)
    vendor = esp / "EFI/AnduinOS"
    safe_path(vendor)
    if not vendor.is_dir():
        raise ValueError(f"AnduinOS EFI directory is missing: {vendor}")
    destination = vendor / signed.name
    safe_path(destination)
    if destination.exists() and not destination.is_file():
        raise ValueError(f"Unsafe EFI destination: {destination}")
    with tempfile.TemporaryDirectory(prefix=".bootnext-", dir=vendor) as directory:
        staged = Path(directory) / signed.name
        shutil.copyfile(signed, staged)
        verify_signature(staged, certificate, runner)
        with staged.open("rb") as stream:
            os.fsync(stream.fileno())
        staged.replace(destination)
    descriptor = os.open(vendor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    boot_chain.command(runner, ["sync", "-f", str(esp)])


def verify_first_install(runner, esp=boot_chain.ESP):
    """Read back the installed vendor chain before requesting MOK enrollment.

    Fresh targets use the installer's legacy identity, even before enrollment.
    Rescue of an existing managed target uses its selected signing identity.
    Neither path signs again or resolves the Live system's BootCurrent.
    """
    suffix, _, machine = boot_chain.efi_architecture(runner)
    vendor = esp / "EFI/AnduinOS"
    safe_path(vendor)
    source = source_image(runner)
    if source.parent.exists():
        verified_packages = {}
        package_payload(source, runner, {"anduinos-grub"}, _verified_packages=verified_packages)
        deployed = vendor / f"grub{suffix}.efi"
        safe_path(deployed)
        certificate = _first_install_certificate(runner)
        verify_signature(deployed, certificate, runner)
        bootnext_src = _optional_bootnext_source(runner, source=source)
        if bootnext_src is not None:
            package_payload(bootnext_src, runner, {"anduinos-grub"}, _verified_packages=verified_packages)
            deployed_bootnext = vendor / bootnext_src.name
            safe_path(deployed_bootnext)
            verify_signature(deployed_bootnext, certificate, runner)
            prepared_bootnext = STORE / bootnext_src.name
            if prepared_bootnext.is_file() and not prepared_bootnext.is_symlink():
                if digest(deployed_bootnext) != digest(prepared_bootnext):
                    raise ValueError(f"Installed BootNext helper differs from prepared image: {deployed_bootnext}")
        sources = shim_companions(runner)
        for path in sources.values():
            package_payload(path, runner, {"anduinos-shim-signed"}, _verified_packages=verified_packages)
    else:
        # Preserve installations using the official Ubuntu signed GRUB.
        sources, machine = boot_chain.payloads(runner)
    for name, source in sources.items():
        deployed = vendor / name
        safe_path(deployed)
        if deployed.read_bytes() != source.read_bytes():
            raise ValueError(f"Installed EFI image differs from its package payload: {deployed}")
        boot_chain.verify_image(deployed, machine, runner)


def read_legacy_unlock_keyboard(esp=boot_chain.ESP) -> str:
    """Return the legacy 5th-argument GRUB keyboard ID on ESP, or '' if absent."""
    stub_path = esp / "EFI/AnduinOS/grub.cfg"
    try:
        if stub_path.is_symlink() or not stub_path.is_file():
            return ""
        lines = [line.strip() for line in stub_path.read_text(encoding="utf-8", errors="ignore").splitlines() if line.strip()]
    except OSError:
        return ""
    if len(lines) != 1:
        return ""
    parts = lines[0].split()
    if len(parts) == 6 and parts[0] == "anduinos_unlock" and re.fullmatch(r"[a-z]{2}", parts[5]):
        return parts[5]
    return ""


def clear_legacy_unlock_keyboard(runner=None, esp=boot_chain.ESP):
    """Remove any legacy $5 GRUB keyboard argument from the local ESP stubs."""
    from .operations import LOCK_FILE

    if os.geteuid() != 0:
        raise PermissionError("Boot keyboard settings require authorization")
    runner = runner or SubprocessRunner()
    with ExitStack() as stack:
        lock = stack.enter_context(LOCK_FILE.open("a+"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name in ("lock-frontend", "lock"):
            package_lock = stack.enter_context(open(f"/var/lib/dpkg/{name}", "r+"))
            fcntl.lockf(package_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        target = boot_chain.resolve_target(runner, esp)
        vendor = boot_chain.vendor_path(esp, target.entry)
        path = vendor / "grub.cfg"
        safe_path(path)
        uuid, prefix, outer, recovery, current = boot_chain.verify_local_esp_binding(
            runner, esp, target.device, path,
        )
        if not outer or not path.read_text().lstrip().startswith("anduinos_unlock "):
            return {"had_legacy_keyboard": False, "cleared": False}
        if not current:
            return {"had_legacy_keyboard": False, "cleared": False}
        suffix, _, _ = boot_chain.efi_architecture(runner)
        deployed = vendor / f"grub{suffix}.efi"
        safe_path(deployed)
        _, certificate = signing_material(runner)
        verify_signature(deployed, certificate, runner)
        fallback = boot_chain.owned_fallback(
            runner, esp, target, shim_companions(runner)[f"shim{suffix}.efi"],
        )
        updates = {path: path.read_bytes()}
        if fallback is not None:
            alternate = fallback / deployed.name
            safe_path(alternate)
            if alternate.read_bytes() != deployed.read_bytes():
                raise ValueError("The portable GRUB needs deployment before changing its keyboard layout")
            fallback_config = fallback / "grub.cfg"
            safe_path(fallback_config)
            updates[fallback_config] = fallback_config.read_bytes()
        replacement = boot_chain.graphical_grub_configuration(
            updates[path].decode(), uuid, prefix, outer, recovery, keyboard="",
        ).encode()
        written = []
        try:
            for destination in updates:
                if destination.read_bytes() != updates[destination]:
                    raise ValueError("EFI configuration changed during keyboard migration")
                written.append(destination)
                atomic_write(destination, replacement, 0o644)
            boot_chain.command(runner, ["sync", "-f", str(esp)])
        except (OSError, ValueError, subprocess.TimeoutExpired):
            for destination in written:
                atomic_write(destination, updates[destination], 0o644)
            boot_chain.command(runner, ["sync", "-f", str(esp)])
            raise
        return {"had_legacy_keyboard": True, "cleared": True}


def unlock_keyboard_settings(layout=None, runner=None, esp=boot_chain.ESP):
    """Legacy entrypoint: only reading or clearing $5 is permitted; new $5 writes are refused."""
    if os.geteuid() != 0:
        raise PermissionError("Boot keyboard settings require authorization")
    if layout is not None:
        if layout != "":
            raise ValueError("Legacy GRUB keyboard layout selection is no longer supported")
        clear_legacy_unlock_keyboard(runner=runner, esp=esp)
        return {"selected": "", "layouts": {}}
    return {"selected": read_legacy_unlock_keyboard(esp=esp), "layouts": {}}


def _ensure_unlock_env(directories, runner, esp):
    """Create blank 1024-byte unlock-grubenv files where missing (never overwrites)."""
    created = False
    blank = boot_chain.format_grubenv({})
    for directory in directories:
        env_path = directory / boot_chain.UNLOCK_ENV_NAME
        safe_path(env_path)
        if env_path.exists():
            if not env_path.is_file():
                raise ValueError(f"Unsafe unlock environment path: {env_path}")
            continue
        atomic_write(env_path, blank, 0o644)
        created = True
    if created:
        boot_chain.command(runner, ["sync", "-f", str(esp)])


def unlock_display_settings(mode=None, runner=None, esp=boot_chain.ESP):
    """Read or update the boot unlock display mode (graphical or text) on the local ESP."""
    from .operations import LOCK_FILE

    if os.geteuid() != 0:
        raise PermissionError("Boot unlock display settings require authorization")
    if mode is not None and mode not in boot_chain.UNLOCK_DISPLAY_MODES:
        raise ValueError("Unsupported boot unlock display mode")
    runner = runner or SubprocessRunner()
    with ExitStack() as stack:
        lock = stack.enter_context(LOCK_FILE.open("a+"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if mode is not None:
            for name in ("lock-frontend", "lock"):
                package_lock = stack.enter_context(open(f"/var/lib/dpkg/{name}", "r+"))
                fcntl.lockf(package_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        target = boot_chain.resolve_target(runner, esp)
        vendor = boot_chain.vendor_path(esp, target.entry)
        path = vendor / "grub.cfg"
        safe_path(path)
        _, _, outer, _, _ = boot_chain.verify_local_esp_binding(
            runner, esp, target.device, path,
        )
        if not outer:
            raise ValueError("This system does not use encrypted GRUB")
        suffix, _, _ = boot_chain.efi_architecture(runner)
        deployed = vendor / f"grub{suffix}.efi"
        safe_path(deployed)
        has_env_support = b"unlock-grubenv" in deployed.read_bytes()
        env_path = vendor / boot_chain.UNLOCK_ENV_NAME
        safe_path(env_path)
        try:
            env_values = boot_chain.read_unlock_env(env_path)
        except ValueError:
            env_values = {}
        current = "text" if env_values.get("anduinos_unlock_mode") == "text" else "graphical"
        if mode is None:
            return {
                "mode": current,
                "supported": has_env_support,
                "modes": list(boot_chain.UNLOCK_DISPLAY_MODES),
            }
        if not has_env_support:
            raise ValueError("Install the GRUB update before changing the boot unlock display mode")
        _, certificate = signing_material(runner)
        verify_signature(deployed, certificate, runner)
        fallback = boot_chain.owned_fallback(
            runner, esp, target, shim_companions(runner)[f"shim{suffix}.efi"],
        )
        targets = [env_path]
        if fallback is not None:
            alternate = fallback / deployed.name
            safe_path(alternate)
            if alternate.read_bytes() != deployed.read_bytes():
                raise ValueError("The portable GRUB needs deployment before changing its unlock display mode")
            fallback_env = fallback / boot_chain.UNLOCK_ENV_NAME
            safe_path(fallback_env)
            targets.append(fallback_env)
        previous = {
            destination: (destination.read_bytes() if destination.exists() else None)
            for destination in targets
        }
        replacement = boot_chain.format_grubenv({"anduinos_unlock_mode": mode})
        written = []
        try:
            for destination in targets:
                current_bytes = destination.read_bytes() if destination.exists() else None
                if current_bytes != previous[destination]:
                    raise ValueError("EFI unlock configuration changed during display setup")
                written.append(destination)
                atomic_write(destination, replacement, 0o644)
            boot_chain.command(runner, ["sync", "-f", str(esp)])
        except (OSError, ValueError, subprocess.TimeoutExpired):
            for destination in written:
                if previous[destination] is None:
                    destination.unlink(missing_ok=True)
                else:
                    atomic_write(destination, previous[destination], 0o644)
            boot_chain.command(runner, ["sync", "-f", str(esp)])
            raise
        return {
            "mode": mode,
            "supported": True,
            "modes": list(boot_chain.UNLOCK_DISPLAY_MODES),
        }


def deploy(runner, *, package_transaction=False, esp=boot_chain.ESP):
    signing_material(runner)
    if not packages_installed(runner):
        raise ValueError("Install both AnduinOS bootloader packages first")
    target = boot_chain.resolve_target(runner, esp)
    vendor = boot_chain.vendor_path(esp, target.entry)
    safe_path(STORE)
    STORE.mkdir(parents=True, exist_ok=True, mode=0o755)
    backup = Path(tempfile.mkdtemp(prefix="boot-", dir=STORE))
    # Durable recovery artifacts precede every ESP mutation; no private key.
    for path in vendor.iterdir():
        if path.is_file() and not path.is_symlink():
            atomic_write(backup / path.name, path.read_bytes(), 0o600)
    suffix, _, _ = boot_chain.efi_architecture(runner)
    fallback = boot_chain.owned_fallback(runner, esp, target, shim_companions(runner)[f"shim{suffix}.efi"])
    if fallback is not None:
        (backup / "fallback").mkdir(mode=0o700)
        for name in (f"BOOT{suffix.upper()}.EFI", f"grub{suffix}.efi", f"bootnext{suffix}.efi", f"mm{suffix}.efi", "grub.cfg", boot_chain.UNLOCK_ENV_NAME):
            path = fallback / name
            if path.is_file() and not path.is_symlink():
                atomic_write(backup / "fallback" / name, path.read_bytes(), 0o600)
    atomic_write(backup / "nvram.txt", target.nvram.encode(), 0o600)
    boot_chain.prepare_boot_chain(runner, esp, payload_loader=payloads,
                                  package_transaction=package_transaction)
    cfg = vendor / "grub.cfg"
    if cfg.is_file() and not cfg.is_symlink() and cfg.read_text().lstrip().startswith("anduinos_unlock "):
        env_dirs = [vendor]
        if fallback is not None:
            env_dirs.append(fallback)
        _ensure_unlock_env(env_dirs, runner, esp)
    inspected = inspect_grub(runner, privileged=True, esp=esp)
    if inspected.deployment != "ready" or inspected.signature != "valid":
        raise ValueError("Bootloader deployment could not be verified: " + inspected.detail)


def inspect_active_chain(runner, esp):
    """Verify installed EFI files without depending on cache JSON or a new key.

    Only certificates confirmed enrolled in MOK can authenticate GRUB. The
    compatibility certificate preserves old trust during enrollment; the cache
    certificate can preserve it after signing defaults have moved to a new key.
    This does not certify the next kernel or firmware CA configuration.
    """
    try:
        suffix, _, machine = boot_chain.efi_architecture(runner)
        target = boot_chain.resolve_target(runner, esp)
        vendor = boot_chain.vendor_path(esp, target.entry)
        if target.entry.loader.lower() != rf"\EFI\{vendor.name}\shim{suffix}.efi".lower():
            return "untrusted", "The boot entry does not use the native AnduinOS shim"
        companions = shim_companions(runner)
        for source in companions.values():
            package_payload(source, runner, {"anduinos-shim-signed"})
            boot_chain.verify_image(source, machine, runner)
        certificates = []
        for certificate in (identity.LEGACY_CERTIFICATE, STORE / "certificate.der"):
            if certificate.is_file() and not certificate.is_symlink():
                safe_path(certificate)
                if identity.enrollment_state(certificate, runner) == "enrolled":
                    text = boot_chain.command(runner, ["openssl", "x509", "-inform", "DER",
                                                       "-in", str(certificate), "-noout", "-text"])
                    if identity.certificate_purpose(text) == "unified":
                        certificates.append(certificate)
        if not certificates:
            return "unknown", "No enrolled certificate is available to verify the installed GRUB"
        directories = [vendor]
        fallback = boot_chain.owned_fallback(runner, esp, target, companions[f"shim{suffix}.efi"])
        if fallback is not None:
            directories.append(fallback)
        def verify_enrolled(path):
            for certificate in certificates:
                try:
                    verify_signature(path, certificate, runner)
                    return True
                except ValueError:
                    continue
            return False

        for directory in directories:
            for name, source in companions.items():
                path = directory / (f"BOOT{suffix.upper()}.EFI" if directory == fallback and name.startswith("shim") else name)
                if path.is_symlink() or not path.is_file() or path.read_bytes() != source.read_bytes():
                    return "untrusted", f"Installed shim companion differs from its trusted package: {path}"
            image = directory / f"grub{suffix}.efi"
            if image.is_symlink() or not image.is_file():
                return "untrusted", f"Installed GRUB is missing or redirected: {image}"
            if not verify_enrolled(image):
                return "untrusted", f"Installed GRUB cannot be verified with an enrolled certificate: {image}"
            bootnext = directory / f"bootnext{suffix}.efi"
            if bootnext.exists() or bootnext.is_symlink():
                if bootnext.is_symlink() or not bootnext.is_file():
                    return "untrusted", f"Installed BootNext helper is redirected: {bootnext}"
                if not verify_enrolled(bootnext):
                    return "untrusted", f"Installed BootNext helper cannot be verified with an enrolled certificate: {bootnext}"
        return "trusted", ""
    except (OSError, ValueError, KeyError, TypeError) as error:
        return "unknown", str(error)


def inspect_grub(runner=None, *, privileged=False, esp=boot_chain.ESP):
    """Prepared-file verification and actual ESP verification stay distinct."""
    runner = runner or SubprocessRunner()
    try:
        suffix, _, machine = boot_chain.efi_architecture(runner)
    except ValueError as error:
        return GrubState(supported=False, detail=str(error))
    if not packages_installed(runner):
        return GrubState(detail="AnduinOS GRUB and shim are not installed")
    if os.geteuid() != 0 and not privileged:
        result = runner.run(["pkexec", "--disable-internal-agent", PROBE], timeout=60)
        try:
            if result.returncode:
                raise ValueError(result.stderr.strip() or "Bootloader inspection was not authorized")
            data = json.loads(result.stdout)
            return GrubState(**data)
        except (ValueError, TypeError):
            return GrubState(installed=True, detail="Bootloader inspection could not be completed")
    active_chain, active_detail = inspect_active_chain(runner, esp)
    state = GrubState(installed=True, active_chain=active_chain, active_detail=active_detail)
    try:
        source = source_image(runner)
        signed, certificate = STORE / f"grub{suffix}.efi", STORE / "certificate.der"
        package_payload(source, runner, {"anduinos-grub"})
        bootnext_src = _optional_bootnext_source(runner, source=source)
        if bootnext_src is not None:
            package_payload(bootnext_src, runner, {"anduinos-grub"})
        if not signed.is_file() or not certificate.is_file():
            return replace(state, detail="The package GRUB has not been signed")
        verify_signature(signed, certificate, runner)
        state = replace(state, signature="valid", enrollment=identity.enrollment_state(certificate, runner))
        _, selected_certificate = identity.selected_paths(runner=runner)
        if not selected_certificate.is_file() or digest(selected_certificate) != digest(certificate):
            return replace(state, deployment="pending", detail="GRUB needs signing with the current unified certificate")
        recorded = json.loads((STORE / "image.json").read_text())
        if (not isinstance(recorded, dict)
                or recorded.get("source_sha256") != digest(source)
                or recorded.get("image_sha256") != digest(signed)
                or recorded.get("certificate_sha256") != digest(certificate)):
            return replace(state, deployment="pending", detail="A bootloader update needs signing and deployment")
        signed_bootnext = None
        if bootnext_src is not None:
            signed_bootnext = STORE / bootnext_src.name
            if (not signed_bootnext.is_file()
                    or not _companion_record_matches(recorded, signed_bootnext.name, bootnext_src, signed_bootnext)):
                return replace(state, deployment="pending", detail="A bootloader update needs signing and deployment")
            verify_signature(signed_bootnext, certificate, runner)
        target = boot_chain.resolve_target(runner, esp)
        vendor = boot_chain.vendor_path(esp, target.entry)
        if "\\shim" not in target.entry.loader.lower():
            return replace(state, deployment="pending", detail="The boot entry does not use shim")
        if target.entry.loader.lower() != rf"\EFI\{vendor.name}\shim{suffix}.efi".lower():
            return replace(state, deployment="pending", detail="Boot entry architecture does not match the installed system")
        deployed = vendor / f"grub{suffix}.efi"
        verify_signature(deployed, certificate, runner)
        if digest(deployed) != digest(signed):
            return replace(state, deployment="pending", detail="The signed GRUB has not been deployed")
        if signed_bootnext is not None:
            deployed_bootnext = vendor / signed_bootnext.name
            if deployed_bootnext.is_symlink() or not deployed_bootnext.is_file():
                return replace(state, deployment="pending", detail="The signed BootNext helper has not been deployed")
            verify_signature(deployed_bootnext, certificate, runner)
            if digest(deployed_bootnext) != digest(signed_bootnext):
                return replace(state, deployment="pending", detail="The signed BootNext helper has not been deployed")
        for name, source in shim_companions(runner).items():
            package_payload(source, runner, {"anduinos-shim-signed"})
            boot_chain.verify_image(source, machine, runner)
            if (vendor / name).read_bytes() != source.read_bytes():
                return replace(state, deployment="pending", detail="The official shim companions need deployment")
        sources = {signed.name: signed, **shim_companions(runner)}
        if signed_bootnext is not None:
            sources[signed_bootnext.name] = signed_bootnext
        fallback = boot_chain.owned_fallback(runner, esp, target, sources[f"shim{suffix}.efi"])
        if fallback is not None:
            for name, source in sources.items():
                path = fallback / (f"BOOT{suffix.upper()}.EFI" if name.startswith("shim") else name)
                if path.is_symlink() or not path.is_file() or path.read_bytes() != source.read_bytes():
                    return replace(state, deployment="pending", detail="The portable bootloader needs deployment")
        return replace(state, deployment="ready")
    except (OSError, ValueError, KeyError, TypeError) as error:
        return replace(state, detail=str(error))


def install_packages(run):
    from .operations import CallableRunner, OperationResult, StepResult
    runner = CallableRunner(run)
    signing_material(runner)
    architecture = _native_architecture(runner)
    allowed_removals = old_packages(runner)
    boot_chain.resolve_target(runner)
    # Protected Ubuntu boot packages need an explicit removal request, even
    # when a compatible provider conflicts with them. Request only real,
    # currently installed packages, not virtual names provided by our new one.
    old = [package + "-" for package in sorted(allowed_removals)
           if runner.run(["dpkg-query", "--show", "--showformat=${db:Status-Status}", package]).stdout.strip() == "installed"]
    selection = [*PACKAGES, *old]
    simulation = boot_chain.command(runner, ["apt-get", "--simulate", "--allow-remove-essential", "--no-install-recommends", "install", *selection])
    removals = {_normalize_removal(package, architecture)
                for package in re.findall(r"^Remv\s+(\S+)", simulation, re.MULTILINE)}
    if removals - allowed_removals:
        raise ValueError("Bootloader replacement would remove unrelated packages: " + ", ".join(sorted(removals - allowed_removals)))
    # Ubuntu marks shim Protected. Permit that exact, prechecked replacement;
    # unrelated essential/system removals are rejected by the simulation above.
    completed = run(["apt-get", "-y", "--allow-remove-essential", "--no-install-recommends", "install", *selection], timeout=1800)
    result = OperationResult("install-bootloader")
    result.steps["packages"] = StepResult("success" if completed.returncode == 0 else "failed",
                                        "\n".join(output.strip() for output in
                                                  (completed.stdout, completed.stderr) if output.strip()))
    return result


def update_main(arguments):
    from .operations import LOCK_FILE
    if os.geteuid() != 0 or arguments not in (
        ["check"], ["prepare"], ["deploy"], ["package-deploy"],
        ["first-install"], ["first-install-companions"], ["first-install-check"],
    ):
        return 64
    runner = SubprocessRunner()
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if arguments == ["check"]:
            signing_material(runner)
            boot_chain.resolve_target(runner)
        elif arguments in (["prepare"], ["first-install"]):
            prepare_image(runner, first_install=arguments == ["first-install"])
        elif arguments == ["first-install-companions"]:
            deploy_first_install_companions(runner)
        elif arguments == ["first-install-check"]:
            verify_first_install(runner)
        else:
            # Rootfs assembly installs payloads only; the installer signs after
            # generating its per-target certificate, before grub-install.
            if arguments == ["package-deploy"] and not (Path("/boot/grub/grub.cfg").is_file() and os.path.ismount("/boot/efi")):
                return 0
            if arguments == ["package-deploy"] and not packages_installed(runner):
                return 0
            deploy(runner, package_transaction=arguments == ["package-deploy"])
    return 0
