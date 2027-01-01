/* D68 Unified 2-Phase USB Engine:
 *   Phase 1: Fast 4.80 GiB (615 chunks) md1 staging into 8 GiB RAM window with
 *            single-pass streaming whole-volume SHA-256 (ARMv8 hardware SHA2 on AArch64!).
 *   Phase 2: Core-0 resident IRQ-free live XNU loader_log streaming over the EXACT SAME
 *            USB session (no disconnect, no ExitBootServices!).
 *
 * Compiles inside DarwinBoot.c (EDK2) and standalone host C unit tests.
 * No flash/erase/boot/reboot commands.
 */

#ifndef D68_STAGE_TIMEOUT_SECS
#define D68_STAGE_TIMEOUT_SECS 1800ULL
#endif

#define D68_LIVE_USB_CHUNK (64ULL * 1024ULL)

typedef struct {
  UINT64 EntryPa;
  UINT64 ArgsPa;
  UINT64 Stage;
  UINT64 FaultEsr;
  UINT64 FaultElr;
  UINT64 FaultFar;
  UINT64 PsciByHvc;
} D68_LAUNCH_CTX;

typedef struct {
  D68_LAUNCH_CTX *Launch;
  UINT64          KernelPa;
  UINT64          KernelVa;
  UINT64          KernelSize;
  UINT64          LoaderLogPa;
  UINT64          LoaderLogLenPa;
  UINT64          PanicStrPa;
  CHAR8          *Core0Log;
  UINTN           Core0LogLen;
  UINTN           Core0LogCap;
  UINT8          *CombinedBuf;
  UINTN           CombinedCap;
  UINTN           CombinedLen;
  UINTN           Core0Consumed;
  UINT32          XnuConsumed;
  BOOLEAN         PanicAppended;
  UINTN           StagedOff;
  UINTN           StagedLen;
  UINT64          TargetMpidr;
  INT64           PsciOnRc;
  UINT32          UsbRecoveries;
  VOID           (*FlushRange)(UINT64 Pa, UINT64 Size);
  UINT64         (*ReadCntVct)(VOID);
  UINT64         (*ReadCntFrq)(VOID);
} D68_LIVE_SESSION;

STATIC VOID
D68AppendStr (CHAR8 *Buf, UINTN *Len, UINTN Cap, CONST CHAR8 *S)
{
  while (*S != '\0' && *Len + 1 < Cap) {
    Buf[(*Len)++] = *S++;
  }
  if (*Len < Cap) {
    Buf[*Len] = '\0';
  }
}

STATIC VOID
D68AppendDec (CHAR8 *Buf, UINTN *Len, UINTN Cap, UINT64 V)
{
  CHAR8 Tmp[24];
  UINTN N = 0;

  if (V == 0) {
    Tmp[N++] = '0';
  } else {
    while (V > 0 && N < sizeof (Tmp)) {
      Tmp[N++] = (CHAR8)('0' + (V % 10));
      V /= 10;
    }
  }
  while (N > 0 && *Len + 1 < Cap) {
    Buf[(*Len)++] = Tmp[--N];
  }
  if (*Len < Cap) {
    Buf[*Len] = '\0';
  }
}

STATIC VOID
D68AppendHex (CHAR8 *Buf, UINTN *Len, UINTN Cap, UINT64 V, UINTN MinDigits)
{
  CHAR8 Tmp[20];
  UINTN N = 0;

  while ((V > 0 || N < MinDigits) && N < 16) {
    UINTN D = (UINTN)(V & 0xF);
    Tmp[N++] = (CHAR8)((D < 10) ? ('0' + D) : ('a' + (D - 10)));
    V >>= 4;
  }
  while (N > 0 && *Len + 1 < Cap) {
    Buf[(*Len)++] = Tmp[--N];
  }
  if (*Len < Cap) {
    Buf[*Len] = '\0';
  }
}

STATIC VOID
D68AppendSigned (CHAR8 *Buf, UINTN *Len, UINTN Cap, INT64 V)
{
  if (V < 0) {
    D68AppendStr (Buf, Len, Cap, "-");
    D68AppendDec (Buf, Len, Cap, (UINT64)(-(V + 1)) + 1ULL);
  } else {
    D68AppendDec (Buf, Len, Cap, (UINT64)V);
  }
}

STATIC BOOLEAN
D68ParseDec (CONST CHAR8 *S, UINTN *Out)
{
  UINT64 V = 0;
  UINTN  Digits = 0;

  while (*S == ' ') { S++; }
  if (*S == '\0') { return FALSE; }
  while (*S >= '0' && *S <= '9') {
    UINT64 D = (UINT64)(*S - '0');
    if (V > (0xFFFFFFFFULL - D) / 10ULL) { return FALSE; }
    V = V * 10ULL + D;
    S++;
    Digits++;
  }
  if (Digits == 0 || *S != '\0') { return FALSE; }
  *Out = (UINTN)V;
  return TRUE;
}

STATIC BOOLEAN
D68ParseHex8 (CONST CHAR8 *S, UINT64 *Out)
{
  UINT64 V = 0;
  UINTN  I;

  for (I = 0; I < 8; ++I) {
    CHAR8 C = S[I];
    V <<= 4;
    if (C >= '0' && C <= '9')      { V |= (UINT64)(C - '0'); }
    else if (C >= 'a' && C <= 'f') { V |= (UINT64)(C - 'a' + 10); }
    else if (C >= 'A' && C <= 'F') { V |= (UINT64)(C - 'A' + 10); }
    else                           { return FALSE; }
  }
  if (S[8] != '\0') { return FALSE; }
  *Out = V;
  return TRUE;
}

STATIC VOID
D68FormatDataHdr (UINT32 Len, CHAR8 *Out, UINTN OutSize)
{
  UINTN Pos = 0;
  if (OutSize < 13) { return; }
  D68AppendStr (Out, &Pos, OutSize, "DATA");
  D68AppendHex (Out, &Pos, OutSize, (UINT64)Len, 8);
}

/* Fast SHA-256 update using ARMv8 hardware SHA2 when available on AArch64. */
#ifdef D68_USE_ARMV8_SHA2
extern VOID D68Sha256BlocksArmv8 (UINT32 State[8], CONST UINT8 *Data, UINTN Blocks, CONST UINT32 *K);
#endif

STATIC VOID
D68Sha256UpdateFast (SHA256_CTX *Ctx, CONST UINT8 *Data, UINTN Len)
{
#ifdef D68_USE_ARMV8_SHA2
  if (Ctx->datalen > 0 && Ctx->datalen + Len >= 64) {
    UINTN Fill = 64 - Ctx->datalen;
    CopyMem (Ctx->data + Ctx->datalen, Data, Fill);
    D68Sha256BlocksArmv8 (Ctx->state, Ctx->data, 1, k);
    Ctx->bitlen += 512;
    Ctx->datalen = 0;
    Data += Fill;
    Len  -= Fill;
  }
  if (Len >= 64) {
    UINTN Blocks = Len / 64;
    D68Sha256BlocksArmv8 (Ctx->state, Data, Blocks, k);
    Ctx->bitlen += (UINT64)Blocks * 512ULL;
    Data += Blocks * 64;
    Len  -= Blocks * 64;
  }
  if (Len > 0) {
    CopyMem (Ctx->data + Ctx->datalen, Data, Len);
    Ctx->datalen += (UINT32)Len;
  }
#else
  sha256_update (Ctx, Data, Len);
#endif
}

STATIC BOOLEAN
D68MatchBlock (CONST UINT8 *Bytes, UINTN Length, CONST UINT8 *Expected)
{
  SHA256_CTX Ctx;
  UINT8      Hash[32];

  sha256_init (&Ctx);
  D68Sha256UpdateFast (&Ctx, Bytes, Length);
  sha256_final (&Ctx, Hash);
  return CompareMem (Hash, Expected, sizeof (Hash)) == 0;
}

/* =========================== PHASE 1: FAST 4.80 GiB MD1 STAGING =========================== */

STATIC INT32
D68ClassifyStageCmd (
  CONST CHAR8 *Cmd,
  UINT32       Block,
  UINT64       ExpectedLen,
  CHAR8       *ReplyBuf,
  UINTN        ReplyCap
  )
{
  UINTN Pos = 0;

  if (AsciiStrCmp (Cmd, "getvar:product") == 0) {
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, "OKAYlafa-d68");
    return 0;
  }
  if (AsciiStrCmp (Cmd, "getvar:d68-phase") == 0) {
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, "OKAYstage");
    return 0;
  }
  if (AsciiStrCmp (Cmd, "getvar:max-download-size") == 0) {
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, "OKAY0x00800000");
    return 0;
  }
  if (AsciiStrCmp (Cmd, "getvar:d68-next") == 0) {
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, "OKAY");
    D68AppendDec (ReplyBuf, &Pos, ReplyCap, (UINT64)Block);
    return 0;
  }
  if (AsciiStrCmp (Cmd, "oem:d68-cancel") == 0 || AsciiStrCmp (Cmd, "oem d68-cancel") == 0) {
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, "OKAYcancelled");
    return 2;
  }
  if (AsciiStrnCmp (Cmd, "download:", 9) == 0) {
    UINT64 Want = 0;
    if (!D68ParseHex8 (Cmd + 9, &Want) || Want != ExpectedLen) {
      D68AppendStr (ReplyBuf, &Pos, ReplyCap, "FAILbad size");
      return 0;
    }
    D68FormatDataHdr ((UINT32)Want, ReplyBuf, ReplyCap);
    return 1;
  }
  if (AsciiStrnCmp (Cmd, "getvar:", 7) == 0) {
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, "OKAY");
    return 0;
  }
  D68AppendStr (ReplyBuf, &Pos, ReplyCap, "FAILRAM md1 + log only");
  return 0;
}

STATIC EFI_STATUS
D68StageNextEvent (EFI_USB_DEVICE_PROTOCOL *Usb, EFI_EVENT Limit, UINT8 Ep, UINTN *Bytes)
{
  EFI_STATUS            S;
  UINTN                 Size;
  USB_DEVICE_EVENT      Msg;
  USB_DEVICE_EVENT_DATA Data;

  for (;;) {
    S = gBS->CheckEvent (Limit);
    if (S != EFI_NOT_READY) {
      return (S == EFI_SUCCESS) ? EFI_TIMEOUT : S;
    }
    Size = 0;
    Msg  = UsbDeviceEventNoEvent;
    ZeroMem (&Data, sizeof (Data));
    S = Usb->HandleEvent (&Msg, &Size, &Data);
    if (S == EFI_NOT_READY || Msg == UsbDeviceEventNoEvent) {
      gBS->Stall (100);
      continue;
    }
    if (EFI_ERROR (S)) {
      return S;
    }
    if ((Msg == UsbDeviceEventOemEvent) && (Data.OemData.Context != NULL)) {
      FreePool (Data.OemData.Context);
    }
    if (Msg == UsbDeviceEventDeviceStateChange) {
      if ((Ep == 0) && (Data.DeviceState == UsbDeviceStateConnected)) {
        return EFI_SUCCESS;
      }
      if ((Ep != 0) && (Data.DeviceState == UsbDeviceStateDisconnected)) {
        return EFI_NO_RESPONSE;
      }
    }
    if ((Ep != 0) &&
        (Msg == UsbDeviceEventTransferNotification) &&
        (Data.TransferOutcome.EndpointIndex == Ep))
    {
      if (Data.TransferOutcome.Status == UsbDeviceTransferStatusActive) {
        continue;
      }
      if (Data.TransferOutcome.Status != UsbDeviceTransferStatusCompleteOK) {
        return EFI_DEVICE_ERROR;
      }
      *Bytes = Data.TransferOutcome.BytesCompleted;
      return EFI_SUCCESS;
    }
  }
}

STATIC EFI_STATUS
D68StageIo (
  EFI_USB_DEVICE_PROTOCOL *Usb,
  EFI_EVENT               Limit,
  UINT8                   Ep,
  VOID                    *Buf,
  UINTN                   *Size,
  BOOLEAN                 *CanFree
  )
{
  UINTN      Done = 0;
  EFI_STATUS S;

  S = Usb->Send (Ep, *Size, Buf);
  if (EFI_ERROR (S)) {
    return S;
  }
  S = D68StageNextEvent (Usb, Limit, Ep, &Done);
  if (EFI_ERROR (S)) {
    if (EFI_ERROR (Usb->AbortXfer (Ep))) {
      *CanFree = FALSE;
    }
    return S;
  }
  if ((Done == 0) || (Done > *Size) || ((Ep == USB_EP_IN) && (Done != *Size))) {
    return EFI_BAD_BUFFER_SIZE;
  }
  *Size = Done;
  return EFI_SUCCESS;
}

STATIC EFI_STATUS
D68ReceiveLargeMd1 (
  EFI_USB_DEVICE_PROTOCOL *Usb,
  UINT8                   *Dest,
  UINT64                   Capacity,
  VOID                   (*Progress)(UINT32 DoneBlocks, UINT32 TotalBlocks, CONST CHAR16 *Tag)
  )
{
  VOID       *Buf = NULL;
  EFI_EVENT   Limit = NULL;
  BOOLEAN     CanFree = TRUE;
  EFI_STATUS  S;
  UINT32      Block = 0;
  SHA256_CTX  WholeCtx;
  UINT8       WholeHash[32];
  CHAR8       Cmd[80];
  CHAR8       Reply[65];

  if (Capacity < D68_TOTAL_BYTES) {
    return EFI_BUFFER_TOO_SMALL;
  }
  sha256_init (&WholeCtx);

  S = Usb->AllocateTransferBuffer ((UINTN)D68_CHUNK_BYTES, &Buf);
  if (EFI_ERROR (S)) {
    return S;
  }
  S = gBS->CreateEvent (EVT_TIMER, 0, NULL, NULL, &Limit);
  if (EFI_ERROR (S)) {
    (VOID)Usb->FreeTransferBuffer (Buf);
    return S;
  }
  S = gBS->SetTimer (Limit, TimerRelative, D68_STAGE_TIMEOUT_SECS * 10000000ULL);
  if (EFI_ERROR (S)) {
    (VOID)gBS->CloseEvent (Limit);
    (VOID)Usb->FreeTransferBuffer (Buf);
    return S;
  }

  {
    UINTN Unused = 0;
    S = D68StageNextEvent (Usb, Limit, 0, &Unused);
    if (EFI_ERROR (S)) {
      goto Done;
    }
  }

  while (Block < D68_CHUNK_COUNT) {
    UINT64 Want = (Block + 1U == D68_CHUNK_COUNT) ? D68_LAST_BYTES : D68_CHUNK_BYTES;
    UINTN  N = 64;
    INT32  Act;

    S = D68StageIo (Usb, Limit, USB_EP_OUT, Buf, &N, &CanFree);
    if (EFI_ERROR (S)) { goto Done; }
    if (N >= sizeof (Cmd)) { N = sizeof (Cmd) - 1; }
    CopyMem (Cmd, Buf, N);
    Cmd[N] = '\0';

    ZeroMem (Reply, sizeof (Reply));
    Act = D68ClassifyStageCmd (Cmd, Block, Want, Reply, sizeof (Reply));

    N = AsciiStrLen (Reply);
    CopyMem (Buf, Reply, N);
    S = D68StageIo (Usb, Limit, USB_EP_IN, Buf, &N, &CanFree);
    if (EFI_ERROR (S)) { goto Done; }

    if (Act == 2) {
      S = EFI_ABORTED;
      goto Done;
    }
    if (Act != 1) {
      continue;
    }

    {
      UINT64 Off = (UINT64)Block * D68_CHUNK_BYTES;
      UINT64 Got = 0;
      while (Got < Want) {
        UINTN Step = (UINTN)(Want - Got);
        S = D68StageIo (Usb, Limit, USB_EP_OUT, Buf, &Step, &CanFree);
        if (EFI_ERROR (S)) { goto Done; }
        CopyMem (Dest + Off + Got, Buf, Step);
        Got += Step;
      }

      if (!D68MatchBlock (Dest + Off, (UINTN)Want, D68Hashes[Block])) {
        CopyMem (Buf, "FAILbad hash", 12);
        N = 12;
        S = D68StageIo (Usb, Limit, USB_EP_IN, Buf, &N, &CanFree);
        if (EFI_ERROR (S)) { goto Done; }
        continue;
      }

      /* Single-pass streaming whole-volume SHA-256 directly over DRAM bytes! */
      D68Sha256UpdateFast (&WholeCtx, Dest + Off, (UINTN)Want);

      if (Block + 1U == D68_CHUNK_COUNT) {
        sha256_final (&WholeCtx, WholeHash);
        if (CompareMem (WholeHash, D68Whole, sizeof (WholeHash)) != 0) {
          CopyMem (Buf, "FAILbad whole", 13);
          N = 13;
          (VOID)D68StageIo (Usb, Limit, USB_EP_IN, Buf, &N, &CanFree);
          S = EFI_COMPROMISED_DATA;
          goto Done;
        }
      }

      Block++;
      if (Progress != NULL && (Block == 1 || Block == D68_CHUNK_COUNT || (Block % 8U) == 0U)) {
        Progress (Block, D68_CHUNK_COUNT, L"USB");
      }

      CopyMem (Buf, "OKAY", 4);
      N = 4;
      S = D68StageIo (Usb, Limit, USB_EP_IN, Buf, &N, &CanFree);
      if (EFI_ERROR (S)) { goto Done; }
    }
  }
  S = EFI_SUCCESS;

Done:
  (VOID)gBS->SetTimer (Limit, TimerCancel, 0);
  (VOID)gBS->CloseEvent (Limit);
  if (CanFree) {
    (VOID)Usb->FreeTransferBuffer (Buf);
  }
  return S;
}

/* =================== PHASE 2: CORE-0 RESIDENT IRQ-FREE LIVE XNU LOG =================== */

#define D68_XNU_LOG_HEAD (256U * 1024U)
#define D68_XNU_LOG_RING (1024U * 1024U)

STATIC VOID
D68RingAppend (D68_LIVE_SESSION *Sess, CONST UINT8 *Src, UINTN Len)
{
  if (Sess->CombinedBuf == NULL || Sess->CombinedCap == 0 || Len == 0) {
    return;
  }
  if (Len >= Sess->CombinedCap) {
    Src += Len - Sess->CombinedCap;
    Sess->CombinedLen += Len - Sess->CombinedCap;
    Len = Sess->CombinedCap;
  }
  while (Len > 0) {
    UINTN Pos = Sess->CombinedLen % Sess->CombinedCap;
    UINTN Step = Sess->CombinedCap - Pos;
    if (Step > Len) { Step = Len; }
    CopyMem (Sess->CombinedBuf + Pos, Src, Step);
    Sess->CombinedLen += Step;
    Src += Step;
    Len -= Step;
  }
}

STATIC VOID
D68SyncLiveLog (D68_LIVE_SESSION *Sess)
{
  if (Sess->Core0Log != NULL && Sess->Core0LogLen > Sess->Core0Consumed) {
    UINTN Delta = Sess->Core0LogLen - Sess->Core0Consumed;
    D68RingAppend (Sess, (CONST UINT8 *)(Sess->Core0Log + Sess->Core0Consumed), Delta);
    Sess->Core0Consumed += Delta;
  }

  if (Sess->Launch != NULL && Sess->FlushRange != NULL) {
    Sess->FlushRange ((UINT64)(UINTN)Sess->Launch, 64);
  }

  if (Sess->LoaderLogLenPa != 0 && Sess->LoaderLogPa != 0) {
    UINT32 CurLen;
    if (Sess->FlushRange != NULL) {
      Sess->FlushRange (Sess->LoaderLogLenPa, 64);
    }
    CurLen = *(volatile UINT32 *)(UINTN)Sess->LoaderLogLenPa;
    if (CurLen > Sess->XnuConsumed) {
      UINT32 Delta = CurLen - Sess->XnuConsumed;
      if (CurLen > D68_XNU_LOG_HEAD && Delta > D68_XNU_LOG_RING) {
        Sess->XnuConsumed = CurLen - D68_XNU_LOG_RING;
        Delta = D68_XNU_LOG_RING;
      }
      while (Delta > 0) {
        UINT32 SrcOff;
        UINT32 Step;
        if (Sess->XnuConsumed < D68_XNU_LOG_HEAD) {
          SrcOff = Sess->XnuConsumed;
          Step = D68_XNU_LOG_HEAD - Sess->XnuConsumed;
        } else {
          UINT32 RingPos = (Sess->XnuConsumed - D68_XNU_LOG_HEAD) % D68_XNU_LOG_RING;
          SrcOff = D68_XNU_LOG_HEAD + RingPos;
          Step = D68_XNU_LOG_RING - RingPos;
        }
        if (Step > Delta) { Step = Delta; }
        if (Sess->FlushRange != NULL) {
          UINT64 FlushPa = (Sess->LoaderLogPa + SrcOff) & ~63ULL;
          UINT64 FlushEnd = ((Sess->LoaderLogPa + SrcOff + Step) + 63ULL) & ~63ULL;
          Sess->FlushRange (FlushPa, FlushEnd - FlushPa);
        }
        D68RingAppend (Sess, (CONST UINT8 *)(UINTN)(Sess->LoaderLogPa + SrcOff), (UINTN)Step);
        Sess->XnuConsumed += Step;
        Delta -= Step;
      }
    }
  }

  if (!Sess->PanicAppended && Sess->PanicStrPa != 0 && Sess->KernelVa != 0) {
    UINT64 Ptr;
    if (Sess->FlushRange != NULL) {
      Sess->FlushRange (Sess->PanicStrPa, 64);
    }
    Ptr = *(volatile UINT64 *)(UINTN)Sess->PanicStrPa;
    if (Ptr >= Sess->KernelVa && Ptr < Sess->KernelVa + Sess->KernelSize) {
      UINT64 MsgPa = Sess->KernelPa + (Ptr - Sess->KernelVa);
      CHAR8  Hdr[320];
      UINTN  HL = 0;
      UINTN  I;
      if (Sess->FlushRange != NULL) {
        Sess->FlushRange (MsgPa, 256);
      }
      D68AppendStr (Hdr, &HL, sizeof (Hdr), "\n*** XNU PANIC: ");
      for (I = 0; I < 240 && HL + 2 < sizeof (Hdr); ++I) {
        CHAR8 C = ((CONST CHAR8 *)(UINTN)MsgPa)[I];
        if (C == '\0') { break; }
        Hdr[HL++] = (C >= 0x20 && C < 0x7f) ? C : ' ';
      }
      D68AppendStr (Hdr, &HL, sizeof (Hdr), " ***\n");
      D68RingAppend (Sess, (CONST UINT8 *)Hdr, HL);
      Sess->PanicAppended = TRUE;
    }
  }
}

STATIC INT32
D68HandleLiveCmd (
  CONST CHAR8      *Cmd,
  D68_LIVE_SESSION *Sess,
  CHAR8            *ReplyBuf,
  UINTN             ReplyCap
  )
{
  UINTN Pos = 0;

  if (AsciiStrCmp (Cmd, "getvar:product") == 0) {
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, "OKAYlafa-d68");
    return 0;
  }
  if (AsciiStrCmp (Cmd, "getvar:d68-phase") == 0) {
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, "OKAYlive");
    return 0;
  }
  if (AsciiStrCmp (Cmd, "getvar:d68-status") == 0) {
    D68SyncLiveLog (Sess);
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, "OKAYst=");
    D68AppendHex (ReplyBuf, &Pos, ReplyCap, Sess->Launch ? Sess->Launch->Stage : 0, 1);
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, " c1=");
    D68AppendHex (ReplyBuf, &Pos, ReplyCap, Sess->TargetMpidr, 1);
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, " xnu=");
    D68AppendDec (ReplyBuf, &Pos, ReplyCap, (UINT64)Sess->XnuConsumed);
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, " len=");
    D68AppendDec (ReplyBuf, &Pos, ReplyCap, (UINT64)Sess->CombinedLen);
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, " p=");
    D68AppendDec (ReplyBuf, &Pos, ReplyCap, Sess->PanicAppended ? 1ULL : 0ULL);
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, " err=");
    D68AppendDec (ReplyBuf, &Pos, ReplyCap, (UINT64)Sess->UsbRecoveries);
    if (Sess->Launch && Sess->Launch->Stage == 0xDEAD) {
      D68AppendStr (ReplyBuf, &Pos, ReplyCap, " esr=");
      D68AppendHex (ReplyBuf, &Pos, ReplyCap, Sess->Launch->FaultEsr, 8);
    }
    return 0;
  }
  if (AsciiStrCmp (Cmd, "oem d68-stage") == 0 ||
      AsciiStrCmp (Cmd, "oem:d68-stage") == 0 ||
      AsciiStrnCmp (Cmd, "oem d68-stage ", 14) == 0 ||
      AsciiStrnCmp (Cmd, "oem:d68-stage ", 14) == 0)
  {
    UINTN Off = 0;
    if (Cmd[13] == ' ') {
      if (!D68ParseDec (Cmd + 14, &Off)) {
        D68AppendStr (ReplyBuf, &Pos, ReplyCap, "FAILbad offset");
        return 0;
      }
    }
    D68SyncLiveLog (Sess);
    if (Off > Sess->CombinedLen) {
      Off = Sess->CombinedLen;
    }
    if (Sess->CombinedCap > 0 && (Sess->CombinedLen - Off) > Sess->CombinedCap) {
      Off = Sess->CombinedLen - Sess->CombinedCap;
    }
    Sess->StagedOff = Off;
    Sess->StagedLen = Sess->CombinedLen - Off;
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, "OKAY");
    D68AppendDec (ReplyBuf, &Pos, ReplyCap, (UINT64)Sess->CombinedLen);
    return 0;
  }
  if (AsciiStrCmp (Cmd, "upload") == 0) {
    return 1;
  }
  if (AsciiStrCmp (Cmd, "oem d68-exit") == 0 || AsciiStrCmp (Cmd, "oem:d68-exit") == 0) {
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, "OKAYexiting");
    return 2;
  }
  if (AsciiStrnCmp (Cmd, "getvar:", 7) == 0) {
    D68AppendStr (ReplyBuf, &Pos, ReplyCap, "OKAY");
    return 0;
  }
  D68AppendStr (ReplyBuf, &Pos, ReplyCap, "FAILRAM md1 + log only");
  return 0;
}

/* Pure IRQ-free USB polling (safe when Core 0 has daifset #0xf & ICC_IGRPEN1_EL1=0!).
 * Matches ios-hyper/src/usb.c: optional timeout on TX so a stalled host never deadlocks Core 0. */
STATIC EFI_STATUS
D68LiveNextEvent (
  EFI_USB_DEVICE_PROTOCOL *Usb,
  UINT8                    Ep,
  UINTN                   *Bytes,
  D68_LIVE_SESSION        *Sess,
  UINT64                   TimeoutSecs
  )
{
  EFI_STATUS            S;
  UINTN                 Size;
  USB_DEVICE_EVENT      Msg;
  USB_DEVICE_EVENT_DATA Data;
  UINT64                StartVct = 0;
  UINT64                TimeoutTicks = 0;

  if (TimeoutSecs != 0 && Sess != NULL && Sess->ReadCntVct != NULL && Sess->ReadCntFrq != NULL) {
    UINT64 Frq = Sess->ReadCntFrq ();
    if (Frq > 0) {
      StartVct = Sess->ReadCntVct ();
      TimeoutTicks = TimeoutSecs * Frq;
    }
  }

  for (;;) {
    Size = 0;
    Msg  = UsbDeviceEventNoEvent;
    ZeroMem (&Data, sizeof (Data));
    S = Usb->HandleEvent (&Msg, &Size, &Data);
    if (S == EFI_NOT_READY || Msg == UsbDeviceEventNoEvent) {
      if (TimeoutTicks != 0 && (Sess->ReadCntVct () - StartVct) >= TimeoutTicks) {
        return EFI_TIMEOUT;
      }
      /* Spin briefly without calling gBS->Stall (avoiding timer IRQ assumptions). */
      for (volatile UINT32 Spin = 0; Spin < 2000; ++Spin) {}
      continue;
    }
    if (EFI_ERROR (S)) {
      return S;
    }
    if (Msg == UsbDeviceEventDeviceStateChange) {
      if ((Ep == 0) && (Data.DeviceState == UsbDeviceStateConnected)) {
        return EFI_SUCCESS;
      }
      if (Ep != 0) {
        /* Any cable disconnect / bus reset / suspend -> recover cleanly without stopping USB! */
        return EFI_NO_RESPONSE;
      }
    }
    if ((Ep != 0) &&
        (Msg == UsbDeviceEventTransferNotification) &&
        (Data.TransferOutcome.EndpointIndex == Ep))
    {
      if (Data.TransferOutcome.Status == UsbDeviceTransferStatusActive) {
        continue;
      }
      if (Data.TransferOutcome.Status != UsbDeviceTransferStatusCompleteOK) {
        return EFI_DEVICE_ERROR;
      }
      *Bytes = Data.TransferOutcome.BytesCompleted;
      return EFI_SUCCESS;
    }
  }
}

STATIC EFI_STATUS
D68LiveIo (
  EFI_USB_DEVICE_PROTOCOL *Usb,
  UINT8                    Ep,
  VOID                    *Buf,
  UINTN                   *Size,
  D68_LIVE_SESSION        *Sess,
  UINT64                   TimeoutSecs
  )
{
  UINTN      Done = 0;
  EFI_STATUS S;

  S = Usb->Send (Ep, *Size, Buf);
  if (EFI_ERROR (S)) {
    return S;
  }
  S = D68LiveNextEvent (Usb, Ep, &Done, Sess, TimeoutSecs);
  if (EFI_ERROR (S)) {
    (VOID)Usb->AbortXfer (Ep);
    return S;
  }
  if ((Done == 0 && *Size != 0) || (Done > *Size) || ((Ep == USB_EP_IN) && (Done != *Size))) {
    return EFI_BAD_BUFFER_SIZE;
  }
  *Size = Done;
  return EFI_SUCCESS;
}

/* Pre-allocated separate RX and TX DMA buffers (matching ios-hyper/src/usb.c) so Phase 2 does
 * ZERO heap allocs and NEVER calls Usb->Stop() on transient USB errors/resets/suspends! */
STATIC EFI_STATUS
D68ServeLiveLog (
  EFI_USB_DEVICE_PROTOCOL *Usb,
  VOID                    *LiveRxBuf,
  VOID                    *LiveTxBuf,
  D68_LIVE_SESSION        *Sess
  )
{
  EFI_STATUS S;
  UINTN      N;
  CHAR8      Cmd[80];
  CHAR8      Reply[65];

  for (;;) {
    INT32 Action;
    N = 64;
    S = D68LiveIo (Usb, USB_EP_OUT, LiveRxBuf, &N, Sess, 0);
    if (EFI_ERROR (S)) {
      if (Sess != NULL) { Sess->UsbRecoveries++; }
      (VOID)Usb->AbortXfer (USB_EP_OUT);
      (VOID)Usb->AbortXfer (USB_EP_IN);
      if (S == EFI_NO_RESPONSE) {
        /* Drain/wait briefly for host reconnect if cable/bus reset occurred. */
        UINTN Unused = 0;
        (VOID)D68LiveNextEvent (Usb, 0, &Unused, Sess, 3);
      } else {
        for (volatile UINT32 Spin = 0; Spin < 50000; ++Spin) {}
      }
      continue;
    }
    if (N >= sizeof (Cmd)) { N = sizeof (Cmd) - 1; }
    CopyMem (Cmd, LiveRxBuf, N);
    Cmd[N] = '\0';

    ZeroMem (Reply, sizeof (Reply));
    Action = D68HandleLiveCmd (Cmd, Sess, Reply, sizeof (Reply));

    if (Action == 1) {
      UINTN Sent = 0;
      UINTN Total = Sess->StagedLen;
      D68FormatDataHdr ((UINT32)Total, Reply, sizeof (Reply));
      N = AsciiStrLen (Reply);
      CopyMem (LiveTxBuf, Reply, N);
      S = D68LiveIo (Usb, USB_EP_IN, LiveTxBuf, &N, Sess, 5);
      if (EFI_ERROR (S)) {
        if (Sess != NULL) { Sess->UsbRecoveries++; }
        (VOID)Usb->AbortXfer (USB_EP_IN);
        continue;
      }
      while (Sent < Total) {
        UINTN Step = Total - Sent;
        if (Step > D68_LIVE_USB_CHUNK) { Step = D68_LIVE_USB_CHUNK; }
        {
          UINTN Pos = (Sess->StagedOff + Sent) % Sess->CombinedCap;
          UINTN First = Sess->CombinedCap - Pos;
          if (First >= Step) {
            CopyMem (LiveTxBuf, Sess->CombinedBuf + Pos, Step);
          } else {
            CopyMem (LiveTxBuf, Sess->CombinedBuf + Pos, First);
            CopyMem ((UINT8 *)LiveTxBuf + First, Sess->CombinedBuf, Step - First);
          }
        }
        N = Step;
        S = D68LiveIo (Usb, USB_EP_IN, LiveTxBuf, &N, Sess, 5);
        if (EFI_ERROR (S)) { break; }
        Sent += Step;
      }
      if (EFI_ERROR (S)) {
        if (Sess != NULL) { Sess->UsbRecoveries++; }
        (VOID)Usb->AbortXfer (USB_EP_IN);
        continue;
      }
      CopyMem (LiveTxBuf, "OKAY", 4);
      N = 4;
      S = D68LiveIo (Usb, USB_EP_IN, LiveTxBuf, &N, Sess, 5);
      if (EFI_ERROR (S)) {
        if (Sess != NULL) { Sess->UsbRecoveries++; }
        (VOID)Usb->AbortXfer (USB_EP_IN);
      }
      continue;
    }

    N = AsciiStrLen (Reply);
    if (N > 64) { N = 64; }
    CopyMem (LiveTxBuf, Reply, N);
    S = D68LiveIo (Usb, USB_EP_IN, LiveTxBuf, &N, Sess, 5);
    if (EFI_ERROR (S)) {
      if (Sess != NULL) { Sess->UsbRecoveries++; }
      (VOID)Usb->AbortXfer (USB_EP_IN);
      continue;
    }
    if (Action == 2) {
      return EFI_SUCCESS;
    }
  }
}
