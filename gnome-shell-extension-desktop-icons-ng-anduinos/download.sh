#!/usr/bin/env bash
# Pre-build: downloads pinned Desktop Icons NG (DING) archives verified by
# SHA-256 (v85 GTK 3 for GNOME 46 on noble; v105 GTK 4 with Wayland/D-Bus
# root-cause patches for GNOME 50/51 on resolute and stonking).
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/../lib/build-guards.sh"
need_cmd curl curl
need_cmd unzip unzip
need_cmd patch patch
need_cmd python3 python3
need_cmd glib-compile-schemas libglib2.0-bin
need_cmd msgunfmt gettext
need_cmd msgfmt gettext

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
archive_v85="$(mktemp)"
archive_v105="$(mktemp)"
trap 'rm -f "$archive_v85" "$archive_v105"' EXIT

curl --fail --location --silent --show-error --retry 3 \
    'https://extensions.gnome.org/review/download/72024.shell-extension.zip' \
    --output "$archive_v85"
printf '%s  %s\n' \
    '429171dda75a6d449650679c77370fb7edd17b9b183d68e54ab6892ab478a3f3' \
    "$archive_v85" | sha256sum --check --status

curl --fail --location --silent --show-error --retry 3 \
    'https://extensions.gnome.org/review/download/78123.shell-extension.zip' \
    --output "$archive_v105"
printf '%s  %s\n' \
    '84d9bf55afc5d050bd1eb10fa19019b23625e69b86c347d6ec3355e1708d4896' \
    "$archive_v105" | sha256sum --check --status

for suite in noble resolute stonking; do
    destination="$script_dir/deploy/$suite/ding@rastersoft.com"
    rm -rf "$destination"
    mkdir -p "$destination"

    if [[ "$suite" == noble ]]; then
        archive="$archive_v85"
        expected_version=85
    else
        archive="$archive_v105"
        expected_version=105
    fi

    unzip -q "$archive" -d "$destination"
    # Normalize archive modes so system extension files are world-readable after
    # dpkg installs them as root.
    find "$destination" -type d -exec chmod 755 {} +
    find "$destination" -type f -exec chmod 644 {} +

    python3 - "$destination/metadata.json" "$suite" "$expected_version" <<'PYEOF'
import json
import sys
from pathlib import Path

metadata = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
shell = {"noble": "46", "resolute": "50", "stonking": "51"}[sys.argv[2]]
expected_version = int(sys.argv[3])
if (metadata.get("uuid"), metadata.get("version")) != ("ding@rastersoft.com", expected_version):
    raise SystemExit(f"Downloaded DING for {sys.argv[2]} is not version {expected_version}")
if shell not in metadata.get("shell-version", []):
    raise SystemExit(f"DING v{expected_version} does not declare GNOME Shell {shell} support")
PYEOF

    if [[ "$suite" == noble ]]; then
        patch --batch --forward --fuzz=0 --directory="$destination" --strip=1 \
            < "$script_dir/patches/v85-require-dual-gpu-for-discrete-gpu-menu.patch"
    elif [[ "$suite" == resolute || "$suite" == stonking ]]; then
        for patch_file in \
            "$script_dir/patches/01-avoid-startup-dbus-blocking-and-watchdog-livelock.patch" \
            "$script_dir/patches/02-stabilize-wayland-desktop-window-and-inhibit-suspend.patch" \
            "$script_dir/patches/03-reuse-grid-windows-and-fix-wayland-scaling.patch" \
            "$script_dir/patches/04-require-dual-gpu-for-discrete-gpu-menu.patch" \
            "$script_dir/patches/05-activate-settings-panels-without-token-loss.patch"; do
            patch --batch --forward --fuzz=0 --directory="$destination" --strip=1 < "$patch_file"
        done
        if [[ "$suite" == stonking ]]; then
            patch --batch --forward --fuzz=0 --directory="$destination" --strip=1 \
                < "$script_dir/patches/06-add-appearance-settings-menu.patch"

            # Inject 28 official non-source language translations for
            # "Appearance Settings" into ding.mo (Stonking GTK 4 menu only).
            python3 - "$destination/locale" <<'PYEOF'
from pathlib import Path
import re
import subprocess
import sys
import tempfile

locale_dir = Path(sys.argv[1])
MSGID = "Appearance Settings"
# Translations generated via aiursoft-background-jobs:latest and aligned with
# AnduinOS' 28 official non-source languages (en_US is the source string).
TRANSLATIONS = {
    "ar": "إعدادات المظهر",
    "zh_CN": "外观设置",
    "zh_HK": "外觀設定",
    "zh_TW": "外觀設定",
    "da": "Udseendesindstillinger",
    "nl": "Uiterlijkinstellingen",
    "en_GB": "Appearance Settings",
    "fi": "Ulkoasuasetukset",
    "fr": "Paramètres d’apparence",
    "de": "Aussehen-Einstellungen",
    "el": "Ρυθμίσεις εμφάνισης",
    "hr": "Postavke izgleda",
    "hi": "उपस्थिति सेटिंग्स",
    "id": "Pengaturan Penampilan",
    "it": "Impostazioni di aspetto",
    "ja": "外観設定",
    "ko": "외관 설정",
    "pl": "Ustawienia wyglądu",
    "pt": "Definições de aparência",
    "pt_BR": "Configurações de aparência",
    "ro": "Setări aspect",
    "ru": "Настройки внешнего вида",
    "es": "Ajustes de apariencia",
    "sv": "Utseendeanpassningar",
    "th": "การตั้งค่ารูปลักษณ์",
    "tr": "Görünüm Ayarları",
    "uk": "Налаштування оформлення",
    "vi": "Cài đặt giao diện",
}


def po_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


existing_count = 0
created_count = 0
with tempfile.TemporaryDirectory() as tmp:
    tmp_po = Path(tmp) / "ding.po"
    entry_pattern = re.compile(
        r'(?m)^msgid "' + re.escape(MSGID) + r'"\nmsgstr "(?:[^"\\]|\\.)*"$'
    )
    for lang, translated in TRANSLATIONS.items():
        escaped = po_escape(translated)
        mo_dir = locale_dir / lang / "LC_MESSAGES"
        mo_file = mo_dir / "ding.mo"
        if mo_file.is_file():
            decompiled = subprocess.run(
                ["msgunfmt", "--no-wrap", str(mo_file)],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            replacement = f'msgid "{MSGID}"\nmsgstr "{escaped}"'
            if entry_pattern.search(decompiled):
                po_text = entry_pattern.sub(lambda _m: replacement, decompiled, count=1)
            else:
                po_text = decompiled.rstrip("\n") + "\n\n" + replacement + "\n"
            existing_count += 1
        else:
            mo_dir.mkdir(parents=True, exist_ok=True)
            (locale_dir / lang).chmod(0o755)
            mo_dir.chmod(0o755)
            po_text = (
                'msgid ""\n'
                'msgstr ""\n'
                '"Project-Id-Version: ding-anduinos\\n"\n'
                '"PO-Revision-Date: 2026-12-15 00:00+0000\\n"\n'
                '"Last-Translator: AnduinOS Team <anduin@aiursoft.com>\\n"\n'
                f'"Language-Team: {lang}\\n"\n'
                f'"Language: {lang}\\n"\n'
                '"MIME-Version: 1.0\\n"\n'
                '"Content-Type: text/plain; charset=UTF-8\\n"\n'
                '"Content-Transfer-Encoding: 8bit\\n"\n'
                "\n"
                f'msgid "{MSGID}"\n'
                f'msgstr "{escaped}"\n'
            )
            created_count += 1
        tmp_po.write_text(po_text, encoding="utf-8")
        subprocess.run(
            ["msgfmt", "--check", "-o", str(mo_file), str(tmp_po)],
            check=True,
        )
        mo_file.chmod(0o644)

print(
    f"[stonking] Injected '{MSGID}' into ding.mo for "
    f"{existing_count + created_count} official languages "
    f"({existing_count} updated, {created_count} created)"
)
PYEOF
        fi
    fi

    chmod 755 "$destination/app/ding.js"
    glib-compile-schemas "$destination/schemas"
    chmod 644 "$destination/schemas/gschemas.compiled"
done
