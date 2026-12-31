#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
: "${APKG_INPUTS_DIR:?Build with apkg and BuildInput support}"
: "${APKG_STAGE_DIR:?Build with apkg}"
inputs=$APKG_INPUTS_DIR/extracted

# Updating the Recovery Environment signing trust anchor requires a reviewed source change.
readonly RE_SIGNING_KEY_ID=a9925bf1-399c-47b9-8b68-994e87a8a46d
readonly RE_SIGNING_KEY_SHA256=5032bc2ad2a42a553c26fff7a5455949a41073cf2391f2a9a42e62c3c98f8553

input_field() {
    local files=("$APKG_INPUTS_DIR"/debs/"$1"/*.deb)
    test "${#files[@]}" = 1
    dpkg-deb -f "${files[0]}" "$2"
}

resolve_architectures() {
    arch=$(input_field modules Architecture)
    host_arch=$(dpkg --print-architecture)
    case "$arch" in
        amd64) platform=x86_64-efi; suffix=x64; clang_target=x86_64-unknown-windows ;;
        arm64) platform=arm64-efi; suffix=aa64; clang_target=aarch64-unknown-windows ;;
        *) echo "Unsupported target architecture: $arch" >&2; exit 1 ;;
    esac
    case "$host_arch" in
        amd64|arm64) ;;
        *) echo "Unsupported build host: $host_arch" >&2; exit 1 ;;
    esac
    tools=$inputs/tools-$arch
}

validate_input_versions() {
    local module_version tool_arch tool_version
    module_version=$(input_field modules Version)
    test "$module_version" = "$(input_field baseline Version)" || {
        echo 'Ubuntu EFI baseline and module versions differ; retry after repository publication completes' >&2; exit 1;
    }
    for tool_arch in "$host_arch" "$arch"; do
        tool_version=$(input_field "tools-$tool_arch" Version)
        test "${tool_version%-*}" = "${module_version%-*}" || {
            echo 'Ubuntu GRUB tools and modules have different upstream releases' >&2; exit 1;
        }
    done
    if [ "$arch" = amd64 ]; then
        test "$(input_field bios Version)" = "$(input_field tools-amd64 Version)" || {
            echo 'Ubuntu BIOS modules and tools have different versions' >&2; exit 1;
        }
    fi
}

assemble_efi() {
    local mkimage=$inputs/tools-$host_arch/usr/bin/grub-mkimage
    local check=$inputs/tools-$host_arch/usr/bin/grub-script-check
    local modules=$inputs/modules/usr/lib/grub/$platform
    local baseline=$inputs/baseline/usr/lib/grub/$platform/monolithic/grub$suffix.efi
    # Keep work available to subsequent staging and the process-wide EXIT trap.
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    # Fetch and verify the pinned ESRP Sign public key embedded into memdisk.
    python3 ../lib/esrp-sign.py fetch-pubkey \
        --key-id "$RE_SIGNING_KEY_ID" \
        --sha256 "$RE_SIGNING_KEY_SHA256" \
        --output "$work/re-signing-key.gpg"
    # A functions-only file is reported as empty by grub-script-check. Parse
    # the library together with its callers, without executing any GRUB code.
    cat bootstrap.cfg unlock/functions.cfg unlock/menu.cfg unlock/legacy-keyboard.cfg unlock/legacy-menu.cfg unlock/recovery-menu.cfg > "$work/check.cfg"
    "$check" "$work/check.cfg"
    python3 assemble-efi.py "$mkimage" "$modules" "$baseline" bootstrap.cfg \
        "$work/grub$suffix.efi" "$work" "$inputs" "$work/re-signing-key.gpg"
}

compile_bootnext() {
    local arch_flags=(-mno-stack-arg-probe)
    if [ "$arch" = amd64 ]; then
        arch_flags+=(-mno-red-zone)
    fi
    clang -target "$clang_target" \
        -ffreestanding -fno-stack-protector -fshort-wchar \
        "${arch_flags[@]}" -O2 -Wall -Wextra -Werror \
        -c bootnext/bootnext.c -o "$work/bootnext.o"
    lld-link /subsystem:efi_application /entry:efi_main /nodefaultlib /nxcompat /Brepro \
        /out:"$work/bootnext$suffix.efi" "$work/bootnext.o"
}

stage_package_files() {
    local doc=$APKG_STAGE_DIR/usr/share/doc/anduinos-grub
    local service
    cp -a "$tools/usr" "$tools/etc" "$APKG_STAGE_DIR/"
    # Extend the package-owned generator rather than copying its Linux menus
    # into a second script. Plain installations never enable this handoff.
    python3 patch-linux-generator.py "$APKG_STAGE_DIR/etc/grub.d/10_linux"
    # Unify boot timeout and recovery policy inside package-owned GRUB scripts.
    python3 patch-boot-policy.py "$APKG_STAGE_DIR"
    cp -a "$inputs/modules/usr/." "$APKG_STAGE_DIR/usr/"
    if [ "$arch" = amd64 ]; then
        cp -a "$inputs/bios/usr/." "$APKG_STAGE_DIR/usr/"
    fi
    install -Dm644 "$work/grub$suffix.efi" "$APKG_STAGE_DIR/usr/lib/anduinos-grub/grub$suffix.efi"
    install -Dm644 "$work/bootnext$suffix.efi" "$APKG_STAGE_DIR/usr/lib/anduinos-grub/bootnext$suffix.efi"
    install -Dm644 "$work/keyboards.tsv" "$APKG_STAGE_DIR/usr/share/anduinos-grub/unlock-keyboards.tsv"
    install -m755 scripts/grub-multi-install "$APKG_STAGE_DIR/usr/lib/grub/grub-multi-install"
    mkdir -p "$doc" deploy
    cp "$APKG_INPUTS_DIR/manifest.json" "$work/sbat.csv" "$work/modules.txt" "$doc/"
    cp "$tools/usr/share/doc/grub2-common/copyright" "$doc/copyright"
    # Explicit IncludeFile entries retain apkg's service lifecycle generation.
    for service in grub2-common.service grub-initrd-fallback.service; do
        install -m644 "$tools/usr/lib/systemd/system/$service" "deploy/$service"
    done
}

verify_package_files() {
    local executable
    for executable in \
        usr/sbin/update-grub \
        usr/sbin/grub-mkconfig \
        usr/sbin/grub-install \
        usr/bin/grub-mkimage \
        etc/grub.d/00_header \
        etc/grub.d/05_debian_theme \
        etc/grub.d/30_os-prober; do
        test -x "$APKG_STAGE_DIR/$executable"
        sh -n "$APKG_STAGE_DIR/$executable" 2>/dev/null || true
    done
    sh -n "$APKG_STAGE_DIR/usr/sbin/grub-mkconfig"
    sh -n "$APKG_STAGE_DIR/etc/grub.d/00_header"
    sh -n "$APKG_STAGE_DIR/etc/grub.d/30_os-prober"
    test -s "$APKG_STAGE_DIR/usr/lib/anduinos-grub/bootnext$suffix.efi"
    test -s "$APKG_STAGE_DIR/usr/share/grub/default/grub"
    if grep -Eq '@(GRUB|DEFAULT)_' "$APKG_STAGE_DIR/usr/share/grub/default/grub"; then
        echo 'Unexpanded GRUB defaults template' >&2; exit 1
    fi
}

# apkg Fetch supplies verified, extracted inputs; this script only assembles files.
# No installation, chroot, container, or upstream maintainer script is needed.
resolve_architectures
validate_input_versions
assemble_efi
compile_bootnext
stage_package_files
verify_package_files
