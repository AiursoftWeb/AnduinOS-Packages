/*
 * AnduinOS UEFI BootNext helper (bootnextx64.efi / bootnextaa64.efi)
 *
 * Chainloaded from GRUB under Secure Boot (signed by the machine's unified MOK):
 *   chainloader "${fw_path}/bootnextx64.efi" --partuuid <GPT-UUID> --loader /EFI/Microsoft/Boot/bootmgfw.efi
 *
 * Dynamically locates the matching BootXXXX NVRAM entry by GPT PARTUUID + loader path,
 * writes UEFI BootNext (never modifying BootOrder), and triggers EfiResetCold so firmware
 * cold-boots Windows directly with pristine TPM PCR 7 and PCR 4.
 *
 * Returns a non-zero EFI_STATUS without rebooting if arguments are invalid, no matching
 * NVRAM entry exists, or SetVariable("BootNext") fails, allowing GRUB to fall through.
 */

#include "uefi.h"

static void puts_ascii(EFI_SYSTEM_TABLE *st, const char *s) {
    if (!st || !st->ConOut || !st->ConOut->OutputString) return;
    CHAR16 buf[128];
    size_t n = 0;
    while (*s) {
        if (*s == '\n') {
            buf[n++] = '\r';
            if (n >= 126) {
                buf[n] = 0;
                st->ConOut->OutputString(st->ConOut, buf);
                n = 0;
            }
        }
        buf[n++] = (CHAR16)(uint8_t)(*s++);
        if (n >= 126) {
            buf[n] = 0;
            st->ConOut->OutputString(st->ConOut, buf);
            n = 0;
        }
    }
    if (n > 0) {
        buf[n] = 0;
        st->ConOut->OutputString(st->ConOut, buf);
    }
}

static void put_hex16(EFI_SYSTEM_TABLE *st, uint16_t v) {
    static const char hex[] = "0123456789ABCDEF";
    char s[5] = {
        hex[(v >> 12) & 0xF],
        hex[(v >> 8)  & 0xF],
        hex[(v >> 4)  & 0xF],
        hex[ v        & 0xF],
        0
    };
    puts_ascii(st, s);
}

static int mem_eq(const void *a, const void *b, size_t n) {
    const uint8_t *pa = (const uint8_t *)a;
    const uint8_t *pb = (const uint8_t *)b;
    for (size_t i = 0; i < n; i++) {
        if (pa[i] != pb[i]) return 0;
    }
    return 1;
}

static int hex_val(CHAR16 c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static CHAR16 to_lower16(CHAR16 c) {
    if (c >= 'A' && c <= 'Z') return (CHAR16)(c + ('a' - 'A'));
    return c;
}

static int parse_hex_byte16(const CHAR16 *p, uint8_t *out) {
    int hi = hex_val(p[0]);
    int lo = hex_val(p[1]);
    if (hi < 0 || lo < 0) return 0;
    *out = (uint8_t)((hi << 4) | lo);
    return 1;
}

/* Convert standard RFC 4122 UUID string to UEFI mixed-endian 16-byte GPT GUID. */
static int parse_gpt_uuid16(const CHAR16 *s, size_t len, uint8_t out[16]) {
    if (len != 36) return 0;
    if (s[8] != '-' || s[13] != '-' || s[18] != '-' || s[23] != '-') return 0;
    uint8_t raw[16];
    const size_t pos[16] = {
        0, 2, 4, 6,
        9, 11,
        14, 16,
        19, 21,
        24, 26, 28, 30, 32, 34
    };
    for (int i = 0; i < 16; i++) {
        if (!parse_hex_byte16(s + pos[i], &raw[i])) return 0;
    }
    out[0] = raw[3]; out[1] = raw[2]; out[2] = raw[1]; out[3] = raw[0];
    out[4] = raw[5]; out[5] = raw[4];
    out[6] = raw[7]; out[7] = raw[6];
    for (int i = 8; i < 16; i++) out[i] = raw[i];
    return 1;
}

static int token_eq_ascii(const CHAR16 *tok, size_t len, const char *lit) {
    size_t i = 0;
    while (i < len && lit[i]) {
        if (tok[i] != (CHAR16)(uint8_t)lit[i]) return 0;
        i++;
    }
    return i == len && lit[i] == '\0';
}

/* Normalize EFI path: '/' -> '\', lowercase, strip leading '\', collapse duplicates. */
static size_t normalize_path16(const CHAR16 *src, size_t src_len, CHAR16 *dst, size_t dst_cap) {
    size_t j = 0;
    for (size_t i = 0; i < src_len && src[i] != 0; i++) {
        CHAR16 c = src[i];
        if (c == '/') c = '\\';
        c = to_lower16(c);
        if (j == 0 && c == '\\') continue;
        if (c == '\\' && j > 0 && dst[j - 1] == '\\') continue;
        if (j + 1 >= dst_cap) return 0;
        dst[j++] = c;
    }
    while (j > 0 && dst[j - 1] == '\\') j--;
    dst[j] = 0;
    return j;
}

static int path_eq16(const CHAR16 *a, size_t alen, const CHAR16 *b, size_t blen) {
    if (alen != blen) return 0;
    for (size_t i = 0; i < alen; i++) {
        if (a[i] != b[i]) return 0;
    }
    return 1;
}

static int match_boot_option(
    EFI_SYSTEM_TABLE *st,
    uint16_t boot_num,
    const uint8_t target_guid[16],
    const CHAR16 *target_loader,
    size_t target_loader_len)
{
    static const CHAR16 hex16[] = u"0123456789ABCDEF";
    CHAR16 name[9] = {
        'B', 'o', 'o', 't',
        hex16[(boot_num >> 12) & 0xF],
        hex16[(boot_num >> 8)  & 0xF],
        hex16[(boot_num >> 4)  & 0xF],
        hex16[ boot_num        & 0xF],
        0
    };

    UINTN size = 0;
    EFI_STATUS status = st->RuntimeServices->GetVariable(name, &EFI_GLOBAL_VARIABLE, NULL, &size, NULL);
    if (status != EFI_BUFFER_TOO_SMALL || size < 10 || size > 65536) {
        return 0;
    }

    UINT8 *buf = NULL;
    if (EFI_ERROR(st->BootServices->AllocatePool(EfiLoaderData, size, (VOID **)&buf))) {
        return 0;
    }

    int matched = 0;
    status = st->RuntimeServices->GetVariable(name, &EFI_GLOBAL_VARIABLE, NULL, &size, buf);
    if (!EFI_ERROR(status) && size >= 6) {
        uint16_t fp_list_len = (uint16_t)(buf[4] | ((uint16_t)buf[5] << 8));
        size_t off = 6;
        while (off + 2 <= size) {
            uint16_t ch = (uint16_t)(buf[off] | ((uint16_t)buf[off + 1] << 8));
            off += 2;
            if (ch == 0) break;
        }
        if (fp_list_len <= size - off) {
            size_t dp_end = off + fp_list_len;
            int guid_ok = 0;
            CHAR16 raw_path[256];
            size_t raw_len = 0;

            size_t pos = off;
            while (pos + 4 <= dp_end) {
                uint8_t type = buf[pos];
                uint8_t sub  = buf[pos + 1];
                uint16_t len = (uint16_t)(buf[pos + 2] | ((uint16_t)buf[pos + 3] << 8));
                if (len < 4 || len > dp_end - pos) break;
                if (type == 0x7F && sub == 0xFF) break;

                /* Media Device Path (0x04) -> Hard Drive (0x01), GPT signature (0x02). */
                if (type == 0x04 && sub == 0x01 && len >= sizeof(HARDDRIVE_DEVICE_PATH)) {
                    const HARDDRIVE_DEVICE_PATH *hd = (const HARDDRIVE_DEVICE_PATH *)(buf + pos);
                    if (hd->SignatureType == 0x02 && mem_eq(hd->Signature, target_guid, 16)) {
                        guid_ok = 1;
                    }
                }
                /* Media Device Path (0x04) -> File Path (0x04). */
                if (type == 0x04 && sub == 0x04 && len > 4) {
                    size_t nchars = (len - 4) / 2;
                    for (size_t i = 0; i < nchars; i++) {
                        CHAR16 ch = (CHAR16)(buf[pos + 4 + i * 2] | ((uint16_t)buf[pos + 5 + i * 2] << 8));
                        if (ch == 0) break;
                        if (raw_len + 1 < 256) raw_path[raw_len++] = ch;
                    }
                    if (raw_len + 1 < 256 && raw_len > 0 && raw_path[raw_len - 1] != '\\') {
                        raw_path[raw_len++] = '\\';
                    }
                }
                pos += len;
            }
            raw_path[raw_len] = 0;

            CHAR16 norm_path[256];
            size_t norm_len = normalize_path16(raw_path, raw_len, norm_path, 256);
            if (guid_ok && norm_len > 0 && path_eq16(norm_path, norm_len, target_loader, target_loader_len)) {
                matched = 1;
            }
        }
    }

    st->BootServices->FreePool(buf);
    return matched;
}

static int parse_boot_var_name(const CHAR16 *name, uint16_t *out_num) {
    if (name[0] != 'B' || name[1] != 'o' || name[2] != 'o' || name[3] != 't') return 0;
    uint16_t v = 0;
    for (int i = 4; i < 8; i++) {
        int h = hex_val(name[i]);
        if (h < 0) return 0;
        v = (uint16_t)((v << 4) | h);
    }
    if (name[8] != 0) return 0;
    *out_num = v;
    return 1;
}

EFI_STATUS EFIAPI efi_main(EFI_HANDLE ImageHandle, EFI_SYSTEM_TABLE *SystemTable) {
    EFI_LOADED_IMAGE_PROTOCOL *li = NULL;
    EFI_STATUS status = SystemTable->BootServices->HandleProtocol(
        ImageHandle, &EFI_LOADED_IMAGE_PROTOCOL_GUID, (VOID **)&li);
    if (EFI_ERROR(status) || !li || !li->LoadOptions || li->LoadOptionsSize < 2) {
        puts_ascii(SystemTable, "AnduinOS BootNext: missing arguments\n");
        return EFI_INVALID_PARAMETER;
    }

    const CHAR16 *opts = (const CHAR16 *)li->LoadOptions;
    size_t max_chars = li->LoadOptionsSize / sizeof(CHAR16);
    size_t opt_len = 0;
    while (opt_len < max_chars && opts[opt_len] != 0) opt_len++;

    uint8_t target_guid[16];
    int have_guid = 0;
    CHAR16 target_loader[256];
    size_t target_loader_len = 0;
    int expect = 0;

    size_t i = 0;
    while (i < opt_len) {
        while (i < opt_len && (opts[i] == ' ' || opts[i] == '\t' || opts[i] == '\r' || opts[i] == '\n')) i++;
        if (i >= opt_len) break;
        size_t start = i;
        while (i < opt_len && opts[i] != ' ' && opts[i] != '\t' && opts[i] != '\r' && opts[i] != '\n') i++;
        size_t tlen = i - start;

        if (expect == 1) {
            have_guid = parse_gpt_uuid16(opts + start, tlen, target_guid);
            expect = 0;
        } else if (expect == 2) {
            target_loader_len = normalize_path16(opts + start, tlen, target_loader, 256);
            expect = 0;
        } else if (token_eq_ascii(opts + start, tlen, "--partuuid")) {
            expect = 1;
        } else if (token_eq_ascii(opts + start, tlen, "--loader")) {
            expect = 2;
        }
    }

    if (!have_guid || target_loader_len == 0) {
        puts_ascii(SystemTable, "AnduinOS BootNext: invalid arguments\n");
        return EFI_INVALID_PARAMETER;
    }

    int found = 0;
    uint16_t found_num = 0;

    /* Pass 1: Search BootOrder entries in firmware priority order. */
    UINTN bo_size = 0;
    status = SystemTable->RuntimeServices->GetVariable(u"BootOrder", &EFI_GLOBAL_VARIABLE, NULL, &bo_size, NULL);
    if (status == EFI_BUFFER_TOO_SMALL && bo_size >= 2 && bo_size <= 4096) {
        UINT16 *bo = NULL;
        if (!EFI_ERROR(SystemTable->BootServices->AllocatePool(EfiLoaderData, bo_size, (VOID **)&bo))) {
            if (!EFI_ERROR(SystemTable->RuntimeServices->GetVariable(u"BootOrder", &EFI_GLOBAL_VARIABLE, NULL, &bo_size, bo))) {
                size_t count = bo_size / sizeof(UINT16);
                for (size_t k = 0; k < count; k++) {
                    if (match_boot_option(SystemTable, bo[k], target_guid, target_loader, target_loader_len)) {
                        found = 1;
                        found_num = bo[k];
                        break;
                    }
                }
            }
            SystemTable->BootServices->FreePool(bo);
        }
    }

    /* Pass 2: Fallback scan of all BootXXXX NVRAM entries (including inactive entries). */
    if (!found) {
        CHAR16 var_name[128];
        var_name[0] = 0;
        EFI_GUID var_guid = {0};
        for (int iter = 0; iter < 512; iter++) {
            UINTN name_size = sizeof(var_name);
            status = SystemTable->RuntimeServices->GetNextVariableName(&name_size, var_name, &var_guid);
            if (EFI_ERROR(status)) break;
            if (!mem_eq(&var_guid, &EFI_GLOBAL_VARIABLE, sizeof(EFI_GUID))) continue;
            uint16_t num = 0;
            if (!parse_boot_var_name(var_name, &num)) continue;
            if (match_boot_option(SystemTable, num, target_guid, target_loader, target_loader_len)) {
                found = 1;
                found_num = num;
                break;
            }
        }
    }

    if (!found) {
        puts_ascii(SystemTable, "AnduinOS BootNext: no matching UEFI boot entry; falling back\n");
        return EFI_NOT_FOUND;
    }

    UINT32 attrs = EFI_VARIABLE_NON_VOLATILE | EFI_VARIABLE_BOOTSERVICE_ACCESS | EFI_VARIABLE_RUNTIME_ACCESS;
    status = SystemTable->RuntimeServices->SetVariable(
        u"BootNext", &EFI_GLOBAL_VARIABLE, attrs, sizeof(UINT16), &found_num);
    if (EFI_ERROR(status)) {
        puts_ascii(SystemTable, "AnduinOS BootNext: failed to set BootNext; falling back\n");
        return status;
    }

    puts_ascii(SystemTable, "AnduinOS BootNext: booting Boot");
    put_hex16(SystemTable, found_num);
    puts_ascii(SystemTable, "...\n");

    SystemTable->RuntimeServices->ResetSystem(EfiResetCold, EFI_SUCCESS, 0, NULL);
    SystemTable->RuntimeServices->ResetSystem(EfiResetWarm, EFI_SUCCESS, 0, NULL);
    return EFI_SUCCESS;
}
