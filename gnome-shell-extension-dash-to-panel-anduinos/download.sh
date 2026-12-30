#!/usr/bin/env bash
# Pre-build: downloads extension for each supported suite/GNOME version,
# then applies AnduinOS customizations.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/../lib/gnome-versions.sh"

# ── Build-time dependency guards ──
source "$SCRIPT_DIR/../lib/build-guards.sh"
need_cmd msgunfmt gettext
need_cmd msgfmt gettext
need_cmd patch patch

UUID="dash-to-panel@jderose9.github.com"

for SUITE in "${!GNOME_TARGETS[@]}"; do
    TARGET=${GNOME_TARGETS[$SUITE]}
    DEPLOY_DIR="deploy/$SUITE/$UUID"

    rm -rf "$DEPLOY_DIR"
    mkdir -p "$DEPLOY_DIR"

    echo "[$SUITE] Resolving $UUID for GNOME $TARGET..."
    python3 "$SCRIPT_DIR/../lib/resolve-gnome-ext.py" "$UUID" --target "$TARGET" --download --out "$DEPLOY_DIR"

    # ── AnduinOS customizations ───────────────────────────────────────────
    # GNOME Shell loads extensions with more explicitly supported session modes
    # first. Start Dash to Panel before ArcMenu so the stock panel is already
    # hidden when ArcMenu attaches during asynchronous panel initialization.
    echo "[$SUITE] Prioritizing Dash to Panel in the AnduinOS session..."
    python3 - "$DEPLOY_DIR/metadata.json" <<'PY'
import json
from pathlib import Path
import sys

metadata_path = Path(sys.argv[1])
metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
metadata["session-modes"] = ["user", "anduinos"]
metadata_path.write_text(
    json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
    encoding="utf-8",
)
PY

    echo "[$SUITE] Hiding GNOME's stock panel until Dash to Panel is ready..."
    patch --batch --forward --directory="$DEPLOY_DIR" --strip=1 \
        < "$SCRIPT_DIR/patches/hide-stock-panel-during-startup.patch"

    echo "[$SUITE] Initializing hidden GNOME Dash icons before sizing..."
    patch --batch --forward --directory="$DEPLOY_DIR" --strip=1 \
        < "$SCRIPT_DIR/patches/initialize-hidden-dash-icons.patch"

    echo "[$SUITE] Resetting pointer hover after a rejected auto-hide reveal..."
    patch --batch --forward --directory="$DEPLOY_DIR" --strip=1 \
        < "$SCRIPT_DIR/patches/reset-intellihide-pointer-hover.patch"

    echo "[$SUITE] Applying AnduinOS panel layout to $DEPLOY_DIR/panelPositions.js..."

    sed -i '/export const defaults = \[/,/^\]$/c\
// AnduinOS custom default panel layout\
export const defaults = [\
  { element: ACTIVITIES_BTN, visible: true, position: STACKED_TL },\
  { element: LEFT_BOX, visible: true, position: STACKED_TL },\
  { element: CENTER_BOX, visible: true, position: CENTERED_MONITOR },\
  { element: TASKBAR, visible: true, position: CENTERED_MONITOR },\
  { element: RIGHT_BOX, visible: true, position: STACKED_BR },\
  { element: SYSTEM_MENU, visible: true, position: STACKED_BR },\
  { element: DATE_MENU, visible: true, position: STACKED_BR },\
  { element: DESKTOP_BTN, visible: true, position: STACKED_BR },\
];' \
        "$DEPLOY_DIR/panelPositions.js"

    # ── Source patch: rename msgid in JavaScript ──
    echo "[$SUITE] Patching appIcons.js: Dash to Panel Settings → Taskbar Settings"
    sed -i "s/_('Dash to Panel Settings')/_('Taskbar Settings')/g" "$DEPLOY_DIR/appIcons.js"

    # ── Source patch: wrap context-menu title in _() for i18n ──
    echo "[$SUITE] Patching appIcons.js: title → _(title) for context-menu i18n"
    sed -i 's/title: e.title/title: _(e.title)/' "$DEPLOY_DIR/appIcons.js"

    # ── Locale patch: rename "Dash to Panel Settings" → "Taskbar Settings" ──
    # Updates both msgid (to match patched JS source) and msgstr (translated).
    # Covers all official AnduinOS locales plus upstream Dash to Panel locales.
    declare -A TASKBAR_SETTINGS=(
        ["ar"]="إعدادات شريط المهام"
        ["cs"]="Nastavení panelu úloh"
        ["da"]="Indstillinger for proceslinje"
        ["de"]="Taskleisteneinstellungen"
        ["el"]="Ρυθμίσεις γραμμής εργασιών"
        ["en_GB"]="Taskbar Settings"
        ["es"]="Configuración de la barra de tareas"
        ["fa"]="تنظیمات نوار وظیفه"
        ["fi"]="Tehtäväpalkin asetukset"
        ["fr"]="Paramètres de la barre des tâches"
        ["gl"]="Configuración da barra de tarefas"
        ["hi"]="टास्कबार सेटिंग्स"
        ["hr"]="Postavke programske trake"
        ["hu"]="Tálcabeállítások"
        ["id"]="Pengaturan Taskbar"
        ["it"]="Impostazioni barra delle applicazioni"
        ["ja"]="タスクバー設定"
        ["ka"]="ამოცანების პანელის პარამეტრები"
        ["kk"]="Тапсырмалар тақтасының параметрлері"
        ["ko"]="작업 표시줄 설정"
        ["nl"]="Taakbalkinstellingen"
        ["pl"]="Ustawienia paska zadań"
        ["pt"]="Definições da barra de tarefas"
        ["pt_BR"]="Configurações da barra de tarefas"
        ["ro"]="Setări bară de activități"
        ["ru"]="Настройки панели задач"
        ["sk"]="Nastavenia panela úloh"
        ["sv"]="Aktivitetsfältsinställningar"
        ["th"]="การตั้งค่าแถบงาน"
        ["tr"]="Görev çubuğu ayarları"
        ["uk"]="Налаштування панелі завдань"
        ["vi"]="Cài đặt thanh tác vụ"
        ["zh_CN"]="任务栏设置"
        ["zh_HK"]="工作列設定"
        ["zh_TW"]="工作列設定"
    )

    # ── Inject context-menu translations into dash-to-panel.mo ──────────
    declare -A CM_APPEARANCE=(
        ["ar"]="المظهر"
        ["cs"]="Vzhled"
        ["da"]="Udseende"
        ["de"]="Aussehen"
        ["el"]="Εμφάνιση"
        ["en_GB"]="Appearance"
        ["es"]="Apariencia"
        ["fa"]="ظاهر"
        ["fi"]="Ulkoasu"
        ["fr"]="Apparence"
        ["gl"]="Aparencia"
        ["hi"]="रूप-रंग"
        ["hr"]="Izgled"
        ["hu"]="Megjelenés"
        ["id"]="Tampilan"
        ["it"]="Aspetto"
        ["ja"]="外観"
        ["ka"]="გარეგნობა"
        ["kk"]="Сыртқы түрі"
        ["ko"]="외관"
        ["nl"]="Uiterlijk"
        ["pl"]="Wygląd"
        ["pt"]="Aspeto"
        ["pt_BR"]="Aparência"
        ["ro"]="Aspect"
        ["ru"]="Оформление"
        ["sk"]="Vzhľad"
        ["sv"]="Utseende"
        ["th"]="รูปลักษณ์"
        ["tr"]="Görünüm"
        ["uk"]="Оформлення"
        ["vi"]="Giao diện"
        ["zh_CN"]="外观"
        ["zh_HK"]="外觀"
        ["zh_TW"]="外觀"
    )
    declare -A CM_TERMINAL=(
        ["ar"]="الطرفية"
        ["cs"]="Terminál"
        ["da"]="Terminal"
        ["de"]="Terminal"
        ["el"]="Τερματικό"
        ["en_GB"]="Terminal"
        ["es"]="Terminal"
        ["fa"]="ترمینال"
        ["fi"]="Pääte"
        ["fr"]="Terminal"
        ["gl"]="Terminal"
        ["hi"]="टर्मिनल"
        ["hr"]="Terminal"
        ["hu"]="Terminál"
        ["id"]="Terminal"
        ["it"]="Terminale"
        ["ja"]="端末"
        ["ka"]="ტერმინალი"
        ["kk"]="Терминал"
        ["ko"]="터미널"
        ["nl"]="Terminal"
        ["pl"]="Terminal"
        ["pt"]="Terminal"
        ["pt_BR"]="Terminal"
        ["ro"]="Terminal"
        ["ru"]="Терминал"
        ["sk"]="Terminál"
        ["sv"]="Terminal"
        ["th"]="เทอร์มินัล"
        ["tr"]="Terminal"
        ["uk"]="Термінал"
        ["vi"]="Thiết bị đầu cuối"
        ["zh_CN"]="终端"
        ["zh_HK"]="終端機"
        ["zh_TW"]="終端機"
    )
    declare -A CM_TASKMAN=(
        ["ar"]="مدير المهام"
        ["cs"]="Správce úloh"
        ["da"]="Jobliste"
        ["de"]="Task-Manager"
        ["el"]="Διαχείριση εργασιών"
        ["en_GB"]="Task manager"
        ["es"]="Administrador de tareas"
        ["fa"]="مدیر وظیفه"
        ["fi"]="Tehtävienhallinta"
        ["fr"]="Gestionnaire des tâches"
        ["gl"]="Xestor de tarefas"
        ["hi"]="टास्क मैनेजर"
        ["hr"]="Upravitelj zadataka"
        ["hu"]="Feladatkezelő"
        ["id"]="Pengelola Tugas"
        ["it"]="Gestione attività"
        ["ja"]="タスクマネージャー"
        ["ka"]="ამოცანების მენეჯერი"
        ["kk"]="Тапсырмалар менеджері"
        ["ko"]="작업 관리자"
        ["nl"]="Taakbeheer"
        ["pl"]="Menedżer zadań"
        ["pt"]="Gestor de tarefas"
        ["pt_BR"]="Gerenciador de tarefas"
        ["ro"]="Manager de activități"
        ["ru"]="Диспетчер задач"
        ["sk"]="Správca úloh"
        ["sv"]="Aktivitetshanteraren"
        ["th"]="ตัวจัดการงาน"
        ["tr"]="Görev yöneticisi"
        ["uk"]="Диспетчер завдань"
        ["vi"]="Trình quản lý tác vụ"
        ["zh_CN"]="任务管理器"
        ["zh_HK"]="工作管理員"
        ["zh_TW"]="工作管理員"
    )
    declare -A CM_GNOME_SETTINGS=(
        ["ar"]="إعدادات GNOME"
        ["cs"]="Nastavení GNOME"
        ["da"]="GNOME-indstillinger"
        ["de"]="GNOME-Einstellungen"
        ["el"]="Ρυθμίσεις GNOME"
        ["en_GB"]="GNOME Settings"
        ["es"]="Configuración de GNOME"
        ["fa"]="تنظیمات گنوم"
        ["fi"]="GNOME-asetukset"
        ["fr"]="Paramètres GNOME"
        ["gl"]="Configuración de GNOME"
        ["hu"]="GNOME beállítások"
        ["hi"]="GNOME सेटिंग्स"
        ["hr"]="GNOME postavke"
        ["id"]="Pengaturan GNOME"
        ["it"]="Impostazioni GNOME"
        ["ja"]="GNOME 設定"
        ["ka"]="GNOME-ის პარამეტრები"
        ["kk"]="GNOME параметрлері"
        ["ko"]="GNOME 설정"
        ["nl"]="GNOME-instellingen"
        ["pl"]="Ustawienia GNOME"
        ["pt"]="Definições do GNOME"
        ["pt_BR"]="Configurações do GNOME"
        ["ro"]="Setări GNOME"
        ["ru"]="Настройки GNOME"
        ["sk"]="Nastavenia GNOME"
        ["sv"]="GNOME-inställningar"
        ["th"]="การตั้งค่า GNOME"
        ["tr"]="GNOME Ayarları"
        ["uk"]="Налаштування GNOME"
        ["vi"]="Cài đặt GNOME"
        ["zh_CN"]="GNOME 设置"
        ["zh_HK"]="GNOME 設定"
        ["zh_TW"]="GNOME 設定"
    )

    locale_dir="$DEPLOY_DIR/locale"
    mkdir -p "$locale_dir"
    patched=0
    tmp_po=$(mktemp /tmp/dash-to-panel.XXXXXX.po)

    for lang in "${!TASKBAR_SETTINGS[@]}"; do
        mo_dir="$locale_dir/$lang/LC_MESSAGES"
        mo_file="$mo_dir/dash-to-panel.mo"
        mkdir -p "$mo_dir"

        if [[ -f "$mo_file" ]]; then
            msgunfmt "$mo_file" -o "$tmp_po"
            sed -i 's/msgid "Dash to Panel Settings"/msgid "Taskbar Settings"/' "$tmp_po"
        else
            cat << EOF > "$tmp_po"
msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\n"
"Language: $lang\n"
EOF
        fi

        for pair in \
            "Taskbar Settings:${TASKBAR_SETTINGS[$lang]}" \
            "Appearance:${CM_APPEARANCE[$lang]}" \
            "Terminal:${CM_TERMINAL[$lang]}" \
            "Task manager:${CM_TASKMAN[$lang]}" \
            "Gnome Settings:${CM_GNOME_SETTINGS[$lang]}"; do
            mid="${pair%%:*}"
            mstr="${pair#*:}"
            if grep -q "^msgid \"$mid\"$" "$tmp_po"; then
                sed -i "/^msgid \"$mid\"$/{n;s/^msgstr \".*\"/msgstr \"$mstr\"/}" "$tmp_po"
            else
                printf '\nmsgid "%s"\nmsgstr "%s"\n' "$mid" "$mstr" >> "$tmp_po"
            fi
        done

        msgfmt "$tmp_po" -o "$mo_file"
        patched=$((patched + 1))
    done

    rm -f "$tmp_po"
    echo "[$SUITE] Patched dash-to-panel.mo (Taskbar Settings + context menu) for $patched languages"
done

echo "Done."

# Pre-compile GSettings schemas at build time so postinst is unnecessary
for suite_dir in deploy/*/; do
    schema_dir="${suite_dir}dash-to-panel@jderose9.github.com/schemas"
    [ -d "$schema_dir" ] && glib-compile-schemas "$schema_dir" || true
done
