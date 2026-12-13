#!/usr/bin/python3
"""Generate the installed system's optional Intel display boot entry."""

from pathlib import Path
import re
import subprocess


GRUB_SCRIPT = Path("etc/grub.d/11_anduinos_display")
ENTRY_ID = "anduinos-display-compatibility"
PSR_ARGUMENTS = "i915.enable_psr=0 xe.enable_psr=0"
ANDUINOS_BOOT_POLICY_ENGINE = Path(
    "/usr/lib/python3/dist-packages/anduinos_boot_policy.py"
)


def _is_intel_display_device(device: Path) -> bool:
    try:
        vendor = (device / "vendor").read_text().strip()
        device_class = (device / "class").read_text().strip()
    except OSError:
        return False
    return vendor == "0x8086" and device_class.startswith("0x03")


def intel_integrated_graphics_visible(
    pci_devices: Path = Path("/sys/bus/pci/devices"),
) -> bool:
    # CPU-integrated Intel graphics use device 2, function 0 on the root bus.
    # Query PCI identity directly so this also works in Live Safe Graphics.
    return any(
        _is_intel_display_device(device)
        for device in pci_devices.glob("????:00:02.0")
    )


def intel_graphics_visible(
    pci_devices: Path = Path("/sys/bus/pci/devices"),
) -> bool:
    # Match any Intel PCI display controller (integrated graphics or discrete Arc).
    # Query PCI identity directly so this also works in Live Safe Graphics.
    return any(
        _is_intel_display_device(device)
        for device in pci_devices.glob("????:??:??.?")
    )


def display_compatibility_entry(
    linux_entries: str,
    *,
    policy_engine_installed: bool | None = None,
) -> str:
    """Copy the first top-level Linux entry produced by the standard generator."""
    lines = iter(linux_entries.splitlines())
    for line in lines:
        if line.startswith("menuentry ") and line.endswith(" {"):
            break
    else:
        return ""

    body = []
    has_kernel = False
    for line in lines:
        if line == "}":
            break
        command = line.lstrip()
        if command == "savedefault":
            continue
        if re.match(r"linux(?:efi|16)?[ \t]+", command):
            has_kernel = True
            line = re.sub(r"[ \t]+(?:i915|xe)\.enable_psr=[^ \t]+", "", line)
            line = f"{line.rstrip()} {PSR_ARGUMENTS}"
        body.append(line)
    else:
        return ""
    if not has_kernel:
        return ""

    if policy_engine_installed is None:
        policy_engine_installed = ANDUINOS_BOOT_POLICY_ENGINE.is_file()
    # Dual-bootloader compatibility: keep the 5s visible safety fallback on
    # systems running Ubuntu upstream GRUB, while deferring to anduinos-grub's
    # unified boot policy when installed.
    timeout_fallback = (
        ()
        if policy_engine_installed
        else (
            "set timeout_style=menu",
            'if [ "${timeout}" -ge 0 -a "${timeout}" -lt 5 ]; then',
            "  set timeout=5",
            "fi",
        )
    )
    return "\n".join((
        *timeout_fallback,
        "menuentry 'AnduinOS (Display Compatibility)' --class anduinos "
        f"--class gnu-linux --class gnu --class os $menuentry_id_option '{ENTRY_ID}' {{",
        *body,
        "}",
        "",
    ))


if __name__ == "__main__":
    generated = subprocess.run(
        ["/etc/grub.d/10_linux"], check=True, text=True, capture_output=True
    )
    print(display_compatibility_entry(generated.stdout), end="")
