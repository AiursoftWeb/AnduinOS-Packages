#ifndef ANDUINOS_BOOTNEXT_UEFI_H
#define ANDUINOS_BOOTNEXT_UEFI_H

#include <stddef.h>
#include <stdint.h>

#if defined(__x86_64__)
#define EFIAPI __attribute__((ms_abi))
#else
#define EFIAPI
#endif

typedef uint8_t  UINT8;
typedef uint16_t UINT16;
typedef uint32_t UINT32;
typedef uint64_t UINT64;
typedef uint64_t UINTN;
typedef uint16_t CHAR16;
typedef uint8_t  BOOLEAN;
typedef void     VOID;
typedef VOID    *EFI_HANDLE;
typedef UINTN    EFI_STATUS;

#define EFI_ERROR_BIT          (1ULL << 63)
#define EFI_SUCCESS            0ULL
#define EFI_INVALID_PARAMETER  (EFI_ERROR_BIT | 2ULL)
#define EFI_BUFFER_TOO_SMALL   (EFI_ERROR_BIT | 5ULL)
#define EFI_DEVICE_ERROR       (EFI_ERROR_BIT | 7ULL)
#define EFI_NOT_FOUND          (EFI_ERROR_BIT | 14ULL)
#define EFI_ERROR(s)           (((s) & EFI_ERROR_BIT) != 0)

#define EFI_VARIABLE_NON_VOLATILE        0x00000001U
#define EFI_VARIABLE_BOOTSERVICE_ACCESS  0x00000002U
#define EFI_VARIABLE_RUNTIME_ACCESS      0x00000004U

#define LOAD_OPTION_CATEGORY_MASK        0x00001F00U
#define LOAD_OPTION_CATEGORY_BOOT        0x00000000U

typedef struct {
    UINT32 Data1;
    UINT16 Data2;
    UINT16 Data3;
    UINT8  Data4[8];
} EFI_GUID;

static const EFI_GUID EFI_GLOBAL_VARIABLE = {
    0x8be4df61, 0x93ca, 0x11d2,
    {0xaa, 0x0d, 0x00, 0xe0, 0x98, 0x03, 0x2b, 0x8c}
};

static const EFI_GUID EFI_LOADED_IMAGE_PROTOCOL_GUID = {
    0x5b1b31a1, 0x9562, 0x11d2,
    {0x8e, 0x3f, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b}
};

typedef struct {
    UINT64 Signature;
    UINT32 Revision;
    UINT32 HeaderSize;
    UINT32 CRC32;
    UINT32 Reserved;
} EFI_TABLE_HEADER;

typedef struct _EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL;
struct _EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL {
    EFI_STATUS (EFIAPI *Reset)(EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *This, BOOLEAN ExtendedVerification);
    EFI_STATUS (EFIAPI *OutputString)(EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *This, const CHAR16 *String);
};

typedef enum {
    EfiResetCold,
    EfiResetWarm,
    EfiResetShutdown,
    EfiResetPlatformSpecific
} EFI_RESET_TYPE;

typedef struct {
    EFI_TABLE_HEADER Hdr;
    VOID *GetTime;
    VOID *SetTime;
    VOID *GetWakeupTime;
    VOID *SetWakeupTime;
    VOID *SetVirtualAddressMap;
    VOID *ConvertPointer;
    EFI_STATUS (EFIAPI *GetVariable)(
        const CHAR16 *VariableName,
        const EFI_GUID *VendorGuid,
        UINT32 *Attributes,
        UINTN *DataSize,
        VOID *Data);
    EFI_STATUS (EFIAPI *GetNextVariableName)(
        UINTN *VariableNameSize,
        CHAR16 *VariableName,
        EFI_GUID *VendorGuid);
    EFI_STATUS (EFIAPI *SetVariable)(
        const CHAR16 *VariableName,
        const EFI_GUID *VendorGuid,
        UINT32 Attributes,
        UINTN DataSize,
        const VOID *Data);
    VOID *GetNextHighMonotonicCount;
    VOID (EFIAPI *ResetSystem)(
        EFI_RESET_TYPE ResetType,
        EFI_STATUS ResetStatus,
        UINTN DataSize,
        VOID *ResetData);
} EFI_RUNTIME_SERVICES;

typedef enum {
    EfiLoaderData = 2
} EFI_MEMORY_TYPE;

typedef struct {
    EFI_TABLE_HEADER Hdr;
    /* Task Priority (2) */
    VOID *RaiseTPL;
    VOID *RestoreTPL;
    /* Memory (5) */
    VOID *AllocatePages;
    VOID *FreePages;
    VOID *GetMemoryMap;
    EFI_STATUS (EFIAPI *AllocatePool)(EFI_MEMORY_TYPE PoolType, UINTN Size, VOID **Buffer);
    EFI_STATUS (EFIAPI *FreePool)(VOID *Buffer);
    /* Event & Timer (6) */
    VOID *CreateEvent;
    VOID *SetTimer;
    VOID *WaitForEvent;
    VOID *SignalEvent;
    VOID *CloseEvent;
    VOID *CheckEvent;
    /* Protocol Handler (9) */
    VOID *InstallProtocolInterface;
    VOID *ReinstallProtocolInterface;
    VOID *UninstallProtocolInterface;
    EFI_STATUS (EFIAPI *HandleProtocol)(EFI_HANDLE Handle, const EFI_GUID *Protocol, VOID **Interface);
    VOID *Reserved;
    VOID *RegisterProtocolNotify;
    VOID *LocateHandle;
    VOID *LocateDevicePath;
    VOID *InstallConfigurationTable;
} EFI_BOOT_SERVICES;

typedef struct {
    EFI_TABLE_HEADER Hdr;
    CHAR16 *FirmwareVendor;
    UINT32 FirmwareRevision;
    EFI_HANDLE ConsoleInHandle;
    VOID *ConIn;
    EFI_HANDLE ConsoleOutHandle;
    EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *ConOut;
    EFI_HANDLE StandardErrorHandle;
    EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *StdErr;
    EFI_RUNTIME_SERVICES *RuntimeServices;
    EFI_BOOT_SERVICES *BootServices;
} EFI_SYSTEM_TABLE;

typedef struct __attribute__((packed)) {
    UINT8  Type;
    UINT8  SubType;
    UINT16 Length;
} EFI_DEVICE_PATH_PROTOCOL;

typedef struct __attribute__((packed)) {
    EFI_DEVICE_PATH_PROTOCOL Header;
    UINT32 PartitionNumber;
    UINT64 PartitionStart;
    UINT64 PartitionSize;
    UINT8  Signature[16];
    UINT8  MBRType;
    UINT8  SignatureType;
} HARDDRIVE_DEVICE_PATH;

typedef struct {
    UINT32 Revision;
    EFI_HANDLE ParentHandle;
    EFI_SYSTEM_TABLE *SystemTable;
    EFI_HANDLE DeviceHandle;
    EFI_DEVICE_PATH_PROTOCOL *FilePath;
    VOID *Reserved;
    UINT32 LoadOptionsSize;
    VOID *LoadOptions;
} EFI_LOADED_IMAGE_PROTOCOL;

#endif
