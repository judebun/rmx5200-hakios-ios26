// SPDX-License-Identifier: BSD-2-Clause-Patent
// D68 PSCI helpers, Core 0 IRQ mask, Oryon Prime XNU launcher, and ARMv8 hardware SHA-256.
#include <AsmMacroLib.h>

ASM_FUNC(D68ReadMpidr)
  mrs x0, mpidr_el1
  ret

ASM_FUNC(D68ReadCntFrq)
  mrs x0, cntfrq_el0
  ret

ASM_FUNC(D68ReadCntVct)
  mrs x0, cntvct_el0
  ret

// INT64 D68PsciCall (UINT64 Fn, UINT64 A1, UINT64 A2, UINT64 A3, UINT64 UseHvc)
ASM_FUNC(D68PsciCall)
  cbnz x4, 1f
  smc #0
  ret
1:
  hvc #0
  ret

// Mask Core 0 IRQs and disable GICv3 Group 1 on Core 0 before XNU starts on Core 0x10100.
ASM_FUNC(D68MaskCore0Irqs)
  msr daifset, #0xf
  msr s3_0_c12_c12_7, xzr       // ICC_IGRPEN1_EL1 = 0
  isb
  ret

// D68_LAUNCH_CTX offsets (all UINT64):
//   0x00 EntryPa
//   0x08 ArgsPa
//   0x10 Stage      (0 -> 1 arrived -> 0xDEAD early fault)
//   0x18 FaultEsr
//   0x20 FaultElr
//   0x28 FaultFar
//   0x30 PsciByHvc

  .balign 64
ASM_FUNC(D68LaunchXnuEntry)
  // x0 = PA of D68_LAUNCH_CTX; MMU and caches are off.
  mov x19, x0
  msr daifset, #0xf
  ic iallu
  tlbi vmalle1
  dsb nsh
  isb

  adr x9, D68LaunchVectors
  msr vbar_el1, x9
  isb

  // Allow FP/SIMD and ensure MMU/caches are off (matches DarwinEnter / HakiOS other_cpu_entry).
  movz x9, #0x30, lsl #16
  msr cpacr_el1, x9
  mrs x9, sctlr_el1
  bic x9, x9, #0x1
  bic x9, x9, #0x4
  bic x9, x9, #0x1000
  msr sctlr_el1, x9
  isb

  // Mark arrival on target core before handing off to XNU __start.
  mov x9, #1
  str x9, [x19, #0x10]
  dsb sy

  ldr x9, [x19, #0x00]          // x9 = Kernel Entry PA
  ldr x0, [x19, #0x08]          // x0 = boot_args PA
  br x9

D68LaunchFault:
  mrs x9, esr_el1
  str x9, [x19, #0x18]
  mrs x9, elr_el1
  str x9, [x19, #0x20]
  mrs x9, far_el1
  str x9, [x19, #0x28]
  movz x9, #0xDEAD
  str x9, [x19, #0x10]
  dsb sy
  sev
  ldr x9, [x19, #0x30]
  movz x0, #0x0002              // PSCI_CPU_OFF
  movk x0, #0x8400, lsl #16
  cbnz x9, 2f
  smc #0
1:
  wfi
  b 1b
2:
  hvc #0
  b 1b

  .balign 0x800
D68LaunchVectors:
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
  b D68LaunchFault
  .balign 0x80
ASM_FUNC(D68LaunchXnuEntryEnd)
  ret

// VOID D68Sha256BlocksArmv8 (UINT32 State[8], CONST UINT8 *Data, UINTN Blocks, CONST UINT32 *K)
// Hardware ARMv8-Crypto SHA-256 block compression.
// Only uses caller-saved v0..v7 and v16..v23 (preserves callee-saved v8..v15!).
.arch armv8-a+crypto
ASM_FUNC(D68Sha256BlocksArmv8)
  cbz x2, .Lsha_done
  ld1 {v0.4s, v1.4s}, [x0]      // v0 = {a,b,c,d}, v1 = {e,f,g,h}

.Lsha_blk:
  ld1 {v16.16b, v17.16b, v18.16b, v19.16b}, [x1], #64
  rev32 v16.16b, v16.16b
  rev32 v17.16b, v17.16b
  rev32 v18.16b, v18.16b
  rev32 v19.16b, v19.16b

  mov v2.16b, v0.16b            // save initial state
  mov v3.16b, v1.16b
  mov x4, x3                    // x4 = K pointer

  // Rounds 0..3
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v16.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s
  sha256su0 v16.4s, v17.4s
  sha256su1 v16.4s, v18.4s, v19.4s

  // Rounds 4..7
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v17.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s
  sha256su0 v17.4s, v18.4s
  sha256su1 v17.4s, v19.4s, v16.4s

  // Rounds 8..11
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v18.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s
  sha256su0 v18.4s, v19.4s
  sha256su1 v18.4s, v16.4s, v17.4s

  // Rounds 12..15
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v19.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s
  sha256su0 v19.4s, v16.4s
  sha256su1 v19.4s, v17.4s, v18.4s

  // Rounds 16..19
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v16.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s
  sha256su0 v16.4s, v17.4s
  sha256su1 v16.4s, v18.4s, v19.4s

  // Rounds 20..23
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v17.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s
  sha256su0 v17.4s, v18.4s
  sha256su1 v17.4s, v19.4s, v16.4s

  // Rounds 24..27
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v18.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s
  sha256su0 v18.4s, v19.4s
  sha256su1 v18.4s, v16.4s, v17.4s

  // Rounds 28..31
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v19.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s
  sha256su0 v19.4s, v16.4s
  sha256su1 v19.4s, v17.4s, v18.4s

  // Rounds 32..35
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v16.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s
  sha256su0 v16.4s, v17.4s
  sha256su1 v16.4s, v18.4s, v19.4s

  // Rounds 36..39
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v17.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s
  sha256su0 v17.4s, v18.4s
  sha256su1 v17.4s, v19.4s, v16.4s

  // Rounds 40..43
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v18.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s
  sha256su0 v18.4s, v19.4s
  sha256su1 v18.4s, v16.4s, v17.4s

  // Rounds 44..47
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v19.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s
  sha256su0 v19.4s, v16.4s
  sha256su1 v19.4s, v17.4s, v18.4s

  // Rounds 48..51
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v16.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s

  // Rounds 52..55
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v17.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s

  // Rounds 56..59
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v18.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s

  // Rounds 60..63
  ld1 {v20.4s}, [x4], #16
  add v20.4s, v20.4s, v19.4s
  mov v4.16b, v0.16b
  sha256h q0, q1, v20.4s
  sha256h2 q1, q4, v20.4s

  add v0.4s, v0.4s, v2.4s
  add v1.4s, v1.4s, v3.4s

  subs x2, x2, #1
  b.ne .Lsha_blk

  st1 {v0.4s, v1.4s}, [x0]
.Lsha_done:
  ret
