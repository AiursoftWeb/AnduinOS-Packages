"""Patch upstream Ubuntu GRUB scripts so AnduinOS owns boot timeout policy.

Applied at package build time against the extracted ``grub2-common`` payload:
1. ``etc/grub.d/00_header``:
   - Adds ``cryptodisk`` to ``check_writable`` so GRUB does not attempt to call
     ``save_env recordfail`` on read-only LUKS devices at boot.
   - Keeps ``terminal_output`` on ``console`` (preserving any non-gfxterm
     outputs such as ``serial``) when the pre-boot unlock ran in text mode
     (watchdog fallback, ``Shift`` hotkey, or persistent text unlock).
   - Removes Ubuntu's ``recordfail_broken=1`` unconditional 30-second EFI
     override and wraps ``make_timeout`` in ``ANDUINOS_BOOT_POLICY`` markers.
2. ``etc/grub.d/30_os-prober``:
   - Neutralizes ``adjust_timeout`` so foreign OS discovery only emits boot
     entries without mutating ``timeout`` or ``timeout_style``.
   - Replays cached ``30_os-prober`` entries from the existing ``grub.cfg`` when
     invoked in cache-only mode (e.g. Btrfs snapshot menu refreshes), preserving
     foreign OS boot entries without mounting foreign partitions.
3. ``usr/sbin/grub-mkconfig``:
   - Invokes ``anduinos_boot_policy finalize-grub-cfg`` after all ``/etc/grub.d``
     generators complete and before ``grub-script-check`` and atomic replacement.
4. ``usr/share/grub/default/grub``:
   - Replaces Ubuntu's misleading ``GRUB_TIMEOUT_STYLE=hidden`` /
     ``GRUB_TIMEOUT=0`` template defaults with
     ``ANDUINOS_BOOT_TIMEOUT_POLICY=automatic``.

Any unexpected upstream script change fails the build immediately.
"""

from __future__ import annotations

from pathlib import Path
import sys


HEADER_WRITABLE_OLD = """      case "$abstraction" in
        diskfilter | lvm)
"""

HEADER_WRITABLE_NEW = """      case "$abstraction" in
        cryptodisk | diskfilter | lvm)
"""

HEADER_TERMINAL_OUTPUT_OLD = """case x${GRUB_TERMINAL_OUTPUT} in
  x)
    # Just use the native terminal
  ;;
  x*)
    cat << EOF
terminal_output ${GRUB_TERMINAL_OUTPUT}
EOF
  ;;
esac
"""

HEADER_TERMINAL_OUTPUT_NEW = """case x${GRUB_TERMINAL_OUTPUT} in
  x)
    # Just use the native terminal
  ;;
  x*)
    if [ "x$gfxterm" = x1 ]; then
      anduinos_text_terminal_output=""
      for x in ${GRUB_TERMINAL_OUTPUT}; do
        if [ xgfxterm = "x$x" ]; then
          case " ${anduinos_text_terminal_output} ${GRUB_TERMINAL_OUTPUT} " in
            *" console "*) ;;
            *) anduinos_text_terminal_output="${anduinos_text_terminal_output:+$anduinos_text_terminal_output }console" ;;
          esac
        else
          anduinos_text_terminal_output="${anduinos_text_terminal_output:+$anduinos_text_terminal_output }$x"
        fi
      done
      cat << EOF
if [ "\\${anduinos_unlock_in_text}" = "1" ]; then
  terminal_output ${anduinos_text_terminal_output}
elif [ "\\${anduinos_unlock_mode}" = "text" ]; then
  terminal_output ${anduinos_text_terminal_output}
else
  terminal_output ${GRUB_TERMINAL_OUTPUT}
fi
EOF
    else
      cat << EOF
terminal_output ${GRUB_TERMINAL_OUTPUT}
EOF
    fi
  ;;
esac
"""

HEADER_TIMEOUT_OLD = """if [ "$recordfail_broken" = 1 ]; then
  cat << EOF
if [ \\$grub_platform = efi ]; then
  set timeout=${GRUB_RECORDFAIL_TIMEOUT:-30}
  if [ x\\$feature_timeout_style = xy ] ; then
    set timeout_style=menu
  fi
fi
EOF
fi
}

if [ "x$GRUB_BUTTON_CMOS_ADDRESS" != "x" ]; then
    cat <<EOF
if cmostest $GRUB_BUTTON_CMOS_ADDRESS ; then
EOF
make_timeout "${GRUB_HIDDEN_TIMEOUT_BUTTON}" "${GRUB_TIMEOUT_BUTTON}" "${GRUB_TIMEOUT_STYLE_BUTTON}"
echo else
make_timeout "${GRUB_HIDDEN_TIMEOUT}" "${GRUB_TIMEOUT}" "${GRUB_TIMEOUT_STYLE}"
echo fi
else
make_timeout "${GRUB_HIDDEN_TIMEOUT}" "${GRUB_TIMEOUT}" "${GRUB_TIMEOUT_STYLE}"
fi
"""

HEADER_TIMEOUT_NEW = """}

if [ "x$GRUB_BUTTON_CMOS_ADDRESS" != "x" ]; then
    cat <<EOF
if cmostest $GRUB_BUTTON_CMOS_ADDRESS ; then
EOF
make_timeout "${GRUB_HIDDEN_TIMEOUT_BUTTON}" "${GRUB_TIMEOUT_BUTTON}" "${GRUB_TIMEOUT_STYLE_BUTTON}"
echo else
make_timeout "${GRUB_HIDDEN_TIMEOUT}" "${GRUB_TIMEOUT}" "${GRUB_TIMEOUT_STYLE}"
echo fi
else
echo "### BEGIN ANDUINOS_BOOT_POLICY ###"
make_timeout "${GRUB_HIDDEN_TIMEOUT}" "${GRUB_TIMEOUT}" "${GRUB_TIMEOUT_STYLE}"
echo "### END ANDUINOS_BOOT_POLICY ###"
fi
"""

OS_PROBER_OLD = """adjust_timeout () {
  if [ "$quick_boot" = 1 ] && [ "x${found_other_os}" != "x" ]; then
    cat << EOF
set timeout_style=menu
if [ "\\${timeout}" = 0 ]; then
  set timeout=10
fi
EOF
  fi
}

if ! command -v os-prober > /dev/null || ! command -v linux-boot-prober > /dev/null ; then
  # missing os-prober and/or linux-boot-prober
  exit 0
elif [ "x${GRUB_DISABLE_OS_PROBER}" = "xauto" ]; then
  # UBUNTU: We do not want to disable os-prober on upgrades if we found items before.
  if test -e /boot/grub/grub.cfg && ! grep -q osprober /boot/grub/grub.cfg; then
    grub_warn "$(gettext_printf "os-prober will not be executed to detect other bootable partitions.\\nSystems on them will not be added to the GRUB boot configuration.\\nCheck GRUB_DISABLE_OS_PROBER documentation entry.")"
    exit 0
  fi
fi

if [ "x${GRUB_DISABLE_OS_PROBER}" = "xtrue" ]; then
  grub_warn "$(gettext_printf "os-prober will not be executed to detect other bootable partitions.\\nSystems on them will not be added to the GRUB boot configuration.\\nCheck GRUB_DISABLE_OS_PROBER documentation entry.")"
  exit 0
fi

grub_warn "$(gettext_printf "os-prober will be executed to detect other bootable partitions.\\nIts output will be used to detect bootable binaries on them and create new boot entries.")"
"""

OS_PROBER_NEW = """adjust_timeout () {
  # AnduinOS resolves boot timeout centrally after all generators run.
  :
}

anduinos_os_prober_bin="$(command -v os-prober 2>/dev/null || true)"
anduinos_os_prober_cache_only=0
if [ "${ANDUINOS_OS_PROBER_CACHE_ONLY:-0}" = "1" ] || { [ -n "${anduinos_os_prober_bin}" ] && [ "${anduinos_os_prober_bin}" != "/usr/bin/os-prober" ] && [ "${anduinos_os_prober_bin}" != "/bin/os-prober" ]; }; then
  anduinos_os_prober_cache_only=1
fi

if [ "${anduinos_os_prober_cache_only}" != "1" ] && { ! command -v os-prober > /dev/null || ! command -v linux-boot-prober > /dev/null; } ; then
  # missing os-prober and/or linux-boot-prober
  exit 0
elif [ "x${GRUB_DISABLE_OS_PROBER}" = "xauto" ]; then
  # UBUNTU: We do not want to disable os-prober on upgrades if we found items before.
  if test -e "${ANDUINOS_PREVIOUS_GRUB_CFG:-/boot/grub/grub.cfg}" && ! grep -q osprober "${ANDUINOS_PREVIOUS_GRUB_CFG:-/boot/grub/grub.cfg}"; then
    grub_warn "$(gettext_printf "os-prober will not be executed to detect other bootable partitions.\\nSystems on them will not be added to the GRUB boot configuration.\\nCheck GRUB_DISABLE_OS_PROBER documentation entry.")"
    exit 0
  fi
fi

if [ "x${GRUB_DISABLE_OS_PROBER}" = "xtrue" ]; then
  grub_warn "$(gettext_printf "os-prober will not be executed to detect other bootable partitions.\\nSystems on them will not be added to the GRUB boot configuration.\\nCheck GRUB_DISABLE_OS_PROBER documentation entry.")"
  exit 0
fi

if [ "${anduinos_os_prober_cache_only}" = "1" ]; then
  python3 -m anduinos_boot_policy replay-cached-os-prober "${ANDUINOS_PREVIOUS_GRUB_CFG:-/boot/grub/grub.cfg}"
  exit 0
fi

grub_warn "$(gettext_printf "os-prober will be executed to detect other bootable partitions.\\nIts output will be used to detect bootable binaries on them and create new boot entries.")"
"""

MKCONFIG_OLD = """if test "x${grub_cfg}" != "x"; then
  rm -f "${grub_cfg}.new"
  oldumask=$(umask); umask 077
  exec > "${grub_cfg}.new"
  umask $oldumask
fi
gettext "Generating grub configuration file ..." >&2
echo >&2

cat << EOF
#
# DO NOT EDIT THIS FILE
#
# It is automatically generated by $self using templates
# from ${grub_mkconfig_dir} and settings from ${sysconfdir}/default/grub
#
EOF


for i in "${grub_mkconfig_dir}"/* ; do
  case "$i" in
    # emacsen backup files. FIXME: support other editors
    *~) ;;
    # emacsen autosave files. FIXME: support other editors
    */\\#*\\#) ;;
    *)
      if grub_file_is_not_garbage "$i" && test -x "$i" ; then
        echo
        echo "### BEGIN $i ###"
        "$i"
        echo "### END $i ###"
      fi
    ;;
  esac
done

if test "x${grub_cfg}" != "x" ; then
  if ! ${grub_script_check} ${grub_cfg}.new; then
    # TRANSLATORS: %s is replaced by filename
    gettext_printf "Syntax errors are detected in generated GRUB config file.
Ensure that there are no errors in /etc/default/grub
and /etc/grub.d/* files or please file a bug report with
%s file attached." "${grub_cfg}.new" >&2
    echo >&2
    exit 1
  else
    # none of the children aborted with error, install the new grub.cfg
    oldumask=$(umask)
    umask 077
    cat ${grub_cfg}.new > ${grub_cfg}
    umask $oldumask
    rm -f ${grub_cfg}.new
  fi
fi
"""

MKCONFIG_NEW = """if [ -n "${ANDUINOS_PREVIOUS_GRUB_CFG:-}" ]; then
  export ANDUINOS_PREVIOUS_GRUB_CFG
elif [ -n "${grub_cfg}" ] && [ -s "${grub_cfg}" ]; then
  export ANDUINOS_PREVIOUS_GRUB_CFG="${grub_cfg}"
elif [ -n "${grub_cfg}" ] && [ -s "$(dirname "${grub_cfg}")/grub.cfg" ]; then
  export ANDUINOS_PREVIOUS_GRUB_CFG="$(dirname "${grub_cfg}")/grub.cfg"
else
  export ANDUINOS_PREVIOUS_GRUB_CFG="/boot/grub/grub.cfg"
fi
oldumask=$(umask); umask 077
if test "x${grub_cfg}" != "x"; then
  rm -f "${grub_cfg}.new"
  anduinos_cfg_buf="${grub_cfg}.new"
  : > "${anduinos_cfg_buf}"
else
  anduinos_cfg_buf="$(mktemp "${TMPDIR:-/tmp}/grub-mkconfig.XXXXXXXXXX")"
  trap 'rm -f "${anduinos_cfg_buf}"' EXIT HUP INT TERM
fi
umask $oldumask
gettext "Generating grub configuration file ..." >&2
echo >&2

(
cat << EOF
#
# DO NOT EDIT THIS FILE
#
# It is automatically generated by $self using templates
# from ${grub_mkconfig_dir} and settings from ${sysconfdir}/default/grub
#
EOF


for i in "${grub_mkconfig_dir}"/* ; do
  case "$i" in
    # emacsen backup files. FIXME: support other editors
    *~) ;;
    # emacsen autosave files. FIXME: support other editors
    */\\#*\\#) ;;
    *)
      if grub_file_is_not_garbage "$i" && test -x "$i" ; then
        echo
        echo "### BEGIN $i ###"
        "$i"
        echo "### END $i ###"
      fi
    ;;
  esac
done
) > "${anduinos_cfg_buf}"

if [ -n "${ANDUINOS_GRUBDIR:-}" ]; then
  anduinos_grubdir="${ANDUINOS_GRUBDIR}"
elif [ -n "${grub_cfg}" ]; then
  anduinos_grubdir="$(dirname "${grub_cfg}")"
else
  anduinos_grubdir="/boot/grub"
fi

python3 -m anduinos_boot_policy finalize-grub-cfg "${anduinos_cfg_buf}" \\
  --sysconfdir "${sysconfdir}" \\
  --grubdir "${anduinos_grubdir}" \\
  --grub-probe "${grub_probe}"

if test "x${grub_cfg}" != "x" ; then
  if ! ${grub_script_check} "${grub_cfg}.new"; then
    # TRANSLATORS: %s is replaced by filename
    gettext_printf "Syntax errors are detected in generated GRUB config file.
Ensure that there are no errors in /etc/default/grub
and /etc/grub.d/* files or please file a bug report with
%s file attached." "${grub_cfg}.new" >&2
    echo >&2
    exit 1
  else
    # none of the children aborted with error, install the new grub.cfg
    if [ -L "${grub_cfg}" ]; then
      oldumask=$(umask)
      umask 077
      cat "${grub_cfg}.new" > "${grub_cfg}"
      umask $oldumask
      rm -f "${grub_cfg}.new"
    else
      if [ -f "${grub_cfg}" ]; then
        chmod --reference="${grub_cfg}" "${grub_cfg}.new"
      fi
      mv -f "${grub_cfg}.new" "${grub_cfg}"
    fi
  fi
else
  if ! ${grub_script_check} "${anduinos_cfg_buf}"; then
    gettext_printf "Syntax errors are detected in generated GRUB config file.
Ensure that there are no errors in /etc/default/grub
and /etc/grub.d/* files or please file a bug report with
%s file attached." "${anduinos_cfg_buf}" >&2
    echo >&2
    exit 1
  fi
  cat "${anduinos_cfg_buf}"
  rm -f "${anduinos_cfg_buf}"
fi
"""

DEFAULTS_OLD = """GRUB_DEFAULT=0
GRUB_TIMEOUT_STYLE=hidden
GRUB_TIMEOUT=0
"""

DEFAULTS_NEW = """GRUB_DEFAULT=0
# AnduinOS automatic boot timeout policy:
#   3s hidden (single OS with boot failure detection), 3s menu (single OS without
#   boot failure detection), or 10s menu (multiple operating systems).
# Set GRUB_TIMEOUT=<seconds> (including 0 or -1) to override explicitly.
ANDUINOS_BOOT_TIMEOUT_POLICY=automatic
"""


def _replace_once(source: str, old: str, new: str, label: str) -> str:
    if source.count(old) != 1 or new in source:
        raise ValueError(f"Upstream {label} changed; review patch-boot-policy.py")
    return source.replace(old, new, 1)


def patch_header(source: str) -> str:
    patched = _replace_once(
        source, HEADER_WRITABLE_OLD, HEADER_WRITABLE_NEW, "00_header check_writable"
    )
    patched = _replace_once(
        patched,
        HEADER_TERMINAL_OUTPUT_OLD,
        HEADER_TERMINAL_OUTPUT_NEW,
        "00_header terminal_output",
    )
    return _replace_once(
        patched, HEADER_TIMEOUT_OLD, HEADER_TIMEOUT_NEW, "00_header make_timeout"
    )


def patch_os_prober(source: str) -> str:
    return _replace_once(source, OS_PROBER_OLD, OS_PROBER_NEW, "30_os-prober")


def patch_mkconfig(source: str) -> str:
    return _replace_once(source, MKCONFIG_OLD, MKCONFIG_NEW, "grub-mkconfig")


def patch_defaults(source: str) -> str:
    return _replace_once(source, DEFAULTS_OLD, DEFAULTS_NEW, "default/grub")


def patch_stage_dir(stage_dir: Path) -> None:
    targets = (
        (stage_dir / "etc/grub.d/00_header", patch_header),
        (stage_dir / "etc/grub.d/30_os-prober", patch_os_prober),
        (stage_dir / "usr/sbin/grub-mkconfig", patch_mkconfig),
        (stage_dir / "usr/share/grub/default/grub", patch_defaults),
    )
    for path, transform in targets:
        path.write_text(
            transform(path.read_text(encoding="utf-8")), encoding="utf-8"
        )


if __name__ == "__main__":
    patch_stage_dir(Path(sys.argv[1]))
