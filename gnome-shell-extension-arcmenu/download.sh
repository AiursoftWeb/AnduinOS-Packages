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

UUID="arcmenu@arcmenu.com"

# ── Localization tables ────────────────────────────────────────────────

declare -A PIN=(
    ["ar"]="تثبيت في قائمة ابدأ"
    ["be"]="Замацаваць у меню Пуск"
    ["bg"]="Закачи в менюто Старт"
    ["ca"]="Fixa al menú Inici"
    ["cs"]="Připnout do nabídky Start"
    ["da"]="Fastgør til startmenuen"
    ["de"]="An Startmenü anheften"
    ["el"]="Καρφίτσωμα στο μενού Έναρξη"
    ["en_GB"]="Pin to Start menu"
    ["es"]="Fijar en el menú Inicio"
    ["et"]="Kinnita algusmenüüsse"
    ["fi"]="Kiinnitä Käynnistä-valikkoon"
    ["fr"]="Épingler au menu Démarrer"
    ["he"]="הצמד לתפריט התחל"
    ["hi"]="स्टार्ट मेनू में पिन करें"
    ["hi_IN"]="स्टार्ट मेनू में पिन करें"
    ["hr"]="Prikvači na izbornik Start"
    ["hu"]="Rögzítés a Start menübe"
    ["id"]="Sematkan ke menu Start"
    ["it"]="Aggiungi al menu Start"
    ["ja"]="スタートメニューに追加"
    ["ko"]="시작 메뉴에 고정"
    ["nb_NO"]="Fest til startmenyen"
    ["nl"]="Vastzetten aan Startmenu"
    ["oc"]="Afichar al menú Inici"
    ["pl"]="Przypnij do menu Start"
    ["pt"]="Afixar no menu Iniciar"
    ["pt_BR"]="Fixar no menu Iniciar"
    ["ro"]="Fixează în meniul Start"
    ["ru"]="Закрепить в меню Пуск"
    ["si"]="ආරම්භ මෙනුවට අමුණන්න"
    ["sk"]="Pripnúť do ponuky Štart"
    ["sr"]="Закачи у мени Старт"
    ["sr@latin"]="Zakači u meni Start"
    ["sv"]="Fäst i startmenyn"
    ["szl"]="Przipnij do menu Start"
    ["th"]="ปักหมุดไปยังเมนูเริ่ม"
    ["tr"]="Başlat menüsüne sabitle"
    ["uk"]="Закріпити в меню Пуск"
    ["vi"]="Ghim vào menu Bắt đầu"
    ["zh_CN"]="固定到开始菜单"
    ["zh_HK"]="釘選到開始功能表"
    ["zh_TW"]="固定到開始功能表"
)

declare -A UNPIN=(
    ["ar"]="إلغاء التثبيت من قائمة ابدأ"
    ["be"]="Адмацаваць з меню Пуск"
    ["bg"]="Откачи от менюто Старт"
    ["ca"]="Desfixa del menú Inici"
    ["cs"]="Odepnout z nabídky Start"
    ["da"]="Frigør fra startmenuen"
    ["de"]="Vom Startmenü lösen"
    ["el"]="Ξεκαρφίτσωμα από το μενού Έναρξη"
    ["en_GB"]="Unpin from Start menu"
    ["es"]="Desfijar del menú Inicio"
    ["et"]="Eemalda algusmenüüst"
    ["fi"]="Irrota Käynnistä-valikosta"
    ["fr"]="Désépingler du menu Démarrer"
    ["he"]="הסר הצמדה מתפריט התחל"
    ["hi"]="स्टार्ट मेनू से अनपिन करें"
    ["hi_IN"]="स्टार्ट मेनू से अनपिन करें"
    ["hr"]="Otkvači s izbornika Start"
    ["hu"]="Eltávolítás a Start menüből"
    ["id"]="Lepas dari menu Start"
    ["it"]="Rimuovi dal menu Start"
    ["ja"]="スタートメニューから削除"
    ["ko"]="시작 메뉴에서 고정 해제"
    ["nb_NO"]="Løsne fra startmenyen"
    ["nl"]="Losmaken van Startmenu"
    ["oc"]="Retirar del menú Inici"
    ["pl"]="Odepnij od menu Start"
    ["pt"]="Desafixar do menu Iniciar"
    ["pt_BR"]="Desafixar do menu Iniciar"
    ["ro"]="Anulează fixarea din meniul Start"
    ["ru"]="Открепить от меню Пуск"
    ["si"]="ආරම්භ මෙනුවෙන් ගලවන්න"
    ["sk"]="Odopnúť z ponuky Štart"
    ["sr"]="Откачи из менија Старт"
    ["sr@latin"]="Otkači iz menija Start"
    ["sv"]="Lossa från startmenyn"
    ["szl"]="Odpnij od menu Start"
    ["th"]="เลิกปักหมุดจากเมนูเริ่ม"
    ["tr"]="Başlat menüsünden çıkar"
    ["uk"]="Відкріпити з меню Пуск"
    ["vi"]="Bỏ ghim khỏi menu Bắt đầu"
    ["zh_CN"]="从开始菜单取消固定"
    ["zh_HK"]="從開始功能表取消釘選"
    ["zh_TW"]="從開始功能表取消固定"
)

for SUITE in "${!GNOME_TARGETS[@]}"; do
    TARGET=${GNOME_TARGETS[$SUITE]}
    DEPLOY_DIR="deploy/$SUITE/$UUID"

    rm -rf "$DEPLOY_DIR"
    mkdir -p "$DEPLOY_DIR"

    echo "[$SUITE] Resolving $UUID for GNOME $TARGET..."
    python3 "$SCRIPT_DIR/../lib/resolve-gnome-ext.py" "$UUID" --target "$TARGET" --download --out "$DEPLOY_DIR"

    echo "[$SUITE] Deferring translations until the extension's locale is initialized..."
    patch --batch --forward --fuzz=0 --directory="$DEPLOY_DIR" --strip=2 \
        < "$SCRIPT_DIR/patches/translate-constants-at-display-time.patch"

    echo "[$SUITE] Keeping the on-screen keyboard above the opened menu..."
    patch --batch --forward --fuzz=0 --directory="$DEPLOY_DIR" --strip=2 \
        < "$SCRIPT_DIR/patches/keep-opened-menu-below-osk.patch"

    echo "[$SUITE] Tracking AppSearchResults notify::search-display-type signal..."
    patch --batch --forward --fuzz=0 --directory="$DEPLOY_DIR" --strip=2 \
        < "$SCRIPT_DIR/patches/track-search-display-type-signal.patch"

    echo "[$SUITE] Closing search entry context menu without animation before opening result menu..."
    patch --batch --forward --fuzz=0 --directory="$DEPLOY_DIR" --strip=2 \
        < "$SCRIPT_DIR/patches/close-search-entry-menu-without-animation.patch"

    # ── AnduinOS customizations ───────────────────────────────────────

    # 1. Replace ArcMenu logo with AnduinOS logo
    echo "[$SUITE] Replacing ArcMenu logo..."
    mkdir -p "$DEPLOY_DIR/icons"
    cp "$SCRIPT_DIR/anduinos-logo.svg" "$DEPLOY_DIR/icons/anduinos-logo.svg"

    # 2. Rename "ArcMenu" → "Start menu" in English source
    echo "[$SUITE] Patching ArcMenu → Start menu..."
    sed -i 's/Unpin from ArcMenu/Unpin from Start menu/g' "$DEPLOY_DIR/appMenu.js"
    sed -i 's/Pin to ArcMenu/Pin to Start menu/g' "$DEPLOY_DIR/appMenu.js"

    # 3. Patch localization (also creates minimal catalogs for official locales missing upstream)
    locale_dir="$DEPLOY_DIR/locale"
    mkdir -p "$locale_dir"
    found=0
    tmp_po=$(mktemp /tmp/arcmenu.XXXXXX.po)

    for lang in "${!PIN[@]}"; do
        mo_dir="$locale_dir/$lang/LC_MESSAGES"
        mo_file="$mo_dir/arcmenu.mo"
        mkdir -p "$mo_dir"

        if [[ -f "$mo_file" ]]; then
            msgunfmt "$mo_file" -o "$tmp_po"
        else
            cat << EOF > "$tmp_po"
msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\n"
"Language: $lang\n"
EOF
        fi

        for pair in "Pin to Start menu:${PIN[$lang]}" "Unpin from Start menu:${UNPIN[$lang]}"; do
            mid="${pair%%:*}"
            mstr="${pair#*:}"
            if grep -q "^msgid \"$mid\"$" "$tmp_po"; then
                sed -i "/^msgid \"$mid\"$/{n;s/^msgstr \".*\"/msgstr \"$mstr\"/}" "$tmp_po"
            else
                printf '\nmsgid "%s"\nmsgstr "%s"\n' "$mid" "$mstr" >> "$tmp_po"
            fi
        done

        msgfmt "$tmp_po" -o "$mo_file"
        found=$((found + 1))
    done

    rm -f "$tmp_po"
    echo "[$SUITE] Patched arcmenu.mo for $found languages"
done

echo "Done."

# Pre-compile GSettings schemas at build time so postinst is unnecessary
for suite_dir in deploy/*/; do
    schema_dir="${suite_dir}arcmenu@arcmenu.com/schemas"
    [ -d "$schema_dir" ] && glib-compile-schemas "$schema_dir" || true
done
