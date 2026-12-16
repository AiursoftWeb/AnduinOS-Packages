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

#define MAX_PATH_CHARS     256
#define MAX_OPTION_BYTES   65536
#define MAX_BOOTORDER_SIZE 4096
#define MAX_VARNAME_BYTES  4096
#define MAX_NVRAM_VARS     4096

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

static void mem_copy(void *dst, const void *src, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    for (size_t i = 0; i < n; i++) d[i] = s[i];
}

static uint16_t read_le16(const uint8_t *p) {
    return (uint16_t)(p[0] | ((uint16_t)p[1] << 8));
}

static uint32_t read_le32(const uint8_t *p) {
    return (uint32_t)p[0]
        | ((uint32_t)p[1] << 8)
        | ((uint32_t)p[2] << 16)
        | ((uint32_t)p[3] << 24);
}

static int hex_val(CHAR16 c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static CHAR16 to_lower16(CHAR16 c) {
    return (c >= 'A' && c <= 'Z') ? (CHAR16)(c + ('a' - 'A')) : c;
}

/* Convert standard RFC 4122 UUID string to UEFI mixed-endian 16-byte GPT GUID. */
static int parse_gpt_uuid16(const CHAR16 *s, size_t len, uint8_t out[16]) {
    if (len != 36) return 0;
    if (s[8] != '-' || s[13] != '-' || s[18] != '-' || s[23] != '-') return 0;
    static const uint8_t pos[16] = {
        0, 2, 4, 6, 9, 11, 14, 16, 19, 21, 24, 26, 28, 30, 32, 34
    };
    uint8_t raw[16];
    for (int i = 0; i < 16; i++) {
        int hi = hex_val(s[pos[i]]);
        int lo = hex_val(s[pos[i] + 1]);
        if (hi < 0 || lo < 0) return 0;
        raw[i] = (uint8_t)((hi << 4) | lo);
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

/* Normalize EFI path: '/' -> '\', lowercase, strip leading/trailing '\', collapse duplicates. */
static size_t normalize_path16(const CHAR16 *src, size_t src_len, CHAR16 *dst, size_t dst_cap) {
    size_t j = 0;
    for (size_t i = 0; i < src_len && src[i] != 0; i++) {
        CHAR16 c = to_lower16(src[i] == '/' ? '\\' : src[i]);
        if (j == 0 && c == '\\') continue;
        if (c == '\\' && j > 0 && dst[j - 1] == '\\') continue;
        if (j + 1 >= dst_cap) return 0;
        dst[j++] = c;
    }
    while (j > 0 && dst[j - 1] == '\\') j--;
    dst[j] = 0;
    return j;
}

static int parse_args(
    const CHAR16 *opts,
    size_t opt_len,
    uint8_t target_guid[16],
    CHAR16 target_loader[MAX_PATH_CHARS],
    size_t *target_loader_len)
{
    int have_guid = 0;
    size_t loader_len = 0;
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
            loader_len = normalize_path16(opts + start, tlen, target_loader, MAX_PATH_CHARS);
            expect = 0;
        } else if (token_eq_ascii(opts + start, tlen, "--partuuid")) {
            have_guid = 0;
            expect = 1;
        } else if (token_eq_ascii(opts + start, tlen, "--loader")) {
            loader_len = 0;
            expect = 2;
        }
    }

    *target_loader_len = loader_len;
    return expect == 0 && have_guid && loader_len > 0;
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
    if (status != EFI_BUFFER_TOO_SMALL || size < 10 || size > MAX_OPTION_BYTES) {
        return 0;
    }

    UINT8 *buf = NULL;
    if (EFI_ERROR(st->BootServices->AllocatePool(EfiLoaderData, size, (VOID **)&buf))) {
        return 0;
    }

    int matched = 0;
    status = st->RuntimeServices->GetVariable(name, &EFI_GLOBAL_VARIABLE, NULL, &size, buf);
    if (!EFI_ERROR(status) && size >= 8) {
        uint32_t attrs = read_le32(buf);
        uint16_t fp_list_len = read_le16(buf + 4);
        size_t off = 6;
        int desc_terminated = 0;
        while (off + 2 <= size) {
            uint16_t ch = read_le16(buf + off);
            off += 2;
            if (ch == 0) {
                desc_terminated = 1;
                break;
            }
        }
        if ((attrs & LOAD_OPTION_CATEGORY_MASK) == LOAD_OPTION_CATEGORY_BOOT
            && desc_terminated && fp_list_len <= size - off)
        {
            size_t dp_end = off + fp_list_len;
            int guid_ok = 0;
            int path_overflow = 0;
            CHAR16 raw_path[MAX_PATH_CHARS];
            size_t raw_len = 0;

            /* Inspect FilePathList[0] (the primary boot image device path). */
            size_t pos = off;
            while (pos + 4 <= dp_end) {
                uint8_t type = buf[pos];
                uint8_t sub  = buf[pos + 1];
                uint16_t len = read_le16(buf + pos + 2);
                if (len < 4 || len > dp_end - pos) break;
                if (type == 0x7F) break; /* End Instance (0x01) or End Entire (0xFF). */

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
                        CHAR16 ch = read_le16(buf + pos + 4 + i * 2);
                        if (ch == 0) break;
                        if (raw_len + 1 >= MAX_PATH_CHARS) {
                            path_overflow = 1;
                            break;
                        }
                        raw_path[raw_len++] = ch;
                    }
                    if (!path_overflow && raw_len > 0 && raw_path[raw_len - 1] != '\\') {
                        if (raw_len + 1 >= MAX_PATH_CHARS) {
                            path_overflow = 1;
                        } else {
                            raw_path[raw_len++] = '\\';
                        }
                    }
                }
                pos += len;
            }
            raw_path[raw_len] = 0;

            if (guid_ok && !path_overflow) {
                CHAR16 norm_path[MAX_PATH_CHARS];
                size_t norm_len = normalize_path16(raw_path, raw_len, norm_path, MAX_PATH_CHARS);
                if (norm_len == target_loader_len
                    && norm_len > 0
                    && mem_eq(norm_path, target_loader, norm_len * sizeof(CHAR16)))
                {
                    matched = 1;
                }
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

static int find_boot_option(
    EFI_SYSTEM_TABLE *st,
    const uint8_t target_guid[16],
    const CHAR16 *target_loader,
    size_t target_loader_len,
    uint16_t *out_num)
{
    /* Pass 1: Search BootOrder entries in firmware priority order. */
    UINTN bo_size = 0;
    EFI_STATUS status = st->RuntimeServices->GetVariable(
        u"BootOrder", &EFI_GLOBAL_VARIABLE, NULL, &bo_size, NULL);
    if (status == EFI_BUFFER_TOO_SMALL && bo_size >= 2 && bo_size <= MAX_BOOTORDER_SIZE) {
        UINT16 *bo = NULL;
        if (!EFI_ERROR(st->BootServices->AllocatePool(EfiLoaderData, bo_size, (VOID **)&bo))) {
            int found = 0;
            if (!EFI_ERROR(st->RuntimeServices->GetVariable(
                    u"BootOrder", &EFI_GLOBAL_VARIABLE, NULL, &bo_size, bo)))
            {
                size_t count = bo_size / sizeof(UINT16);
                for (size_t k = 0; k < count; k++) {
                    if (match_boot_option(st, bo[k], target_guid, target_loader, target_loader_len)) {
                        *out_num = bo[k];
                        found = 1;
                        break;
                    }
                }
            }
            st->BootServices->FreePool(bo);
            if (found) return 1;
        }
    }

    /* Pass 2: Fallback scan of all BootXXXX NVRAM entries, growing buffer if needed. */
    UINTN buf_cap = 256;
    CHAR16 *var_name = NULL;
    if (EFI_ERROR(st->BootServices->AllocatePool(EfiLoaderData, buf_cap, (VOID **)&var_name))) {
        return 0;
    }
    var_name[0] = 0;
    EFI_GUID var_guid = {0};
    int found = 0;

    for (int iter = 0; iter < MAX_NVRAM_VARS; iter++) {
        UINTN name_size = buf_cap;
        status = st->RuntimeServices->GetNextVariableName(&name_size, var_name, &var_guid);
        if (status == EFI_BUFFER_TOO_SMALL && name_size > buf_cap && name_size <= MAX_VARNAME_BYTES) {
            CHAR16 *grown = NULL;
            if (EFI_ERROR(st->BootServices->AllocatePool(EfiLoaderData, name_size, (VOID **)&grown))) {
                break;
            }
            mem_copy(grown, var_name, buf_cap);
            st->BootServices->FreePool(var_name);
            var_name = grown;
            buf_cap = name_size;
            status = st->RuntimeServices->GetNextVariableName(&name_size, var_name, &var_guid);
        }
        if (EFI_ERROR(status)) break;
        if (!mem_eq(&var_guid, &EFI_GLOBAL_VARIABLE, sizeof(EFI_GUID))) continue;
        uint16_t num = 0;
        if (!parse_boot_var_name(var_name, &num)) continue;
        if (match_boot_option(st, num, target_guid, target_loader, target_loader_len)) {
            *out_num = num;
            found = 1;
            break;
        }
    }

    st->BootServices->FreePool(var_name);
    return found;
}

EFI_STATUS EFIAPI efi_main(EFI_HANDLE ImageHandle, EFI_SYSTEM_TABLE *SystemTable) {
    if (!SystemTable || !SystemTable->BootServices || !SystemTable->RuntimeServices) {
        return EFI_INVALID_PARAMETER;
    }

    EFI_LOADED_IMAGE_PROTOCOL *li = NULL;
    EFI_STATUS status = SystemTable->BootServices->HandleProtocol(
        ImageHandle, &EFI_LOADED_IMAGE_PROTOCOL_GUID, (VOID **)&li);
    if (EFI_ERROR(status) || !li || !li->LoadOptions || li->LoadOptionsSize < sizeof(CHAR16)) {
        puts_ascii(SystemTable, "AnduinOS BootNext: missing arguments\n");
        return EFI_INVALID_PARAMETER;
    }

    const CHAR16 *opts = (const CHAR16 *)li->LoadOptions;
    size_t max_chars = li->LoadOptionsSize / sizeof(CHAR16);
    size_t opt_len = 0;
    while (opt_len < max_chars && opts[opt_len] != 0) opt_len++;

    uint8_t target_guid[16];
    CHAR16 target_loader[MAX_PATH_CHARS];
    size_t target_loader_len = 0;
    if (!parse_args(opts, opt_len, target_guid, target_loader, &target_loader_len)) {
        puts_ascii(SystemTable, "AnduinOS BootNext: invalid arguments\n");
        return EFI_INVALID_PARAMETER;
    }

    uint16_t found_num = 0;
    if (!find_boot_option(SystemTable, target_guid, target_loader, target_loader_len, &found_num)) {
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

    /* EfiResetCold should never return; clear BootNext before falling back. */
    SystemTable->RuntimeServices->SetVariable(u"BootNext", &EFI_GLOBAL_VARIABLE, 0, 0, NULL);
    return EFI_DEVICE_ERROR;
}
