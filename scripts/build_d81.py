"""D77: Standalone UFS 4.1 + Android DSU iOS 27 boot image for realme GT8 Pro (RMX5200).

Zero PC USB file streaming required!
- Runs verified D76j UFS 4.1 cold bring-up (patched UFSDxe.efi -> SMMU CB2 1:1 bypass -> fDeviceInit -> SSU Active).
- Scans LUN 0 + LUN 4 GPTs and Android DSU lp_metadata in metadata -> verifies system_gsi APFS magic ("NXSB").
- Populates XNU struct loader_block (ufs_shared_pa=...) for ufs_own=1 ufs_hci4=1 ufs_nwr=1 var_flash=ufs.
- Launches 7-core SMP XNU immediately (standalone unplugged OR optional USB live log via lafa-d68-send -log-only).
- Strict D52/D68P FV invariant (ZERO UFSDxe in FV; UFSDxe.efi loaded dynamically from payload.fat).
"""
from pathlib import Path
import gzip
import hashlib
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess as sp
import sys
import tomllib
import uuid
import zlib

REPO = Path(__file__).resolve().parents[1]
here = REPO / "scripts"
d68 = REPO / "uefi"
root = Path(os.environ.get("XUN_ROOT", str(REPO)))
B = root / "build"
mu = B / "Mu-d76b"
edk = B / "edk-d76b"
out = B / "host/lafa-d81"
out.mkdir(parents=True, exist_ok=True)

for req in (
    out / "xnu.macho",
    out / "xnu.macho.adt",
    out / "adt-meta.json",
    out / "root.img",
    B / "host/lafa-d76g/UFSDxe.efi",
    out / "d77_syms.h",
    d68 / "d71b_hashes.h",
    d68 / "D68Psci.S",
    d68 / "d68_usb.inc",
):
    assert req.exists(), f"missing {req}"

shutil.copyfile(B / "host/lafa-d76g/UFSDxe.efi", out / "UFSDxe.efi")

meta = json.loads((out / "adt-meta.json").read_text())
adt_bytes = (out / "xnu.macho.adt").read_bytes()
assert len(adt_bytes) == meta["adt_size"]
assert len(meta["off_cpu_regs"]) == 7

for rel in (
    "UxApp/UniXNUPkg/Library/UniXNULib/Main.c",
    "UxApp/UniXNUPkg/Library/UniXNULib/Config.c",
    "UxApp/UniXNUPkg/Library/UniXNULib/Menu.c",
    "UxApp/UniXNUPkg/Driver/UniXNURamDiskDxe/UniXNURamDiskDxe.c",
    "Silicon/Silicium/SiliciumPkg/Library/BootManagerLib/BootManager.c",
    "Silicon/Silicium/SiliciumPkg/Sec/Sec.c",
    "Silicon/Silicium/SiliciumPkg/Drivers/SimpleFbDxe/SimpleFb.c",
    "Platforms/Realme/lafaPkg/Library/SilentFrameBufferSerialPortLib/LafaCard.h",
):
    src_p = B / "Mu-d52" / rel
    dst_p = mu / rel
    dst_p.write_text(src_p.read_text().replace("D52", "D77").replace("52 INT - Exit", "77 INT - Exit"))

drv_dir = mu / "DarwinBootPkg/Driver"
base_drv = B / "Mu-d27/DarwinBootPkg/Driver"
for fn in base_drv.iterdir():
    if fn.is_file():
        shutil.copyfile(fn, drv_dir / fn.name)
shutil.copyfile(d68 / "D68Psci.S", drv_dir / "D68Psci.S")

inf_p = drv_dir / "DarwinBoot.inf"
inf_s = inf_p.read_text()
inf_s = inf_s.replace("  Entry.S", "  Entry.S\n  D68Psci.S")
inf_s = inf_s.replace(
    "[Protocols]",
    "[Protocols]\n  gEfiRngProtocolGuid ## CONSUMES\n  gEfiLoadedImageProtocolGuid ## CONSUMES",
)
inf_p.write_text(inf_s)

efi = (B / "ios-hyper/arch/arm64/boot/efi.h").read_text()
qcom_init, = re.findall(r"^#define QCOM_USB_INIT_EVENT_GUID .*", efi, re.M)
qcom_dev, = re.findall(r"^#define QCOM_USB_DEVICE_GUID .*", efi, re.M)

ref = (B / "ios-hyper/arch/arm64/boot/src/usb.c").read_text()
desc = ref[ref.index("static const uint8_t usb_dev_desc") : ref.index("static void EFIAPI")].replace("static const uint8_t", "STATIC UINT8")
for var in ("prod", "serial"):
    d_utf16 = "lafa-d68".encode("utf-16le")
    arr = bytes([len(d_utf16) + 2, 3]) + d_utf16
    desc, n = re.subn(
        r"STATIC UINT8 usb_str_" + var + r"\[.*?;",
        f"STATIC UINT8 usb_str_{var}[] = {{" + ",".join(map(str, arr)) + "};",
        desc,
    )
    assert n == 1
ep_defs = "\n".join(re.findall(r"^#define USB_EP_.*", ref, re.M))

sha_src = (B / "ux-tools/d58/sha256.h").read_text() + "\n" + (B / "ux-tools/d58/sha256.c").read_text()
sha_src = (
    re.sub(r"^#include .*", "", sha_src, flags=re.M)
    .replace("size_t", "UINTN")
    .replace("memset(ctx->data, 0, 56)", "ZeroMem(ctx->data, 56)")
    .replace("(data[j] << 24)", "((WORD)data[j] << 24)")
)
hashes_src = (d68 / "d71b_hashes.h").read_text()
syms_src = (out / "d77_syms.h").read_text().replace("D77_", "D68_")
usb_inc = (d68 / "d68_usb.inc").read_text()

d77_helpers = f"""
#define D68_USE_ARMV8_SHA2 1
{qcom_init}
{qcom_dev}
{ep_defs}
{desc}
{sha_src}
{hashes_src}
{syms_src}

extern UINT64 D68ReadMpidr (VOID);
extern UINT64 D68ReadCntFrq (VOID);
extern UINT64 D68ReadCntVct (VOID);
extern INT64  D68PsciCall (UINT64 Fn, UINT64 A1, UINT64 A2, UINT64 A3, UINT64 UseHvc);
extern VOID   D68MaskCore0Irqs (VOID);
extern VOID   D68LaunchXnuEntry (VOID);
extern VOID   D68LaunchXnuEntryEnd (VOID);

#define PSCI_CPU_ON 0xC4000003ULL

STATIC VOID EFIAPI
D68UsbNotify (EFI_EVENT Event, VOID *Context)
{{
  (VOID)Event; (VOID)Context;
}}

STATIC VOID
D68DrawLine (CONST CHAR16 *Text, UINTN Row)
{{
  CHAR16 Pad[46];
  UINTN  I;
  for (I = 0; I < 44 && Text[I] != 0; ++I) {{ Pad[I] = Text[I]; }}
  while (I < 44) {{ Pad[I++] = L' '; }}
  Pad[44] = 0;
  DiagDraw (Pad, Row);
}}

{usb_inc}

/* ---- D77 UFS 4.1 bring-up + DSU lp_metadata scanner + XNU struct loader_block builder ---- */
#define D77_UFSHC_BASE       0x01d84000ULL
#define D77_UCD_RESP         512U
#define D77_UCD_PRDT         1024U
#define D77_UTRD_CT_UFS      (1U << 28)
#define D77_UTRD_DD_NONE     (0U << 25)
#define D77_UTRD_DD_IN       (2U << 25)
#define D77_UPIU_CMD         0x01U
#define D77_UPIU_QUERY       0x16U
#define D77_UPIU_FLAG_RD     0x40U
#define D77_WLUN_DEVICE      0xD0U
#define D77_LP_GEOMETRY      0x616c4467U
#define D77_LP_HEADER        0x414c5030U
#define D77_BLOCK_MAGIC      0x4b434f4c42574452ULL
#define D77_BLOCK_VERSION    3U
#define D77_BLOCK_MAX_PARTS  192U
#define D77_BLOCK_PART_UNIT  1U
#define D77_BLOCK_PART_DSU   2U
#define D77_WRITE_FIRST      2042368ULL /* 8,365,539,328 bytes, past 4.83 GiB system.apfs */

typedef struct {{
  CHAR8   Name[36];
  UINT32  BlockSize;
  UINT64  Blocks;
  UINT64  StartLba;
  UINT16  Unit;
  UINT8   Lun;
  UINT8   Flags;
  UINT32  Reserved;
}} D77_LOADER_BLOCK_PART;

typedef struct {{
  UINT64  Magic;
  UINT32  Version;
  UINT32  Size;
  UINT32  Parts;
  UINT32  BufferSize;
  UINT64  BufferPa;
  UINT32  WritePartPlusOne;
  UINT32  WriteReserved;
  UINT64  WriteFirst;
  struct {{
    volatile UINT32 Request;
    UINT32          Part;
    UINT64          Lba;
    UINT64          Count;
    UINT32          Op;
    UINT32          Reserved;
  }} Ask __attribute__((aligned(128)));
  struct {{
    volatile UINT32 Answered;
    UINT32          Reserved;
    INT64           Status;
    UINT64          Served;
    UINT64          Failed;
    UINT64          Bytes;
    UINT64          Ticks;
  }} Answer __attribute__((aligned(128)));
  D77_LOADER_BLOCK_PART Part[D77_BLOCK_MAX_PARTS] __attribute__((aligned(128)));
  struct {{
    UINT64  HcPa;
    UINT64  AreaPa;
    UINT32  AreaSize;
    UINT32  UcdOffset;
    UINT32  UcdSize;
    UINT32  Slots;
    UINT32  UefiUtrlba;
    UINT32  UefiUtrlbau;
  }} Native __attribute__((aligned(128)));
  struct {{
    volatile UINT32 TakeBack;
  }} LoaderNative __attribute__((aligned(128)));
  struct {{
    volatile UINT32 ListIn;
    UINT32          SwitchedIn;
    UINT32          SwitchedOut;
    volatile UINT32 CnrAtSwitch;
  }} KernelNative __attribute__((aligned(128)));
}} D77_LOADER_BLOCK;

STATIC_ASSERT (sizeof (D77_LOADER_BLOCK_PART) == 64, "loader_block_part ABI");
STATIC_ASSERT (OFFSET_OF (D77_LOADER_BLOCK, Ask) == 128, "loader_block Ask ABI");
STATIC_ASSERT (OFFSET_OF (D77_LOADER_BLOCK, Answer) == 256, "loader_block Answer ABI");
STATIC_ASSERT (OFFSET_OF (D77_LOADER_BLOCK, Part) == 384, "loader_block Part ABI");
STATIC_ASSERT (OFFSET_OF (D77_LOADER_BLOCK, Native) == 12672, "loader_block Native ABI");
STATIC_ASSERT (OFFSET_OF (D77_LOADER_BLOCK, LoaderNative) == 12800, "loader_block LoaderNative ABI");
STATIC_ASSERT (OFFSET_OF (D77_LOADER_BLOCK, KernelNative) == 12928, "loader_block KernelNative ABI");
STATIC_ASSERT (sizeof (D77_LOADER_BLOCK) == 13056, "loader_block size ABI");

STATIC UINT32
D77Rd32 (UINTN Addr)
{{
  UINT32 V = *(CONST volatile UINT32 *)Addr;
  __asm__ __volatile__ ("dsb sy" ::: "memory");
  return V;
}}

STATIC VOID
D77Wr32 (UINTN Addr, UINT32 Val)
{{
  __asm__ __volatile__ ("dsb sy" ::: "memory");
  *(volatile UINT32 *)Addr = Val;
  __asm__ __volatile__ ("dsb sy" ::: "memory");
}}

STATIC UINT64
D77Le64 (CONST UINT8 *P)
{{
  UINT64 V = 0;
  INTN   I;
  for (I = 7; I >= 0; --I) {{ V = (V << 8) | P[I]; }}
  return V;
}}

STATIC UINT32
D77Le32 (CONST UINT8 *P)
{{
  return (UINT32)P[0] | ((UINT32)P[1] << 8) | ((UINT32)P[2] << 16) | ((UINT32)P[3] << 24);
}}

STATIC CHAR8 *gD77UfsLogBuf = NULL;
STATIC UINTN *gD77UfsLogLen = NULL;
STATIC UINTN  gD77UfsLogCap = 0;
STATIC UINT64 gD77SerialStub[12];
STATIC UINT8  gD77Tag = 1;

STATIC UINTN EFIAPI
D77UfsLogHook (UINT8 *Buffer, UINTN NumberOfBytes)
{{
  UINTN I;
  if (gD77UfsLogBuf != NULL && gD77UfsLogLen != NULL && Buffer != NULL) {{
    for (I = 0; I < NumberOfBytes && *gD77UfsLogLen + 1 < gD77UfsLogCap; ++I) {{
      CHAR8 C = (CHAR8)Buffer[I];
      if (C == '\\r') {{ continue; }}
      gD77UfsLogBuf[(*gD77UfsLogLen)++] = C;
    }}
    if (*gD77UfsLogLen < gD77UfsLogCap) {{ gD77UfsLogBuf[*gD77UfsLogLen] = '\\0'; }}
  }}
  return NumberOfBytes;
}}

STATIC UINTN EFIAPI
D77SerialNoop (UINTN A, UINTN B, UINTN C, UINTN D)
{{
  (VOID)A; (VOID)B; (VOID)C; (VOID)D;
  return 0;
}}

STATIC INTN
D77UfsQuery (
  UINT8  *Base,
  UINT64  BasePa,
  UINT8   Opcode,
  UINT8   Idn,
  UINT32 *OutVal
  )
{{
  volatile UINT32 *Utrd = (volatile UINT32 *)(Base + 0x0000);
  UINT8           *UcdB = (UINT8 *)(Base + 0x1000);
  UINT64           UcdPa = BasePa + 0x1000ULL;
  UINTN            T;

  if (Opcode == 0x06 && Idn != 0x01) {{ return -1; }}
  if (Opcode != 0x05 && Opcode != 0x06) {{ return -2; }}

  ZeroMem (UcdB, 2048);
  UcdB[0] = D77_UPIU_QUERY;
  UcdB[3] = gD77Tag++;
  UcdB[5] = (Opcode == 0x06) ? 0x81 : 0x01;
  UcdB[12] = Opcode;
  UcdB[13] = Idn;

  Utrd[0] = D77_UTRD_CT_UFS | D77_UTRD_DD_NONE;
  Utrd[1] = 0;
  Utrd[2] = 0xFU;
  Utrd[3] = 0;
  Utrd[4] = (UINT32)UcdPa;
  Utrd[5] = (UINT32)(UcdPa >> 32);
  Utrd[6] = ((D77_UCD_RESP / 4U) << 16) | (D77_UCD_RESP / 4U);
  Utrd[7] = ((D77_UCD_PRDT / 4U) << 16) | 0U;

  DarwinFlush (BasePa + 0x1000ULL, 2048);
  DarwinFlush (BasePa + 0x0000ULL, 64);
  D77Wr32 (D77_UFSHC_BASE + 0x58, 1U);
  for (T = 0; T < 2000; ++T) {{
    if ((D77Rd32 (D77_UFSHC_BASE + 0x58) & 1U) == 0) {{ break; }}
    gBS->Stall (500);
  }}
  if ((D77Rd32 (D77_UFSHC_BASE + 0x58) & 1U) != 0) {{
    D77Wr32 (D77_UFSHC_BASE + 0x5C, ~1U);
    return -10;
  }}
  DarwinFlush (BasePa + 0x0000ULL, 64);
  DarwinFlush (BasePa + 0x1000ULL, 1024);
  if (OutVal != NULL) {{
    CONST UINT8 *R = UcdB + D77_UCD_RESP;
    *OutVal = ((UINT32)R[20] << 24) | ((UINT32)R[21] << 16) | ((UINT32)R[22] << 8) | R[23];
  }}
  return ((Utrd[2] & 0xFFU) == 0 && UcdB[D77_UCD_RESP] == 0x36 && UcdB[D77_UCD_RESP + 6] == 0) ? 0 : -20;
}}

/* Strictly READ-ONLY SCSI engine in UEFI (TUR 0x00, SSU Active 0x1B on 0xD0, READ CAPACITY 0x25, READ(10) 0x28). */
STATIC INTN
D77UfsExecRo (
  UINT8  *Base,
  UINT64  BasePa,
  UINT8   Lun,
  UINT8   Opcode,
  UINT32  Lba,
  UINT32  Blocks
  )
{{
  volatile UINT32 *Utrd = (volatile UINT32 *)(Base + 0x0000);
  UINT8           *UcdB = (UINT8 *)(Base + 0x1000);
  UINT64           UcdPa  = BasePa + 0x1000ULL;
  UINT64           DataPa = BasePa + 0x2000ULL;
  UINT32           Bytes  = 0;
  UINT32           Dw0, PrdtN = 0;
  UINTN            T;

  if (Opcode == 0x1B) {{
    if (Lun != D77_WLUN_DEVICE || Blocks != 0) {{ return -1; }}
  }} else if (Opcode == 0x00) {{
    if ((Lun > 5 && Lun != D77_WLUN_DEVICE) || Blocks != 0) {{ return -2; }}
  }} else if (Opcode == 0x25) {{
    if (Lun > 5) {{ return -3; }}
    Bytes = 8;
  }} else if (Opcode == 0x28) {{
    if (Lun > 5 || Blocks == 0 || Blocks > 16) {{ return -4; }}
    Bytes = Blocks * 4096U;
  }} else {{
    return -5;
  }}

  ZeroMem (UcdB, 2048);
  UcdB[0] = D77_UPIU_CMD;
  UcdB[1] = (Bytes > 0) ? D77_UPIU_FLAG_RD : 0;
  UcdB[2] = Lun;
  UcdB[3] = gD77Tag++;
  UcdB[12] = (UINT8)(Bytes >> 24);
  UcdB[13] = (UINT8)(Bytes >> 16);
  UcdB[14] = (UINT8)(Bytes >> 8);
  UcdB[15] = (UINT8)Bytes;
  UcdB[16] = Opcode;

  if (Opcode == 0x1B) {{
    UcdB[20] = 0x10;
  }} else if (Opcode == 0x28) {{
    UcdB[18] = (UINT8)(Lba >> 24);
    UcdB[19] = (UINT8)(Lba >> 16);
    UcdB[20] = (UINT8)(Lba >> 8);
    UcdB[21] = (UINT8)Lba;
    UcdB[23] = (UINT8)(Blocks >> 8);
    UcdB[24] = (UINT8)Blocks;
  }}

  if (Bytes > 0) {{
    Dw0 = D77_UTRD_CT_UFS | D77_UTRD_DD_IN;
    PrdtN = 1;
    volatile UINT32 *Prd = (volatile UINT32 *)(UcdB + D77_UCD_PRDT);
    Prd[0] = (UINT32)DataPa;
    Prd[1] = (UINT32)(DataPa >> 32);
    Prd[2] = 0;
    Prd[3] = Bytes - 1U;
    DarwinFlush (DataPa, Bytes);
  }} else {{
    Dw0 = D77_UTRD_CT_UFS | D77_UTRD_DD_NONE;
  }}

  Utrd[0] = Dw0;
  Utrd[1] = 0;
  Utrd[2] = 0xFU;
  Utrd[3] = 0;
  Utrd[4] = (UINT32)UcdPa;
  Utrd[5] = (UINT32)(UcdPa >> 32);
  Utrd[6] = ((D77_UCD_RESP / 4U) << 16) | (D77_UCD_RESP / 4U);
  Utrd[7] = ((D77_UCD_PRDT / 4U) << 16) | PrdtN;

  DarwinFlush (BasePa + 0x1000ULL, 2048);
  DarwinFlush (BasePa + 0x0000ULL, 64);
  D77Wr32 (D77_UFSHC_BASE + 0x58, 1U);
  for (T = 0; T < 2000; ++T) {{
    if ((D77Rd32 (D77_UFSHC_BASE + 0x58) & 1U) == 0) {{ break; }}
    gBS->Stall (500);
  }}
  if ((D77Rd32 (D77_UFSHC_BASE + 0x58) & 1U) != 0) {{
    D77Wr32 (D77_UFSHC_BASE + 0x5C, ~1U);
    return -10;
  }}
  DarwinFlush (BasePa + 0x0000ULL, 64);
  DarwinFlush (BasePa + 0x1000ULL, 1024);
  if (Bytes > 0) {{ DarwinFlush (DataPa, Bytes); }}
  return ((Utrd[2] & 0xFFU) == 0 && UcdB[D77_UCD_RESP + 7] == 0) ? 0 : -20;
}}

STATIC INTN
D77UfsReadBlocks (UINT8 *DmaBase, UINT64 DmaPa, UINT8 Lun, UINT32 Lba, UINT32 Count, UINT8 *Dst)
{{
  UINT8 *Data = DmaBase + 0x2000;
  while (Count > 0) {{
    UINT32 Step = (Count > 16U) ? 16U : Count;
    INTN   Rc = D77UfsExecRo (DmaBase, DmaPa, Lun, 0x28, Lba, Step);
    if (Rc != 0) {{ return Rc; }}
    CopyMem (Dst, Data, Step * 4096U);
    Dst   += Step * 4096U;
    Lba   += Step;
    Count -= Step;
  }}
  return 0;
}}

STATIC BOOLEAN
D77ParseLpMetadata (
  CONST UINT8 *P,
  UINT64       Room,
  UINT64       UserdataSectors,
  UINT64      *OutBytes,
  UINT64      *OutFirstSector,
  UINT32      *OutExtents
  )
{{
  CONST UINT8 *H = P + 4096;
  UINT32       HdrSz, TblSz, Po, Pn, Ps, Eo, En, Es, I;
  CONST UINT8 *T;

  if (Room < 4096 + 256 || D77Le32 (H) != D77_LP_HEADER) {{ return FALSE; }}
  HdrSz = D77Le32 (H + 8);
  TblSz = D77Le32 (H + 44);
  if (HdrSz < 128 || HdrSz > 256 || TblSz > Room - 4096 - HdrSz) {{ return FALSE; }}
  T = H + HdrSz;
  Po = D77Le32 (H + 80); Pn = D77Le32 (H + 84); Ps = D77Le32 (H + 88);
  Eo = D77Le32 (H + 92); En = D77Le32 (H + 96); Es = D77Le32 (H + 100);
  if (Ps < 52 || Es < 24 || (UINT64)Po + (UINT64)Pn * Ps > TblSz || (UINT64)Eo + (UINT64)En * Es > TblSz) {{
    return FALSE;
  }}
  for (I = 0; I < Pn; ++I) {{
    CONST UINT8 *E = T + Po + (UINT64)I * Ps;
    UINT32 First, N, X;
    UINT64 Bytes = 0, FirstSec = 0;
    if (CompareMem (E, "system_gsi", 11) != 0) {{ continue; }}
    First = D77Le32 (E + 40);
    N     = D77Le32 (E + 44);
    if (N == 0 || N > 65536 || (UINT64)First + N > En) {{ return FALSE; }}
    for (X = 0; X < N; ++X) {{
      CONST UINT8 *Ex = T + Eo + (UINT64)(First + X) * Es;
      UINT64 Cnt = D77Le64 (Ex);
      UINT32 Typ = D77Le32 (Ex + 8);
      UINT64 Sec = D77Le64 (Ex + 12);
      if (Typ != 0 || Cnt > UserdataSectors || Sec > UserdataSectors - Cnt) {{ return FALSE; }}
      if (X == 0) {{ FirstSec = Sec; }}
      Bytes += Cnt * 512ULL;
    }}
    *OutBytes = Bytes;
    *OutFirstSector = FirstSec;
    *OutExtents = N;
    return TRUE;
  }}
  return FALSE;
}}

STATIC EFI_STATUS
D77InitUfsAndDsu (
  IN CONST UNIXNU_LOADER_BOOT_REQUEST *Request,
  OUT UINT64                          *OutSharedPa,
  OUT CHAR8                           *OutActiveSlot,
  IN OUT CHAR8                        *Log,
  IN OUT UINTN                        *LogLen,
  IN UINTN                             LogCap
  )
{{
  EFI_PHYSICAL_ADDRESS DmaPa = 0xE0000000ULL;
  EFI_PHYSICAL_ADDRESS AreaPa = 0xE0000000ULL;
  EFI_PHYSICAL_ADDRESS BufPa = 0xE0000000ULL;
  EFI_PHYSICAL_ADDRESS PagePa = 0xE0000000ULL;
  D77_LOADER_BLOCK    *Lb = NULL;
  UINT8               *DmaBase = NULL;
  UINT8               *WinBuf = NULL;
  EFI_STATUS           S;
  UINTN                I;
  UINT32               Val = 0, DsuExtents = 0;
  UINT64               MetaLba = 0, MetaBlocks = 0, DataLba = 0, DataBlocks = 0;
  UINT64               DsuBytes = 0, DsuFirstSec = 0;
  BOOLEAN              DsuFound = FALSE;
  CHAR8                ActiveSlot = 0;
  CHAR8                ModemSlot = 0;

  *OutSharedPa = 0;
  if (OutActiveSlot != NULL) {{ *OutActiveSlot = 'b'; }}
  D68DrawLine (L"D77 STEP 1: UFS 4.1 BRING-UP...", 0);

  /* Allocate persistent low-DRAM DMA/shared areas (strictly outside XNU high-RAM window, 16 KiB aligned!). */
  S = gBS->AllocatePages (AllocateMaxAddress, EfiRuntimeServicesData, 36, &DmaPa);
  if (EFI_ERROR (S)) {{ return S; }}
  S = gBS->AllocatePages (AllocateMaxAddress, EfiRuntimeServicesData, 68, &AreaPa);
  if (EFI_ERROR (S)) {{ return S; }}
  S = gBS->AllocatePages (AllocateMaxAddress, EfiRuntimeServicesData, 516, &BufPa);
  if (EFI_ERROR (S)) {{ return S; }}
  S = gBS->AllocatePages (AllocateMaxAddress, EfiRuntimeServicesData, 8, &PagePa);
  if (EFI_ERROR (S)) {{ return S; }}

  /* Align all 4 physical buffers to 16 KiB (XNU PAGE_SIZE = 0x4000) so UTRL+UCD share one 16 KiB page! */
  DmaPa  = (DmaPa  + 0x3FFFULL) & ~0x3FFFULL;
  AreaPa = (AreaPa + 0x3FFFULL) & ~0x3FFFULL;
  BufPa  = (BufPa  + 0x3FFFULL) & ~0x3FFFULL;
  UINT64 SharedAlignedPa = (PagePa + 0x3FFFULL) & ~0x3FFFULL;
  DmaBase = (UINT8 *)(UINTN)DmaPa;
  WinBuf  = (UINT8 *)(UINTN)BufPa;
  Lb      = (D77_LOADER_BLOCK *)(UINTN)SharedAlignedPa;
  ZeroMem (DmaBase, 32 * EFI_PAGE_SIZE);
  ZeroMem ((VOID *)(UINTN)AreaPa, 64 * EFI_PAGE_SIZE);
  ZeroMem (Lb, sizeof (*Lb));

  for (I = 0; I < 12; ++I) {{ gD77SerialStub[I] = (UINT64)(UINTN)&D77SerialNoop; }}
  gD77SerialStub[2] = (UINT64)(UINTN)&D77UfsLogHook;

  /* 1. Load & run patched UFSDxe.efi from payload.fat to bring up clocks, M-PHY, link, SMMU CB2. */
  if (Request == NULL || Request->Volume == NULL) {{ return EFI_NO_MEDIA; }}
  {{
    EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *Fs = NULL;
    EFI_FILE_PROTOCOL               *Root = NULL;
    VOID                            *UfsBuf = NULL;
    UINTN                            UfsSize = 0;
    EFI_HANDLE                       UfsHandle = NULL;
    EFI_LOADED_IMAGE_PROTOCOL       *Li = NULL;

    S = gBS->HandleProtocol (Request->Volume, &gEfiSimpleFileSystemProtocolGuid, (VOID **)&Fs);
    if (EFI_ERROR (S) || Fs == NULL) {{ return EFI_NO_MEDIA; }}
    S = Fs->OpenVolume (Fs, &Root);
    if (EFI_ERROR (S) || Root == NULL) {{ return S; }}
    S = ReadFile (Root, L"\\\\EFI\\\\UniXNU\\\\UFSDxe.efi", SIZE_16MB, &UfsBuf, &UfsSize);
    Root->Close (Root);
    if (EFI_ERROR (S) || UfsBuf == NULL || UfsSize <= 0x26000) {{ return EFI_NOT_FOUND; }}
    S = gBS->LoadImage (FALSE, gImageHandle, NULL, UfsBuf, UfsSize, &UfsHandle);
    if (!EFI_ERROR (S) && UfsHandle != NULL) {{
      S = gBS->HandleProtocol (UfsHandle, &gEfiLoadedImageProtocolGuid, (VOID **)&Li);
      if (!EFI_ERROR (S) && Li != NULL && Li->ImageBase != NULL) {{
        gD77UfsLogBuf = Log;
        gD77UfsLogLen = LogLen;
        gD77UfsLogCap = LogCap;
        *(UINT64 *)((UINT8 *)Li->ImageBase + 0x256d0) = (UINT64)(UINTN)&gD77SerialStub[0];
        (VOID)gBS->StartImage (UfsHandle, NULL, NULL);
        gD77UfsLogBuf = NULL;
        gD77UfsLogLen = NULL;
      }}
    }}
    FreePool (UfsBuf);
  }}

  /* 2. Switch UTRLBA to DmaPa (stays as UEFI's list for XNU ufshc_probe). */
  D77Wr32 (D77_UFSHC_BASE + 0x60, 0U);
  for (I = 0; I < 100 && (D77Rd32 (D77_UFSHC_BASE + 0x60) & 1U) != 0; ++I) {{ gBS->Stall (500); }}
  D77Wr32 (D77_UFSHC_BASE + 0x50, (UINT32)DmaPa);
  D77Wr32 (D77_UFSHC_BASE + 0x54, (UINT32)(DmaPa >> 32));
  D77Wr32 (D77_UFSHC_BASE + 0x60, 1U);
  for (I = 0; I < 100 && (D77Rd32 (D77_UFSHC_BASE + 0x60) & 1U) == 0; ++I) {{ gBS->Stall (500); }}
  if ((D77Rd32 (D77_UFSHC_BASE + 0x60) & 1U) == 0) {{
    D68AppendStr (Log, LogLen, LogCap, "D77_ERR: UTRLRSR=0\\n");
    return EFI_DEVICE_ERROR;
  }}

  /* 3. JEDEC fDeviceInit handshake + SSU Active. */
  if (D77UfsQuery (DmaBase, DmaPa, 0x06, 0x01, &Val) != 0) {{
    D68AppendStr (Log, LogLen, LogCap, "D77_ERR: SetFlag fDeviceInit failed\\n");
    return EFI_DEVICE_ERROR;
  }}
  for (I = 0; I < 2000; ++I) {{
    Val = 1;
    if (D77UfsQuery (DmaBase, DmaPa, 0x05, 0x01, &Val) == 0 && (Val & 0xFFU) == 0) {{ break; }}
    gBS->Stall (1000);
  }}
  if ((Val & 0xFFU) != 0) {{
    D68AppendStr (Log, LogLen, LogCap, "D77_ERR: fDeviceInit poll timeout\\n");
    return EFI_TIMEOUT;
  }}
  (VOID)D77UfsExecRo (DmaBase, DmaPa, D77_WLUN_DEVICE, 0x1B, 0, 0);

  /* 4. Enumerate LUN 0, LUN 4 & LUN 5 (EFS read-only) capacity + GPT entries into Lb->Part[]. */
  D68DrawLine (L"D77 STEP 2: SCAN LUN0/4/5 GPT...", 1);
  {{
    STATIC CONST UINT8 Luns[3] = {{ 0, 4, 5 }};
    UINTN Li;
    for (Li = 0; Li < 3; ++Li) {{
      UINT8  Lun = Luns[Li];
      UINT8 *Data = DmaBase + 0x2000;
      UINT64 LunBlocks = 0;

      if (D77UfsExecRo (DmaBase, DmaPa, Lun, 0x00, 0, 0) != 0) {{
        (VOID)D77UfsExecRo (DmaBase, DmaPa, Lun, 0x00, 0, 0);
      }}
      if (D77UfsExecRo (DmaBase, DmaPa, Lun, 0x25, 0, 0) != 0) {{
        if (Lun == 5) {{
          D68AppendStr (Log, LogLen, LogCap, "D85_WARN: LUN5 RCAP10 failed (skipping)\\n");
          continue;
        }}
        D68AppendStr (Log, LogLen, LogCap, "D77_ERR: RCAP10 failed\\n");
        return EFI_DEVICE_ERROR;
      }}
      LunBlocks = ((UINT64)(((UINT32)Data[0] << 24) | ((UINT32)Data[1] << 16) | ((UINT32)Data[2] << 8) | Data[3])) + 1ULL;

      if (D77UfsExecRo (DmaBase, DmaPa, Lun, 0x28, 1, 1) != 0 || CompareMem (Data, "EFI PART", 8) != 0) {{
        if (Lun == 5) {{
          D68AppendStr (Log, LogLen, LogCap, "D85_WARN: LUN5 GPT header read failed (skipping)\\n");
          continue;
        }}
        D68AppendStr (Log, LogLen, LogCap, "D77_ERR: GPT header read failed\\n");
        return EFI_DEVICE_ERROR;
      }}

      if (Lb->Parts < D77_BLOCK_MAX_PARTS) {{
        D77_LOADER_BLOCK_PART *Up = &Lb->Part[Lb->Parts++];
        Up->Name[0] = 'l'; Up->Name[1] = 'u'; Up->Name[2] = 'n'; Up->Name[3] = (CHAR8)('0' + Lun); Up->Name[4] = 0;
        Up->BlockSize = 4096;
        Up->Blocks    = LunBlocks;
        Up->StartLba  = 0;
        Up->Unit      = Lun;
        Up->Lun       = Lun;
        Up->Flags     = D77_BLOCK_PART_UNIT;
      }}
      {{
        UINT64 EntLba = D77Le64 (Data + 72);
        UINT32 NumEnt = D77Le32 (Data + 80);
        UINT32 EntSz  = D77Le32 (Data + 84);
        UINT32 Blks   = (NumEnt * EntSz + 4095U) / 4096U;
        if (EntSz != 128 || NumEnt == 0 || NumEnt > 256 || Blks > 16) {{
          if (Lun == 5) {{ continue; }}
          return EFI_DEVICE_ERROR;
        }}
        if (D77UfsExecRo (DmaBase, DmaPa, Lun, 0x28, (UINT32)EntLba, Blks) != 0) {{
          if (Lun == 5) {{ continue; }}
          return EFI_DEVICE_ERROR;
        }}
        for (UINTN E = 0; E < NumEnt && Lb->Parts < D77_BLOCK_MAX_PARTS - 1; ++E) {{
          CONST UINT8 *Ent = Data + E * EntSz;
          UINTN C, Nz = 0;
          CHAR8 PName[36];
          for (C = 0; C < 16; ++C) {{ if (Ent[C] != 0) {{ Nz = 1; break; }} }}
          if (!Nz) {{ continue; }}
          ZeroMem (PName, sizeof (PName));
          for (C = 0; C < 35; ++C) {{
            UINT16 Ch = (UINT16)(Ent[56 + C * 2] | ((UINT16)Ent[57 + C * 2] << 8));
            if (Ch == 0) {{ break; }}
            PName[C] = (Ch < 128) ? (CHAR8)Ch : '?';
          }}
          if (PName[0] == 0) {{ continue; }}
          if (Lun == 5) {{
            if (AsciiStrCmp (PName, "modemst1") != 0 &&
                AsciiStrCmp (PName, "modemst2") != 0 &&
                AsciiStrCmp (PName, "fsc") != 0 &&
                AsciiStrCmp (PName, "fsg") != 0) {{
              continue;
            }}
          }}
          {{
            UINT64 FirstLba = D77Le64 (Ent + 32);
            UINT64 LastLba  = D77Le64 (Ent + 40);
            UINT64 Attr     = D77Le64 (Ent + 48);
            UINT64 PBlks    = (LastLba >= FirstLba) ? (LastLba - FirstLba + 1ULL) : 0;
            D77_LOADER_BLOCK_PART *Pp = &Lb->Part[Lb->Parts++];
            CopyMem (Pp->Name, PName, sizeof (PName));
            Pp->BlockSize = 4096;
            Pp->Blocks    = PBlks;
            Pp->StartLba  = FirstLba;
            Pp->Unit      = Lun;
            Pp->Lun       = Lun;
            Pp->Flags     = 0;
            if (Lun == 0 && AsciiStrCmp (PName, "metadata") == 0) {{ MetaLba = FirstLba; MetaBlocks = PBlks; }}
            if (Lun == 0 && AsciiStrCmp (PName, "userdata") == 0) {{ DataLba = FirstLba; DataBlocks = PBlks; }}
            if (Lun == 4 && ((Attr & (1ULL << 50)) != 0)) {{
              if (AsciiStrCmp (PName, "boot_a") == 0) {{ ActiveSlot = 'a'; }}
              else if (AsciiStrCmp (PName, "boot_b") == 0) {{ ActiveSlot = 'b'; }}
              else if (AsciiStrCmp (PName, "modem_a") == 0) {{ ModemSlot = 'a'; }}
              else if (AsciiStrCmp (PName, "modem_b") == 0) {{ ModemSlot = 'b'; }}
            }}
          }}
        }}
      }}
    }}
  }}
  if (ActiveSlot == 0) {{ ActiveSlot = (ModemSlot != 0) ? ModemSlot : 'b'; }}
  if (OutActiveSlot != NULL) {{ *OutActiveSlot = ActiveSlot; }}

  if (MetaLba == 0 || MetaBlocks < 512 || DataLba == 0 || DataBlocks == 0) {{
    D68AppendStr (Log, LogLen, LogCap, "D77_ERR: metadata or userdata missing\\n");
    return EFI_NOT_FOUND;
  }}

  /* 5. Scan metadata (64 MiB) in sliding 2 MiB windows (step 512 KiB) for DSU system_gsi lp_metadata. */
  D68DrawLine (L"D77 STEP 3: FIND DSU IN METADATA...", 1);
  {{
    CONST UINT32 WinBlks  = 512U;  /* 2 MiB */
    CONST UINT32 StepBlks = 128U;  /* 512 KiB */
    UINT64       UserdataSectors = DataBlocks * 8ULL;
    UINT64       Pos = 0;

    if (D77UfsReadBlocks (DmaBase, DmaPa, 0, (UINT32)MetaLba, WinBlks, WinBuf) != 0) {{
      D68AppendStr (Log, LogLen, LogCap, "D77_ERR: metadata read 0 failed\\n");
      return EFI_DEVICE_ERROR;
    }}
    while (Pos < MetaBlocks) {{
      UINT32 ValidBlks = (MetaBlocks - Pos < WinBlks) ? (UINT32)(MetaBlocks - Pos) : WinBlks;
      BOOLEAN IsLast   = (Pos + ValidBlks >= MetaBlocks);
      UINT32  ScanLim  = IsLast ? ValidBlks : StepBlks;
      UINT32  B;

      for (B = 0; B < ScanLim; ++B) {{
        UINT64 Off = (UINT64)B * 4096ULL;
        if (D77Le32 (WinBuf + Off) != D77_LP_GEOMETRY) {{ continue; }}
        UINT64 CandBytes = 0, CandFirst = 0;
        UINT32 CandExt = 0;
        if (D77ParseLpMetadata (WinBuf + Off, (UINT64)(ValidBlks - B) * 4096ULL, UserdataSectors,
                                &CandBytes, &CandFirst, &CandExt)) {{
          DsuFound    = TRUE;
          DsuBytes    = CandBytes;
          DsuFirstSec = CandFirst;
          DsuExtents  = CandExt;
          break;
        }}
      }}
      if (DsuFound || IsLast) {{ break; }}
      Pos += StepBlks;
      CopyMem (WinBuf, WinBuf + StepBlks * 4096U, (WinBlks - StepBlks) * 4096U);
      {{
        UINT32 Need = (MetaBlocks - (Pos + WinBlks - StepBlks) < StepBlks)
                      ? (UINT32)(MetaBlocks - (Pos + WinBlks - StepBlks)) : StepBlks;
        if (Need > 0) {{
          if (D77UfsReadBlocks (DmaBase, DmaPa, 0, (UINT32)(MetaLba + Pos + WinBlks - StepBlks),
                                Need, WinBuf + (WinBlks - StepBlks) * 4096U) != 0) {{
            D68AppendStr (Log, LogLen, LogCap, "D77_ERR: metadata sliding read failed\\n");
            return EFI_DEVICE_ERROR;
          }}
        }}
      }}
    }}
  }}

  if (!DsuFound || (DsuBytes / 4096ULL) <= D77_WRITE_FIRST || (DsuFirstSec % 8ULL) != 0) {{
    D68AppendStr (Log, LogLen, LogCap, "D77_ERR: DSU system_gsi not found or too small\\n");
    return EFI_NOT_FOUND;
  }}

  /* 6. Verify first block of system_gsi in userdata has APFS container magic "NXSB" at offset 32! */
  {{
    UINT64 FirstApfsLba = DataLba + (DsuFirstSec / 8ULL);
    UINT8 *Data = DmaBase + 0x2000;
    if (D77UfsExecRo (DmaBase, DmaPa, 0, 0x28, (UINT32)FirstApfsLba, 1) != 0 ||
        CompareMem (Data + 32, "NXSB", 4) != 0) {{
      D68AppendStr (Log, LogLen, LogCap, "D77_ERR: system_gsi[0] missing APFS NXSB magic\\n");
      return EFI_COMPROMISED_DATA;
    }}
  }}

  /* 7. Add darwin (BLOCK_PART_DSU) entry & fill XNU struct loader_block! */
  {{
    UINT32 DarwinIdx = Lb->Parts++;
    D77_LOADER_BLOCK_PART *Dp = &Lb->Part[DarwinIdx];
    CopyMem (Dp->Name, "darwin", 7);
    Dp->BlockSize = 4096;
    Dp->Blocks    = DsuBytes / 4096ULL;
    Dp->StartLba  = 0;
    Dp->Unit      = 0xFFFF;
    Dp->Lun       = 0xFF;
    Dp->Flags     = D77_BLOCK_PART_DSU;

    Lb->Magic            = D77_BLOCK_MAGIC;
    Lb->Version          = D77_BLOCK_VERSION;
    Lb->Size             = sizeof (D77_LOADER_BLOCK);
    Lb->BufferSize       = 2U * 1024U * 1024U;
    Lb->BufferPa         = (UINT64)BufPa;
    Lb->WritePartPlusOne = DarwinIdx + 1U;
    Lb->WriteFirst       = D77_WRITE_FIRST;

    Lb->Native.HcPa        = D77_UFSHC_BASE;
    Lb->Native.AreaPa      = (UINT64)AreaPa;
    Lb->Native.AreaSize    = 4096U + 32U * 4096U;
    Lb->Native.UcdOffset   = 4096U;
    Lb->Native.UcdSize     = 4096U;
    Lb->Native.Slots       = 32U;
    Lb->Native.UefiUtrlba  = (UINT32)DmaPa;
    Lb->Native.UefiUtrlbau = (UINT32)(DmaPa >> 32);
  }}

  /* Leave Slot 0 of UEFI's transfer list (DmaPa) holding a whitelisted READ(10) on LUN 0! */
  (VOID)D77UfsExecRo (DmaBase, DmaPa, 0, 0x28, 1, 1);

  DarwinFlush (SharedAlignedPa, sizeof (D77_LOADER_BLOCK));
  DarwinFlush (DmaPa, 32 * EFI_PAGE_SIZE);
  DarwinFlush (AreaPa, 64 * EFI_PAGE_SIZE);
  DarwinFlush (BufPa, 512 * EFI_PAGE_SIZE);

  D68AppendStr (Log, LogLen, LogCap, "D77_UFS_DSU_OK parts=");
  D68AppendDec (Log, LogLen, LogCap, Lb->Parts);
  D68AppendStr (Log, LogLen, LogCap, " dsu_mb=");
  D68AppendDec (Log, LogLen, LogCap, DsuBytes >> 20);
  D68AppendStr (Log, LogLen, LogCap, " ext=");
  D68AppendDec (Log, LogLen, LogCap, DsuExtents);
  D68AppendStr (Log, LogLen, LogCap, " shared=0x");
  D68AppendHex (Log, LogLen, LogCap, SharedAlignedPa, 8);
  D68AppendStr (Log, LogLen, LogCap, " area=0x");
  D68AppendHex (Log, LogLen, LogCap, AreaPa, 8);
  D68AppendStr (Log, LogLen, LogCap, " uefi_ba=0x");
  D68AppendHex (Log, LogLen, LogCap, DmaPa, 8);
  D68AppendStr (Log, LogLen, LogCap, " slot=");
  {{
    CHAR8 SlotStr[2];
    SlotStr[0] = ActiveSlot;
    SlotStr[1] = 0;
    D68AppendStr (Log, LogLen, LogCap, SlotStr);
  }}
  D68AppendStr (Log, LogLen, LogCap, "\\n");

  D68DrawLine (L"D77 UFS+DSU NXSB OK! LAUNCHING XNU...", 2);
  *OutSharedPa = SharedAlignedPa;
  return EFI_SUCCESS;
}}

STATIC EFI_USB_DEVICE_PROTOCOL *
D77StartUsbOptional (VOID)
{{
  STATIC VOID *Cfg   = usb_cfg_desc;
  STATIC VOID *SsCfg = usb_ss_cfg_desc;
  STATIC EFI_USB_STRING_DESCRIPTOR *Strings[] = {{
    (VOID *)usb_str0, (VOID *)usb_str_mfr, (VOID *)usb_str_prod,
    (VOID *)usb_str_serial, (VOID *)usb_str_iface
  }};
  STATIC USB_DEVICE_DESCRIPTOR_SET Set = {{
    (VOID *)usb_dev_desc, &Cfg, (VOID *)usb_ss_dev_desc, &SsCfg,
    (VOID *)usb_qualifier, usb_bos, ARRAY_SIZE (Strings), Strings
  }};
  EFI_GUID                 Q    = QCOM_USB_DEVICE_GUID;
  EFI_GUID                 F    = EFI_USBFN_IO_PROTOCOL_GUID;
  EFI_GUID                 Init = QCOM_USB_INIT_EVENT_GUID;
  EFI_USB_DEVICE_PROTOCOL *Usb  = NULL;
  VOID                    *Fn   = NULL;
  EFI_EVENT                Ev   = NULL;
  UINTN                    I;

  if (EFI_ERROR (gBS->LocateProtocol (&F, NULL, &Fn))) {{
    if (!EFI_ERROR (gBS->CreateEventEx (EVT_NOTIFY_SIGNAL, TPL_CALLBACK, D68UsbNotify, NULL, &Init, &Ev))) {{
      (VOID)gBS->SignalEvent (Ev);
      (VOID)gBS->CloseEvent (Ev);
    }}
    for (I = 0; I < 50 && EFI_ERROR (gBS->LocateProtocol (&F, NULL, &Fn)); ++I) {{
      gBS->Stall (100000);
    }}
  }}
  if (EFI_ERROR (gBS->LocateProtocol (&F, NULL, &Fn)) ||
      EFI_ERROR (gBS->LocateProtocol (&Q, NULL, (VOID **)&Usb)) || Usb == NULL) {{
    return NULL;
  }}
  if (EFI_ERROR (Usb->StartEx (&Set))) {{
    return NULL;
  }}
  return Usb;
}}
"""

c_p = drv_dir / "DarwinBoot.c"
s = c_p.read_text()

# Apply D75i's dual-parser.inc (required for xnu.macho.adt) and 8 GiB WINDOW_SIZE (required by start.s)!
s = (
    s[: s.index("STATIC\nBOOLEAN\nAdtNode (")]
    + (root / "host-check/d63/dual-parser.inc").read_text()
    + s[s.index("// A floor is honoured") :]
)
assert "#define WINDOW_SIZE  SIZE_256MB" in s
s = s.replace("#define WINDOW_SIZE  SIZE_256MB", "#define WINDOW_SIZE  (8ULL * SIZE_1GB)")

anchor_hdr = '#include "DiagFont.h"'
assert s.count(anchor_hdr) == 1
s = s.replace(
    anchor_hdr,
    anchor_hdr
    + "\n#include <Protocol/LoadedImage.h>"
    + "\n#include <Protocol/Rng.h>"
    + "\n#include <Protocol/UsbFunctionIo.h>"
    + "\n#include <Protocol/EFIUsbDevice.h>",
)

anchor_fn = "\nSTATIC\nEFI_STATUS\nEFIAPI\nBoot ("
assert s.count(anchor_fn) == 1
s = s.replace(anchor_fn, "\n" + d77_helpers + anchor_fn)

assert "&RamdiskOffset, &TrustCacheOffset" in s
s = s.replace("&RamdiskOffset, &TrustCacheOffset", "&RamdiskOffset, &SecondOffset, &TrustCacheOffset")

anchor_vars = "  UINT64                          RamdiskAddress;"
assert s.count(anchor_vars) == 1
s = s.replace(
    anchor_vars,
    anchor_vars
    + "\n  UINTN                           SecondOffset = MAX_UINTN;"
    + "\n  UINT8                          *LafaSeed = NULL;"
    + "\n  EFI_USB_DEVICE_PROTOCOL        *D77Usb = NULL;"
    + "\n  BOOLEAN                         D77IsQemu = FALSE;"
    + "\n  UINT64                          D77UfsSharedPa = 0;"
    + "\n  CHAR8                          *D77Core0Log = NULL;"
    + "\n  UINTN                           D77Core0LogLen = 0;",
)

anchor_unused = "  (VOID)This;"
assert s.count(anchor_unused) == 1
s = s.replace(
    anchor_unused,
    "  (VOID)This; (VOID)Version; (VOID)Attempt; (VOID)Cursor; (VOID)mImage; (VOID)SecondOffset; (VOID)&D68ReceiveLargeMd1;",
)

# Before copying CommandLine into BootArgs, run D77InitUfsAndDsu and append ufs_shared_pa=0x...
anchor_cmdline_copy = "  CopyMem (Args->CommandLine, CommandLine, sizeof (CommandLine));"
assert s.count(anchor_cmdline_copy) == 1
ufs_hook = """
  D77Core0Log = AllocateZeroPool (16384);
  if (D77Core0Log == NULL) { Status = EFI_OUT_OF_RESOURCES; goto Fail; }
  if (AsciiStrStr (CommandLine, "lafa.d81=1") != NULL) {
    CHAR8 D85ActiveSlot = 'b';
    Status = D77InitUfsAndDsu (Request, &D77UfsSharedPa, &D85ActiveSlot, D77Core0Log, &D77Core0LogLen, 16384);
    if (EFI_ERROR (Status)) {
      CHAR16 ErrLine[48];
      UnicodeSPrint (ErrLine, sizeof (ErrLine), L"D77 UFS/DSU ERR 0x%lx", (UINT64)Status);
      D68DrawLine (ErrLine, 2);
      D77Usb = D77StartUsbOptional ();
      if (D77Usb != NULL) {
        EFI_PHYSICAL_ADDRESS ErrComb = 0;
        VOID *RxB = NULL, *TxB = NULL;
        if (!EFI_ERROR (gBS->AllocatePages (AllocateAnyPages, EfiLoaderData, 16, &ErrComb)) &&
            !EFI_ERROR (D77Usb->AllocateTransferBuffer (4096, &RxB)) &&
            !EFI_ERROR (D77Usb->AllocateTransferBuffer (D68_LIVE_USB_CHUNK, &TxB))) {
          D68_LIVE_SESSION ErrSess;
          ZeroMem (&ErrSess, sizeof (ErrSess));
          ErrSess.Core0Log = D77Core0Log;
          ErrSess.Core0LogLen = D77Core0LogLen;
          ErrSess.Core0LogCap = 16384;
          ErrSess.CombinedBuf = (UINT8 *)(UINTN)ErrComb;
          ErrSess.CombinedCap = 16U * EFI_PAGE_SIZE;
          ErrSess.FlushRange = DarwinFlush;
          ErrSess.ReadCntVct = D68ReadCntVct;
          ErrSess.ReadCntFrq = D68ReadCntFrq;
          D68DrawLine (L"D77 ERR USB READY (lafa-d68-send -log-only)", 3);
          {
            UINTN Unused = 0;
            (VOID)D68LiveNextEvent (D77Usb, 0, &Unused, &ErrSess, 0);
          }
          (VOID)D68ServeLiveLog (D77Usb, RxB, TxB, &ErrSess);
        }
      }
      goto Fail;
    }
    {
      UINTN CurLen = AsciiStrLen (CommandLine);
      CHAR8 SlotArg[10];
      SlotArg[0] = ' '; SlotArg[1] = 'm'; SlotArg[2] = 's'; SlotArg[3] = 'l';
      SlotArg[4] = 'o'; SlotArg[5] = 't'; SlotArg[6] = '='; SlotArg[7] = D85ActiveSlot; SlotArg[8] = 0;
      D68AppendStr (CommandLine, &CurLen, sizeof (CommandLine), " ufs_shared_pa=0x");
      D68AppendHex (CommandLine, &CurLen, sizeof (CommandLine), D77UfsSharedPa, 1);
      D68AppendStr (CommandLine, &CurLen, sizeof (CommandLine), SlotArg);
      D68AppendStr (D77Core0Log, &D77Core0LogLen, 16384, "D85_ARGS len=");
      D68AppendDec (D77Core0Log, &D77Core0LogLen, 16384, CurLen);
      D68AppendStr (D77Core0Log, &D77Core0LogLen, 16384, " rev=r33\\n");
    }
  }
""" + anchor_cmdline_copy
s = s.replace(anchor_cmdline_copy, ufs_hook)

anchor_copy = "  CopyMem ((VOID *)(UINTN)TreeAddress, Tree, TreeSize);"
assert s.count(anchor_copy) == 1
qemu_gic_c = ",".join(str(x) for x in meta["qemu_gic_bytes"])
cpu_reg_patches = "\n".join(
    f"      WriteUnaligned32 ((UINT32 *)(UINTN)(TreeAddress + {off}), {idx + 1}U);"
    for idx, off in enumerate(meta["off_cpu_regs"])
)
adt_patch = anchor_copy + f"""
  {{
    STATIC EFI_GUID TestGuid = {{0xe7423fb4,0x30cc,0x427f,{{0xba,0xc9,0x49,0x8f,0x9b,0x98,0x28,0xd4}}}};
    STATIC CONST UINT8 QemuGic[] = {{ {qemu_gic_c} }};
    EFI_RNG_PROTOCOL *Rng = NULL;
    VOID *Test = NULL;
    EFI_STATUS Found;
    if (TreeSize != {meta['adt_size']}U) {{
      Status = EFI_COMPROMISED_DATA;
      goto Fail;
    }}
    WriteUnaligned64 ((UINT64 *)(UINTN)(TreeAddress + {meta['off_dram_base']}), Address);
    WriteUnaligned64 ((UINT64 *)(UINTN)(TreeAddress + {meta['off_dram_size']}), (UINT64)WindowSize);
    if ((gST != NULL) && (gST->RuntimeServices != NULL) && (gST->RuntimeServices->GetTime != NULL)) {{
      EFI_TIME UefiTime;
      if (!EFI_ERROR (gST->RuntimeServices->GetTime (&UefiTime, NULL)) &&
          (UefiTime.Year >= 2024) && (UefiTime.Year <= 2099) &&
          (UefiTime.Month >= 1) && (UefiTime.Month <= 12) &&
          (UefiTime.Day >= 1) && (UefiTime.Day <= 31)) {{
        INT64  Y    = (INT64)UefiTime.Year - ((UefiTime.Month <= 2) ? 1 : 0);
        INT64  Era  = (Y >= 0 ? Y : Y - 399) / 400;
        UINT64 Yoe  = (UINT64)(Y - Era * 400);
        UINT64 M    = (UINT64)UefiTime.Month;
        UINT64 Doy  = (153ULL * (M > 2 ? (M - 3) : (M + 9)) + 2ULL) / 5ULL + (UINT64)UefiTime.Day - 1ULL;
        UINT64 Doe  = Yoe * 365ULL + Yoe / 4ULL - Yoe / 100ULL + Doy;
        INT64  Days = Era * 146097LL + (INT64)Doe - 719468LL;
        if (Days > 0) {{
          UINT64 Epoch = (UINT64)Days * 86400ULL +
                         (UINT64)UefiTime.Hour * 3600ULL +
                         (UINT64)UefiTime.Minute * 60ULL +
                         (UINT64)UefiTime.Second;
          WriteUnaligned64 ((UINT64 *)(UINTN)(TreeAddress + {meta['off_boot_epoch']}), Epoch);
        }}
      }}
    }}
    LafaSeed = (UINT8 *)(UINTN)(TreeAddress + {meta['off_seed']});
    Status = gBS->LocateProtocol (&gEfiRngProtocolGuid, NULL, (VOID **)&Rng);
    if (!EFI_ERROR (Status) && Rng != NULL) {{
      Status = Rng->GetRNG (Rng, NULL, 256, LafaSeed);
    }}
    if (EFI_ERROR (Status)) {{
      UINTN K;
      UINT64 Mix = D68ReadCntVct () ^ Address ^ 0x77A55A77C33C77A5ULL;
      for (K = 0; K < 256; ++K) {{
        Mix = Mix * 6364136223846793005ULL + 1442695040888963407ULL;
        LafaSeed[K] = (UINT8)(Mix >> 56);
      }}
      Status = EFI_SUCCESS;
    }}
    Found = gBS->LocateProtocol (&TestGuid, NULL, &Test);
    if (Found == EFI_SUCCESS && Test != NULL) {{
      D77IsQemu = TRUE;
      CopyMem ((UINT8 *)(UINTN)(TreeAddress + {meta['off_gic']}), QemuGic, sizeof (QemuGic));
      CopyMem ((UINT8 *)(UINTN)(TreeAddress + {meta['off_psci']}), "hvc\\0", 4);
      CopyMem ((UINT8 *)(UINTN)(TreeAddress + {meta['off_darwin_board']}), "qemuv0\\0", 7);
{cpu_reg_patches}
    }} else if (Found != EFI_NOT_FOUND || Video[3] != 1440 || Video[4] != 3136) {{
      Status = EFI_UNSUPPORTED;
      goto Fail;
    }}
  }}
"""
s = s.replace(anchor_copy, adt_patch)

anchor_rd = "    if (KeepPacked) { CopyMem"
assert s.count(anchor_rd) == 1
s = s.replace(
    anchor_rd,
    "    if (SecondOffset != MAX_UINTN && SecondOffset >= 36) {\n"
    "      WriteUnaligned64 ((UINT64 *)(UINTN)(TreeAddress + SecondOffset), RamdiskAddress);\n"
    "      WriteUnaligned64 ((UINT64 *)(UINTN)(TreeAddress + SecondOffset + 8), 0ULL);\n"
    "      if (CompareMem ((UINT8 *)(UINTN)(TreeAddress + SecondOffset - 36), \"RAMDisk1\", 9) == 0) {\n"
    "        ((UINT8 *)(UINTN)(TreeAddress + SecondOffset - 36))[7] = 'X';\n"
    "      }\n"
    "    }\n"
    + anchor_rd,
)

anchor_ebs = '  Print (L"DARWINBOOT: inputs validated; exiting boot services\\n");'
assert s.count(anchor_ebs) == 1
ebs_tail_start = s.index(anchor_ebs)
fail_start = s.index("\nFail:\n")
d77_handoff = """  Print (L"DARWINBOOT: launching D77 STANDALONE UFS/DSU 7-core SMP XNU\\n");
  {
    EFI_PHYSICAL_ADDRESS LaunchPa = 0, CombPa = 0;
    D68_LAUNCH_CTX      *Launch = NULL;
    VOID                *LiveRxBuf = NULL;
    VOID                *LiveTxBuf = NULL;
    D68_LIVE_SESSION     LiveSess;
    UINT64               TargetMpidr = D77IsQemu ? 1ULL : 0x10100ULL;
    INT64                PsciRc;
    UINTN                WaitI;

    Status = gBS->AllocatePages (AllocateAnyPages, EfiLoaderData, 1, &LaunchPa);
    if (EFI_ERROR (Status)) { goto Fail; }
    Status = gBS->AllocatePages (AllocateAnyPages, EfiLoaderData, 4096, &CombPa);
    if (EFI_ERROR (Status)) { gBS->FreePages (LaunchPa, 1); goto Fail; }

    /* Non-blocking optional USB live-log setup (never blocks standalone unplugged boot!). */
    D77Usb = D77StartUsbOptional ();
    if (D77Usb != NULL) {
      if (EFI_ERROR (D77Usb->AllocateTransferBuffer (4096, &LiveRxBuf)) ||
          EFI_ERROR (D77Usb->AllocateTransferBuffer (D68_LIVE_USB_CHUNK, &LiveTxBuf))) {
        LiveRxBuf = NULL;
        LiveTxBuf = NULL;
        (VOID)D77Usb->Stop ();
        D77Usb = NULL;
      }
    }

    Launch = (D68_LAUNCH_CTX *)(UINTN)LaunchPa;
    ZeroMem (Launch, EFI_PAGE_SIZE);
    Launch->EntryPa   = Address + Kernel.Entry - Kernel.Base;
    Launch->ArgsPa    = ArgsAddress;
    Launch->Stage     = 0;
    Launch->PsciByHvc = D77IsQemu ? 1ULL : 0ULL;

    ZeroMem (&LiveSess, sizeof (LiveSess));
    LiveSess.Launch         = Launch;
    LiveSess.KernelPa       = Address;
    LiveSess.KernelVa       = D68_KERNEL_VA;
    LiveSess.KernelSize     = D68_KERNEL_SIZE;
    LiveSess.LoaderLogPa    = Address + D68_LOADER_LOG_OFF;
    LiveSess.LoaderLogLenPa = Address + D68_LOADER_LOG_LEN_OFF;
    LiveSess.PanicStrPa     = Address + D68_PANIC_STR_OFF;
    LiveSess.Core0Log       = D77Core0Log;
    LiveSess.Core0LogLen    = D77Core0LogLen;
    LiveSess.Core0LogCap    = 16384;
    LiveSess.CombinedBuf    = (UINT8 *)(UINTN)CombPa;
    LiveSess.CombinedCap    = 4096U * EFI_PAGE_SIZE;
    LiveSess.TargetMpidr    = TargetMpidr;
    LiveSess.FlushRange     = DarwinFlush;
    LiveSess.ReadCntVct     = D68ReadCntVct;
    LiveSess.ReadCntFrq     = D68ReadCntFrq;

    D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, "D77_CORE0 standalone win=0x");
    D68AppendHex (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, Address, 1);
    D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, " winsz=0x");
    D68AppendHex (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, WindowSize, 1);
    D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, " entry=0x");
    D68AppendHex (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, Launch->EntryPa, 1);
    D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, "\\n");

    DarwinFlush ((UINT64)(UINTN)&D68LaunchXnuEntry,
                 (UINT64)((UINTN)&D68LaunchXnuEntryEnd - (UINTN)&D68LaunchXnuEntry) + 64ULL);
    DarwinFlush (LaunchPa, EFI_PAGE_SIZE);
    DarwinFlush (Address, Used);

    D68MaskCore0Irqs ();

    PsciRc = D68PsciCall (PSCI_CPU_ON, TargetMpidr, (UINT64)(UINTN)&D68LaunchXnuEntry,
                          LaunchPa, D77IsQemu ? 1ULL : 0ULL);
    LiveSess.PsciOnRc = PsciRc;
    D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, "D77_PSCI_ON rc=");
    D68AppendSigned (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, PsciRc);
    D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, "\\n");

    if (PsciRc == 0) {
      for (WaitI = 0; WaitI < 500000; ++WaitI) {
        DarwinFlush (LaunchPa, 64);
        if (Launch->Stage != 0) { break; }
      }
      D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, "D77_TARGET_ARRIVED stage=0x");
      D68AppendHex (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, Launch->Stage, 1);
      D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, "\\n");
      {
        UINT64 TStart = D68ReadCntVct ();
        UINT64 TWait  = D68ReadCntFrq () * 2ULL;
        UINT32 LLen   = 0;
        while ((D68ReadCntVct () - TStart) < TWait) {
          DarwinFlush (LiveSess.LoaderLogLenPa, 64);
          LLen = *(volatile UINT32 *)(UINTN)LiveSess.LoaderLogLenPa;
          if (LLen != 0) { break; }
          DarwinFlush (LaunchPa, 64);
          if (Launch->Stage == 0xDEADULL) { break; }
        }
        if (LLen == 0) {
          UINT64 CrumbPa = Address + D68_LOADER_CRUMB_OFF;
          UINT64 CrumbVal;
          UINT64 PanicPtr;
          DarwinFlush (LaunchPa, 64);
          DarwinFlush (CrumbPa, 64);
          DarwinFlush (LiveSess.PanicStrPa, 64);
          CrumbVal = *(volatile UINT64 *)(UINTN)CrumbPa;
          PanicPtr = *(volatile UINT64 *)(UINTN)LiveSess.PanicStrPa;
          D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, "D77_DIAG stage=0x");
          D68AppendHex (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, Launch->Stage, 1);
          D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, " esr=0x");
          D68AppendHex (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, Launch->FaultEsr, 8);
          D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, " elr=0x");
          D68AppendHex (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, Launch->FaultElr, 16);
          D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, " far=0x");
          D68AppendHex (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, Launch->FaultFar, 16);
          D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, " crumb=0x");
          D68AppendHex (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, CrumbVal, 1);
          D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, " panic=0x");
          D68AppendHex (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, PanicPtr, 1);
          D68AppendStr (D77Core0Log, &LiveSess.Core0LogLen, LiveSess.Core0LogCap, "\\n");
        }
      }
    }

    if (D77Usb != NULL && LiveRxBuf != NULL && LiveTxBuf != NULL) {
      UINTN Unused = 0;
      (VOID)D68LiveNextEvent (D77Usb, 0, &Unused, &LiveSess, 0);
      (VOID)D68ServeLiveLog (D77Usb, LiveRxBuf, LiveTxBuf, &LiveSess);
      (VOID)D77Usb->FreeTransferBuffer (LiveTxBuf);
      (VOID)D77Usb->FreeTransferBuffer (LiveRxBuf);
      (VOID)D77Usb->Stop ();
    }
    for (;;) { __asm__ volatile ("wfi"); }
  }
"""
s = s[:ebs_tail_start] + d77_handoff + s[fail_start:]
s = s.replace(
    "\nFail:\n",
    "\nFail:\n"
    "  if (D77Usb != NULL) { (VOID)D77Usb->Stop (); }\n"
    "  if (LafaSeed != NULL) { ZeroMem (LafaSeed, 256); }\n",
)
ufs_part = d77_helpers[d77_helpers.index("D77UfsQuery"):]
assert "0x2a" not in ufs_part.lower() and "0x8a" not in ufs_part.lower() and "writeblocks" not in s.lower()
c_p.write_text(s)
print("Patched DarwinBoot.c for D77 (standalone UFS+DSU + optional USB live log).")

D77_ARGS_PREFIX = (
    "cpus=7 lafa.d81=1 rd=md0 lafa_ufs_root=1 ufs=2 ufs_write=1 ufs_native=1 c8=12 "
    "ufs_poller=0 var_flash=ufs launchd_unsecure_cache=1 gpu=1 gpu8_speed=14 metal=1 "
    "metal_m2v=1 fb_hz=120 fbtrace=10 touchscreen=1 buttons=1 backlight=2 backlight_dma=1 "
    "lowdma=0xff200000 lowdma_mb=1 scmi_perf=2 thermal=1 park_small=0 fast_pri=46 "
    "rtc=1 vbat=1 pcie_rails=1 pcie_bob1=1 nw=1 nw_pk=1 nw_pk_bd=1 nw_pk_cc=0 nw_pk_he=0 "
    "deep_idle_us=560 sample=0"
)
assert len(D77_ARGS_PREFIX) + 128 <= 607, f"D77_ARGS_PREFIX too long ({len(D77_ARGS_PREFIX)}) for BOOT_LINE_LENGTH=608!"
(out / "unixnu.toml").write_text(f"""version = 1
[boot]
default = "cell"
timeout = 5
rotate = 0
[ui]
title = "GT8 PRO IOS26 D84 (23G90 US)"
[kits]
autoload = false
[[entry]]
id = "exit"
title = "80 Exit to Android/FB"
type = "action"
action = "exit"
[[entry]]
id = "mpss"
title = "84 IOS26 CELL+BT+AUDIO (Default)"
type = "xnu"
path = "xnu.macho"
initrd = "root.img"
args = "{D77_ARGS_PREFIX} adsp=1 battmgr=0 voice_audio=0 cell=1 mpss_wdog=1 bt=2 spk=1 metal_procs=MobilePhone,InCallService,ScreenshotServicesService"
[[entry]]
id = "cell"
title = "84 IOS26 CELL+BT+AUDIO (Phase 2)"
type = "xnu"
path = "xnu.macho"
initrd = "root.img"
args = "{D77_ARGS_PREFIX} adsp=1 battmgr=0 voice_audio=0 cell=1 mpss_wdog=1 bt=2 spk=1 metal_procs=MobilePhone,InCallService,ScreenshotServicesService"
[[entry]]
id = "base"
title = "81 IOS26 No-Modem (Safe)"
type = "xnu"
path = "xnu.macho"
initrd = "root.img"
args = "{D77_ARGS_PREFIX} metal_procs=MobilePhone,InCallService,ScreenshotServicesService"
[[entry]]
id = "shutdown"
title = "Power off"
type = "action"
action = "shutdown"
""")

fat_p = out / "payload.fat"
if fat_p.exists():
    fat_p.unlink()
env_mt = dict(
    PATH=f"{B}/gt8-tools/mtools/usr/bin:/usr/bin:/bin",
    LD_LIBRARY_PATH=f"{B}/host-tools/usr/lib",
    TZ="UTC",
    SOURCE_DATE_EPOCH="315532800",
    MTOOLS_SKIP_CHECK="1",
)
# 163840 * 512 = 80 MiB (fits 26 MB xnu.macho + 44 MB root.img with Mesa OSMesa + UFSDxe.efi cleanly!)
sp.run(["mformat", "-C", "-i", str(fat_p), "-T", "163840", "-h", "16", "-s", "32", "-N", "80", "-v", "LAFAD81", "::"], env=env_mt, check=True)
fb = bytearray(fat_p.read_bytes())
if any(fb[446:462]):
    fb[446:462] = bytes(16)
fat_p.write_bytes(fb)
sp.run(["mmd", "-i", str(fat_p), "::EFI", "::EFI/UniXNU"], env=env_mt, check=True)
for fn in ("unixnu.toml", "xnu.macho", "xnu.macho.adt", "root.img", "UFSDxe.efi"):
    sp.run(["mcopy", "-m", "-i", str(fat_p), str(out / fn), f"::EFI/UniXNU/{fn}"], env=env_mt, check=True)

raw_fat = fat_p.read_bytes()
(edk / "MdePkg/Include/Protocol/LafaDisk.h").write_text(f"""// Generated by build_d77.py
#ifndef LAFA_DISK_H
#define LAFA_DISK_H
#define LAFA_DISK_GUID {{0x3E10BF20,0x8C11,0x4F6D,{{0xA2,0x73,0x1B,0x94,0x0E,0xD6,0x52,0x3B}}}}
typedef struct {{ UINT64 Base; UINT64 Size; }} LAFA_DISK;
#define LAFA_BYTES {len(raw_fat)}ULL
#define LAFA_CRC32 0x{zlib.crc32(raw_fat) & 0xffffffff:08x}U
#endif
""")

T = B / "gt8-tools"
env_b = os.environ.copy()
env_b["WORKSPACE"] = str(mu)
env_b["UNIXNU_EDK2"] = str(edk)
env_b["CLANG_BIN"] = f"{B}/llvm/bin/"
env_b["PACKAGES_PATH"] = ":".join([
    str(mu), str(mu / "Platforms/Realme"), str(mu / "UxApp"), str(edk),
    str(B / "Mu-Silicium/Common/Mu"), str(B / "Mu-Silicium/Common/Mu_OEM_Sample"),
    str(mu / "Silicon/Qualcomm"), str(mu / "Silicon/Silicium"), str(B / "Mu-Silicium/Silicium-ACPI"),
])
env_b["EDK_TOOLS_PATH"] = str(edk / "BaseTools")
env_b["CONF_PATH"] = str(mu / "Build/Conf")
env_b["PYTHON_COMMAND"] = "python3"
env_b["PATH"] = ":".join([
    f"{edk}/BaseTools/BinWrappers/PosixLike", f"{edk}/BaseTools/Source/C/bin",
    f"{B}/Mu-Silicium/.venv/bin", f"{B}/ux-tools", f"{T}/dtc/usr/bin", f"{T}/mtools/usr/bin",
    f"{B}/llvm/bin", f"{B}/host-tools/usr/bin",
    f"{B}/nuget/mu_nasm/20016.1.1/mu_nasm/Linux-x86-64", env_b.get("PATH", "/usr/bin:/bin"),
])
libs = [f"{B}/host-tools/usr/lib"] + [str(p) for p in T.rglob("usr/lib") if p.is_dir()]
env_b["LD_LIBRARY_PATH"] = ":".join(libs)

log_p = here / "build_mu.log"
with log_p.open("w") as lf:
    rc = sp.run([
        "build", "-p", "Platforms/Realme/lafaPkg/lafa.dsc", "-a", "AARCH64", "-b", "DEBUG",
        "-t", "CLANGPDB", "-n", "6",
        "-D", "FD_BASE=0xC6900000", "-D", "FD_SIZE=0x300000", "-D", "FD_BLOCKS=768",
        "-D", "DEVICE_MODEL=lafa", "-D", "ENABLE_SECUREBOOT=0", "-D", "MEMORY_PROTECTION=TRUE",
        "-D", "SHIP_MODE=FALSE", "-D", "BUILDID_STRING=lafa-d81",
    ], cwd=mu, env=env_b, stdout=lf, stderr=sp.STDOUT)
if rc.returncode != 0:
    print("\n".join(log_p.read_text().splitlines()[-40:]))
    sys.exit(rc.returncode)

sys.path.insert(0, str(B / "UniXNU/scripts"))
from unixnu.bootimg import verify

fv_dir = mu / "Build/lafaPkg/DEBUG_CLANGPDB/FV"
names = {}
for line in (fv_dir / "Guid.xref").read_text().splitlines():
    if len(line.split()) == 2:
        k, v = line.split()
        names.setdefault(k.lower(), v)
fv_bytes = (fv_dir / "FVMAIN.Fv").read_bytes()
pos = struct.unpack_from("<H", fv_bytes, 48)[0]
recs = []
while pos < len(fv_bytes):
    pos = (pos + 7) & ~7
    if not fv_bytes[pos:].strip(b"\xff"):
        break
    k = str(uuid.UUID(bytes_le=fv_bytes[pos : pos + 16]))
    l = int.from_bytes(fv_bytes[pos + 20 : pos + 23], "little")
    recs.append((k, names.get(k, "?"), fv_bytes[pos + 18]))
    pos += l

assert all(not any(x in n.lower() for x in ("ufsdxe", "sdccdxe", "oplusproject", "massstorage", "xnuloader")) for _, n, _ in recs)
add = {"UsbfnDwc3Dxe", "UsbDeviceDxe", "UsbConfigDxe", "UsbInitDxe", "AcpiTableDxe"}
ffs_txt = "".join(f"{k} {n} type={t:#x}\n" for k, n, t in recs)
assert [line for line in ffs_txt.splitlines() if line.split()[1] not in add] == (B / "host/lafa-d52/ffs.txt").read_text().splitlines()
assert b"LAFA D77" in fv_bytes
print("D77 FV FFS audit PASS: EXACT D52/D68P baseline (ZERO UFSDxe in FV)")

spec = importlib.util.spec_from_file_location("audit", B / "UniXNU-lafa/tools/audit-fd.py")
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)
pkg = mu / "Platforms/Realme/lafaPkg"
audit.LISTS = [pkg / "Include/DXE.inc", pkg / "Include/APRIORI.inc"]
audit.FVMAIN = fv_dir / "FVMAIN.Fv"
count, findings = audit.audit_lists()
assert count and not findings, findings
warn = audit.audit_volume()
assert not any(n in audit.FORBIDDEN for n, _ in warn), warn
print("D77 audit-fd.py PASS:", count, "INF lines")

fd = (fv_dir / "SILICIUM_UEFI.fd").read_bytes()
fat = (out / "payload.fat").read_bytes()
load = int(tomllib.loads((B / "UniXNU-lafa/board.toml").read_text())["bootimg"]["load_base"], 0)
base, size = [int(x, 0) for x in re.search(r"-D FD_BASE=(0x\w+) -D FD_SIZE=(0x\w+)", (B / "UniXNU-lafa/wsl_install/build-uefi.sh").read_text()).groups()]
assert size == len(fd)

sp.run([
    f"{B}/llvm/bin/clang", "--target=aarch64-none-elf", "-c",
    f"-DLOAD_BASE={load}", f"-DFD_BASE={base}", f"-DFD_SIZE={size}",
    f"-DLAFA_FAT_SIZE={len(fat)}", "-DREQUIRES_KERNEL_HEADER=1",
    str(mu / "BootShim/BootShim.S"), "-o", str(out / "shim.o"),
], check=True)
sp.run([f"{B}/llvm/bin/llvm-objcopy", "-O", "binary", str(out / "shim.o"), str(out / "shim.bin")], check=True)
shim = (out / "shim.bin").read_bytes()
raw = shim + fd + fat
tree = (B / "official/vendor_boot_b/dtb").read_bytes()
kernel = out / "Image.gz-dtb"
kernel.write_bytes(gzip.compress(raw, mtime=0) + tree)
empty = out / "empty"
empty.write_bytes(b"")
img_out = out / "lafa-d81.img"
sp.run([
    sys.executable, str(mu / "Resources/Scripts/mkbootimg.py"),
    "--kernel", str(kernel), "--header_version", "4", "--pagesize", "4096",
    "--ramdisk", str(empty), "-o", str(img_out),
], check=True)
r = verify(img_out, raw, tree, empty, {"header_version": 4, "pagesize": 4096})
raw_img = img_out.read_bytes()
sha = hashlib.sha256(raw_img).hexdigest()
(out / "SHA256SUMS").write_text(f"{sha}  lafa-d81.img\n")
print(f"BUILT {img_out} size={len(raw_img)} ({len(raw_img)/1048576:.2f} MiB) sha256={sha} verify={r}")
