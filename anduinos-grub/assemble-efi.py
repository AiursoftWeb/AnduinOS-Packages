"""Reassemble Ubuntu's EFI baseline and pre-decryption UI, on either host ISA.

grub-mkimage performs all linking. Keeping Ubuntu's actual module list, font
and SBAT avoids a version-pinned duplicate recipe.
"""
import csv
import io
from pathlib import Path
import re
import struct
import subprocess
import sys
import tarfile


REQUIRED_VERIFY_MODULES = {
    "peimage",
    "pgp",
    "hashsum",
    "sleep",
    "gcry_rsa",
    "gcry_sha256",
    "gcry_sha512",
    "gcry_sha1",
    "pubkey",
    "mpi",
    "crypto",
}


def region(data, offset, size):
    if offset < 0 or size < 0 or offset + size > len(data):
        raise ValueError("Truncated binary metadata")
    return data[offset:offset + size]


def pe_sections(data):
    if data[:2] != b"MZ":
        raise ValueError("Expected a PE image")
    offset, = struct.unpack("<I", region(data, 60, 4))
    if region(data, offset, 4) != b"PE\0\0":
        raise ValueError("Invalid PE signature")
    machine, count = struct.unpack("<HH", region(data, offset + 4, 4))
    optional_size, = struct.unpack("<H", region(data, offset + 20, 2))
    optional = region(data, offset + 24, optional_size)
    if optional[:2] != b"\x0b\x02":
        raise ValueError("Expected PE32+")
    # Security directory holds a file offset, not an RVA. Templates stay unsigned.
    if any(region(optional, 112 + 4 * 8, 8)):
        raise ValueError("Expected an unsigned GRUB template")
    sections = {}
    for index in range(count):
        header = region(data, offset + 24 + optional_size + index * 40, 40)
        name = header[:8].rstrip(b"\0").decode("ascii")
        size, address = struct.unpack_from("<II", header, 16)
        if name in sections:
            raise ValueError("Duplicate PE section")
        sections[name] = region(data, address, size)
    return machine, sections


def verify_efi_app(data, expected_machine):
    """Verify an unsigned PE32+ EFI application has NX_COMPAT and W^X sections."""
    machine, sections = pe_sections(data)
    if machine != expected_machine:
        raise ValueError(f"Unexpected PE machine: {machine:#x}")
    if ".text" not in sections:
        raise ValueError("EFI application is missing .text section")
    offset, = struct.unpack("<I", region(data, 60, 4))
    count, = struct.unpack("<H", region(data, offset + 6, 2))
    optional_size, = struct.unpack("<H", region(data, offset + 20, 2))
    optional = region(data, offset + 24, optional_size)
    subsystem, dll_chars = struct.unpack("<HH", region(optional, 68, 4))
    if subsystem != 10:
        raise ValueError(f"Expected EFI application subsystem (10), got {subsystem}")
    if not (dll_chars & 0x0100):
        raise ValueError("EFI application is missing NX_COMPAT")
    for index in range(count):
        header = region(data, offset + 24 + optional_size + index * 40, 40)
        chars, = struct.unpack_from("<I", header, 36)
        if (chars & 0x80000000) and (chars & 0x20000000):
            raise ValueError("EFI application has writable+executable section")


def elf_module_name(data):
    if data[:6] != b"\x7fELF\x02\x01":
        raise ValueError("Expected ELF64 little-endian module")
    offset, = struct.unpack("<Q", region(data, 40, 8))
    size, count, names_index = struct.unpack("<HHH", region(data, 58, 6))
    if size != 64 or names_index >= count:
        raise ValueError("Invalid ELF section table")
    sections = [struct.unpack("<IIQQQQIIQQ", region(data, offset + i * size, size))
                for i in range(count)]
    names = region(data, sections[names_index][4], sections[names_index][5])
    for section in sections:
        if names[section[0]:].split(b"\0", 1)[0] == b".modname":
            name = region(data, section[4], section[5]).split(b"\0", 1)[0].decode("ascii")
            if not re.fullmatch(r"[a-zA-Z0-9_]+", name):
                raise ValueError("Invalid GRUB module name")
            return name
    raise ValueError("Missing ELF .modname")


def grub_objects(data):
    magic, _, offset, end = struct.unpack("<IIQQ", region(data, 0, 24))
    if magic != 0x676D696D or not 24 <= offset <= end <= len(data):
        raise ValueError("Invalid GRUB module table")
    objects = []
    while offset < end:
        kind, size = struct.unpack("<II", region(data, offset, 8))
        if size < 8 or offset + size > end:
            raise ValueError("Invalid GRUB object length")
        objects.append((kind, region(data, offset + 8, size - 8)))
        offset += (size + 7) & ~7
    if offset != end:
        raise ValueError("Invalid GRUB module alignment")
    return objects


def sbat_with_identity(data, module_version):
    rows = list(csv.reader(io.StringIO(data.rstrip(b"\0").decode("utf-8"))))
    if any(len(row) != 6 for row in rows):
        raise ValueError("Invalid upstream SBAT")
    identities = {row[0] for row in rows}
    if not {"sbat", "grub", "grub.peimage"} <= identities or "grub.anduinos" in identities:
        raise ValueError("Unexpected upstream SBAT identities")
    # Preserve ALL upstream revocation identities/generations; add our own.
    # Generation 1 is a revocation counter, not a pinned Ubuntu version.
    rows.append(["grub.anduinos", "1", "AnduinOS", "anduinos-grub",
                 module_version, "https://www.anduinos.com/"])
    output = io.StringIO()
    csv.writer(output, lineterminator="\n").writerows(rows)
    return output.getvalue()


US_FALLBACK_TIPS = {
    "de": "Y/Z swapped; - is right of 0; / is left of Right Shift",
    "fr": "Q/A and W/Z swapped; M is on ',' (right of N); top-row digits need no Shift",
    "gb": "Shift+2 is @; Shift+3 is #; Shift+apostrophe is double-quote",
    "it": "- is right of 0; / is left of Right Shift; Shift+2 is @",
}


def keyboard_maps(mkimage, resources, work, inputs, available):
    tools = Path(mkimage).parent
    console = inputs / "console-setup/usr/bin/ckbcomp"
    xkb = inputs / "xkb-data/usr/share/X11/xkb"
    table = resources / "keyboards.tsv"
    layouts = table.read_text() if available else ""
    (work / table.name).write_text(layouts)
    files = []
    descriptions = work / "keyboards.cfg"
    with descriptions.open("w") as script:
        script.write("function anduinos_keyboard_description {\n")
        for line in layouts.splitlines():
            layout, name = line.split("\t")
            if not re.fullmatch(r"[a-z]{2}", layout) or not re.fullmatch(r"[A-Za-z ()]+", name):
                raise ValueError("Invalid signed keyboard layout entry")
            path = work / (layout + ".gkb")
            layout_data = subprocess.check_output(
                ["perl", str(console), f"-I{xkb}", "-model", "pc105", "-layout", layout])
            subprocess.run([str(tools / "grub-mklayout"), "-o", str(path)], input=layout_data, check=True)
            if not path.is_file() or path.stat().st_size < 300:
                raise ValueError(f"Incomplete GRUB keymap: {layout}")
            files.append(path)
            tip = US_FALLBACK_TIPS.get(layout, "")
            if any(ch in tip for ch in ('"', "$", "`", "\\", "\n")) or not tip.isascii():
                raise ValueError(f"Unsafe US fallback keyboard tip: {layout}")
            script.write(f'    if [ "$anduinos_unlock_keyboard" = "{layout}" ]; then\n'
                         f'        set anduinos_keyboard_name="{name}"\n')
            if tip:
                script.write(f'        set anduinos_keyboard_us_tip="{tip}"\n')
            script.write('    fi\n')
        script.write("    return 0\n}\n")
    return [descriptions, *files]


def unlock_memdisk(original, mkimage, resources, destination, work, inputs, keyboards, re_pubkey):
    """Keep Ubuntu's exact font while adding the pre-decryption and RE trust assets.

    grub-fstest comes from the same already verified native tools input as
    grub-mkimage. It reads Ubuntu's squashfs without mounting or adding a build
    dependency. A plain tar lets the existing GRUB filesystem module read all
    resources from the signed EFI image, including fonts and the Recovery
    Environment public signing key under Secure Boot.
    """
    baseline = work / "upstream-memdisk.img"
    baseline.write_bytes(original)
    fstest = str(Path(mkimage).with_name("grub-fstest"))
    for path, expected in (("/", ["fonts/"]), ("/fonts", ["unicode.pf2"])):
        names = subprocess.check_output([fstest, str(baseline), "ls", path], text=True).split()
        if names != expected:
            raise ValueError("Upstream font memdisk layout changed; review before repacking")
    font = work / "unicode.pf2"
    subprocess.run([fstest, str(baseline), "cp", "/fonts/unicode.pf2", str(font)], check=True)
    if not re_pubkey.is_file() or re_pubkey.stat().st_size == 0:
        raise ValueError("Missing Recovery Environment public signing key")
    with tarfile.open(destination, "w", format=tarfile.USTAR_FORMAT) as archive:
        files = [("fonts/unicode.pf2", font),
                 ("anduinos-recovery/re-signing-key.gpg", re_pubkey)]
        files += [("anduinos-unlock/" + path.name, path)
                  for path in sorted(resources.iterdir())
                  if path.is_file() and path.suffix in (".cfg", ".txt", ".png", ".pf2")]
        files += [("anduinos-unlock/" + path.name, path)
                  for path in keyboard_maps(mkimage, resources, work, inputs, keyboards)]
        for name, path in files:
            content = path.read_bytes()
            entry = tarfile.TarInfo(name)
            entry.mode = 0o644
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    return font.read_bytes()


def assemble(mkimage, modules, baseline, config, output, work, inputs, re_pubkey):
    modules, baseline, config, output, work, inputs, re_pubkey = map(
        Path, (modules, baseline, config, output, work, inputs, re_pubkey)
    )
    platform = modules.name
    machine = {"x86_64-efi": 0x8664, "arm64-efi": 0xAA64}[platform]
    base_machine, sections = pe_sections(baseline.read_bytes())
    if base_machine != machine:
        raise ValueError("Baseline architecture does not match modules")
    objects = grub_objects(sections["mods"])
    if any(kind not in (0, 1, 3) for kind, _ in objects):
        raise ValueError("New upstream embedded object type: review before repacking")
    base_names = {elf_module_name(data) for kind, data in objects if kind == 0}
    names = base_names | {"btrfs", "luks2", "argon2", "tar", "pgp", "hashsum", "sleep", "keystatus", "loadenv"}
    # Native USB host controllers can take over firmware-owned storage during
    # EFI startup. Keep firmware in control of those devices.
    keyboard_modules = {"at_keyboard", "keylayouts"}
    keyboards = platform == "x86_64-efi" and all(
        (modules / (name + ".mod")).is_file() for name in keyboard_modules)
    if keyboards:
        names.update(keyboard_modules)
    if "peimage" not in base_names:
        raise ValueError("Missing Ubuntu shim verification module")
    missing_verify = sorted(REQUIRED_VERIFY_MODULES - names)
    if missing_verify:
        raise ValueError("Missing required GRUB verification modules: " + ", ".join(missing_verify))
    for name in names:
        if not (modules / (name + ".mod")).is_file():
            raise ValueError(f"Required module is missing: {name}")
    modinfo = (modules / "modinfo.sh").read_text()
    version = re.search(r'^grub_package_version="([^"]+)"$', modinfo, re.M).group(1)
    upstream = re.search(r'^grub_version="([^"]+)"$', modinfo, re.M).group(1)
    tool_version = subprocess.check_output([mkimage, "--version"], text=True).strip()
    # Ubuntu builds grub2 tools and grub2-unsigned EFI modules as separate source
    # packages. Debian revisions differ legitimately; require the same GRUB release.
    if tool_version.rsplit(" ", 1)[-1].rsplit("-", 1)[0] != upstream:
        raise ValueError(f"GRUB tool/module release mismatch: {tool_version} / {version}")
    work.mkdir(parents=True, exist_ok=True)
    sbat = work / "sbat.csv"
    sbat.write_text(sbat_with_identity(sections[".sbat"], version))
    command = [mkimage, "-O", platform, "-d", str(modules), "-p", "/EFI/AnduinOS",
               "-c", str(config), "--sbat", str(sbat), "-o", str(output)]
    memdisks = [data for kind, data in objects if kind == 1]
    if len(memdisks) != 1:
        raise ValueError("Expected one upstream font memdisk")
    memdisk = work / "memdisk.img"
    expected_pubkey = re_pubkey.read_bytes()
    font = unlock_memdisk(memdisks[0], mkimage, config.parent / "unlock", memdisk, work, inputs, keyboards, re_pubkey)
    command += ["-m", str(memdisk), *sorted(names)]
    subprocess.run(command, check=True)
    actual_machine, actual = pe_sections(output.read_bytes())
    actual_objects = grub_objects(actual["mods"])
    actual_names = {elf_module_name(data) for kind, data in actual_objects if kind == 0}
    if actual_machine != machine or not names <= actual_names:
        raise ValueError("Assembled EFI lost required architecture/modules")
    if [data for kind, data in actual_objects if kind == 1] != [memdisk.read_bytes()]:
        raise ValueError("Assembled EFI lost the pre-decryption resources")
    with tarfile.open(fileobj=io.BytesIO(memdisk.read_bytes())) as archive:
        if archive.extractfile("fonts/unicode.pf2").read() != font:
            raise ValueError("Assembled EFI lost the upstream font")
        if archive.extractfile("anduinos-recovery/re-signing-key.gpg").read() != expected_pubkey:
            raise ValueError("Assembled EFI lost the Recovery Environment signing public key")
        packed_names = set(archive.getnames())
        for required_cfg in ("anduinos-unlock/functions.cfg", "anduinos-unlock/menu.cfg",
                             "anduinos-unlock/legacy-keyboard.cfg", "anduinos-unlock/legacy-menu.cfg",
                             "anduinos-unlock/recovery-menu.cfg"):
            if required_cfg not in packed_names:
                raise ValueError(f"Assembled EFI lost required unlock config: {required_cfg}")
    if [data.rstrip(b"\0") for kind, data in actual_objects if kind == 2] != [config.read_bytes().rstrip(b"\0")]:
        raise ValueError("Assembled EFI lost the AnduinOS bootstrap config")
    if actual[".sbat"].rstrip(b"\0") != sbat.read_bytes():
        raise ValueError("Assembled EFI lost SBAT metadata")
    (work / "modules.txt").write_text("\n".join(sorted(actual_names)) + "\n")
    print(f"{platform}: {len(actual_names)} modules; unsigned; tools {tool_version}; modules {version}")


if __name__ == "__main__":
    assemble(*sys.argv[1:])
