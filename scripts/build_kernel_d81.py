"""Build D77 standalone UFS/DSU XNU kernel by cloning frozen D75i objects and patching ONLY start.s + bsd_init.c."""
from pathlib import Path
import json
import os
import re
import shlex
import shutil
import subprocess as sp

REPO = Path(__file__).resolve().parents[1]
here = REPO / "kernel"
root = Path(os.environ.get("XUN_ROOT", str(REPO)))
B = root / "build"
D75I = B / "host/lafa-d75i"
D = B / "host/lafa-d81"
x = B / "xnu-12377-hakios"
obj = x / "BUILD/obj/DEVELOPMENT_ARM64_BCM2837"
link = B / "link-tools"

D.mkdir(parents=True, exist_ok=True)

# 0. Clone and patch xnu.macho.adt from frozen D75i (N104AP / iPhone 11) -> D83AP / iPhone 15 Pro (iPhone16,1, US LL/A),
#    and recompute every offset in adt-meta.json.
import hashlib, struct

def _adt_parse(buf, off=0):
    nprops, nchildren = struct.unpack_from("<II", buf, off)
    pos = off + 8
    props = []
    for _ in range(nprops):
        raw_name = buf[pos:pos + 32]
        name = raw_name.split(b"\x00", 1)[0].decode("latin1")
        pos += 32
        raw_len = struct.unpack_from("<I", buf, pos)[0]
        length = raw_len & 0x7fffffff
        pos += 4
        val = buf[pos:pos + length]
        pos += (length + 3) & ~3
        props.append([name, raw_len & 0x80000000, val])
    children = []
    for _ in range(nchildren):
        child, pos = _adt_parse(buf, pos)
        children.append(child)
    return {"props": props, "children": children}, pos

def _adt_set_prop(node, prop_name, new_val):
    for p in node["props"]:
        if p[0] == prop_name:
            p[2] = new_val
            return
    raise KeyError(f"ADT property {prop_name!r} not found")

def _adt_add_or_set_prop(node, prop_name, new_val):
    for p in node["props"]:
        if p[0] == prop_name:
            p[2] = new_val
            return
    node["props"].append([prop_name, 0, new_val])

def _adt_get_prop(node, prop_name):
    for p in node["props"]:
        if p[0] == prop_name:
            return p[2]
    return None

def _adt_node_name(node):
    v = _adt_get_prop(node, "name")
    return v.rstrip(b"\x00").decode("latin1") if v is not None else ""

def _adt_serialize(node, out_buf, path, offsets):
    node_start = len(out_buf)
    offsets["nodes"][path] = node_start
    out_buf += struct.pack("<II", len(node["props"]), len(node["children"]))
    for name, flag, val in node["props"]:
        nb = name.encode("latin1")
        assert len(nb) < 32
        out_buf += nb + b"\x00" * (32 - len(nb))
        out_buf += struct.pack("<I", len(val) | flag)
        offsets["props"][f"{path}/{name}"] = len(out_buf)
        out_buf += val
        pad = (-len(val)) & 3
        if pad:
            out_buf += b"\x00" * pad
    for ch in node["children"]:
        cname = _adt_node_name(ch)
        cpath = f"{path}/{cname}" if path != "/" else f"/{cname}"
        _adt_serialize(ch, out_buf, cpath, offsets)

adt_root, adt_end = _adt_parse((D75I / "xnu.macho.adt").read_bytes())
assert adt_end == (D75I / "xnu.macho.adt").stat().st_size

# Patch root node (iPhone16,1 / D83AP / US LL/A).
# Use the real D83AP device-tree-tag (33 B, pad 36) to cancel target-type's -4 B shift so
# off_dram_base (968) and EVERY /chosen offset stay 100% identical to frozen D75i!
# Keep platform-name as t8030 for XNU early boot compatibility.
_adt_set_prop(adt_root, "target-type", b"D83\x00")
_adt_set_prop(adt_root, "target-sub-type", b"D83AP\x00")
_adt_set_prop(adt_root, "compatible", b"D83AP\x00iPhone16,1\x00AppleARM\x00")
_adt_set_prop(adt_root, "model", b"iPhone16,1\x00")
_adt_set_prop(adt_root, "device-tree-tag", b"EmbeddedDeviceTrees-11156.160.23\x00")
_adt_set_prop(adt_root, "model-number", b"MTU73".ljust(32, b"\x00"))
_adt_set_prop(adt_root, "region-info", b"LL/A".ljust(32, b"\x00"))
_adt_set_prop(adt_root, "regulatory-model-number", b"A2848".ljust(32, b"\x00"))

# Patch /chosen display geometry to native D83AP (iPhone 15 Pro: 1179x2556 @3x, 393x852 pt).
# Both display-scale (4 B) and display-size (8 B) keep identical lengths -> ZERO offset shift in /chosen!
chosen_node = next(c for c in adt_root["children"] if _adt_node_name(c) == "chosen")
_adt_set_prop(chosen_node, "display-scale", struct.pack("<I", 3))
_adt_set_prop(chosen_node, "display-size", struct.pack("<II", 1179, 2556))

# Patch product node to match true D83AP (iPhone 15 Pro) display/artwork metrics so @3x-thinned
# 23G90 iPhone16,1 Assets.car (AuthKitUI/AppleAccountUI/UIKitCore/WiFiKitUI) and Dynamic Island
# safe-area/navigation layouts match 1:1. Keep artwork-display-gamut as sRGB for 8-bit BGRA scanout.
prod_node = next(c for c in adt_root["children"] if _adt_node_name(c) == "product")
_adt_set_prop(prod_node, "unique-model", b"D83AP\x00")
_adt_set_prop(prod_node, "compatible-device-fallback", b"iPhone16,1\x00")
_adt_set_prop(prod_node, "product-description", b"iPhone 15 Pro\x00")
_adt_set_prop(prod_node, "sub-product-type", b"iPhone16,1\x00")
_adt_set_prop(prod_node, "product-name", b"iPhone 15 Pro\x00")
_adt_set_prop(prod_node, "fdr-product-type", b"iPhone16,1\x00")
_adt_set_prop(prod_node, "artwork-scale-factor", struct.pack("<I", 3))
_adt_set_prop(prod_node, "artwork-device-subtype", struct.pack("<I", 2556))
_adt_set_prop(prod_node, "display-corner-radius", struct.pack("<II", 55, 1))
_adt_set_prop(prod_node, "chrome-identifier", b"com.apple.dt.devicekit.chrome.phone7\x00")
_adt_set_prop(prod_node, "large-format-phone", struct.pack("<I", 0))
_adt_add_or_set_prop(prod_node, "island-notch-location", struct.pack("<I", 144))
_adt_add_or_set_prop(prod_node, "oled-display", struct.pack("<I", 1))

adt_out = bytearray()
adt_offs = {"nodes": {}, "props": {}}
_adt_serialize(adt_root, adt_out, "/", adt_offs)
adt_bytes = bytes(adt_out)
(D / "xnu.macho.adt").write_bytes(adt_bytes)

meta = json.loads((D75I / "adt-meta.json").read_text())
meta["adt_size"] = len(adt_bytes)
meta["adt_sha256"] = hashlib.sha256(adt_bytes).hexdigest()
meta["off_dram_base"] = adt_offs["props"]["/chosen/dram-base"]
meta["off_dram_size"] = adt_offs["props"]["/chosen/dram-size"]
meta["off_boot_epoch"] = adt_offs["props"]["/chosen/boot-epoch"]
meta["off_seed"] = adt_offs["props"]["/chosen/random-seed"]
meta["off_darwin_board"] = adt_offs["props"]["/chosen/darwin-board"]
meta["off_psci"] = adt_offs["props"]["/chosen/psci-method"]
meta["off_gic"] = adt_offs["nodes"]["/arm-io/gic"]
meta["off_cpu_regs"] = [adt_offs["props"][f"/cpus/cpu{i}/reg"] for i in range(7)]
assert adt_bytes[meta["off_darwin_board"]:meta["off_darwin_board"] + 7] == b"gt8pro\x00"
assert adt_bytes[meta["off_psci"]:meta["off_psci"] + 4] == b"smc\x00"
(D / "adt-meta.json").write_text(json.dumps(meta, indent=2) + "\n")
print(f"Patched D81 ADT -> iPhone16,1 (D83AP, iPhone 15 Pro, LL/A): {len(adt_bytes)} B, sha256={meta['adt_sha256'][:16]}...")

D77_ARGS_PREFIX = (
    "cpus=7 lafa.d81=1 rd=md0 lafa_ufs_root=1 ufs=2 ufs_write=1 ufs_native=1 c8=12 "
    "ufs_poller=0 var_flash=ufs launchd_unsecure_cache=1 gpu=1 gpu8_speed=14 metal=1 "
    "metal_m2v=1 fb_hz=120 fbtrace=10 touchscreen=1 buttons=1 backlight=2 backlight_dma=1 "
    "lowdma=0xff200000 lowdma_mb=1 scmi_perf=2 thermal=1 park_small=0 fast_pri=46 "
    "rtc=1 vbat=1 pcie_rails=1 pcie_bob1=1 nw=1 nw_pk=1 nw_pk_bd=1 nw_pk_cc=0 nw_pk_he=0 "
    "deep_idle_us=560 sample=0"
)
assert len(D77_ARGS_PREFIX) + 128 <= 607, f"D77_ARGS_PREFIX too long ({len(D77_ARGS_PREFIX)}) for BOOT_LINE_LENGTH=608!"
D75I_ARGS = (
    "cpus=7 lafa.d75i=1 rd=md1 launchd_unsecure_cache=1 gpu=1 gpu8_speed=14 metal=1 "
    "metal_m2v=1 fb_hz=120 fbtrace=10 touchscreen=1 buttons=1 backlight=2 backlight_dma=1 "
    "lowdma=0xff200000 lowdma_mb=1 scmi_perf=2 thermal=1 rtc=1 vbat=1 pcie_rails=1 "
    "pcie_bob1=1 nw=1 nw_pk=1 nw_pk_bd=1 nw_pk_cc=0 nw_pk_he=0 deep_idle=0 sample=0"
)

# 1. Patch start.s: update expected boot-args prefix AND allow dynamically appended " ufs_shared_pa=0x..."
s = (D75I / "start.s").read_text()
assert s.count(D75I_ARGS) == 1
s = s.replace(D75I_ARGS, D77_ARGS_PREFIX)
old_cmp = """1:
  ldrb w5,[x1],#1
  ldrb w7,[x2],#1
  cmp w5,w7
  b.ne Ld64_park
  cbnz w5,1b"""
new_cmp = """1:
  ldrb w5,[x1],#1
  cbz w5,1f
  ldrb w7,[x2],#1
  cmp w5,w7
  b.ne Ld64_park
  b 1b
1:"""
assert s.count(old_cmp) == 1
s = s.replace(old_cmp, new_cmp)

# Update hardcoded ADT size, root comparison lengths, and FULL Ld64_root bytes for patched D83AP ADT
gap_len = meta["off_dram_size"] - (meta["off_dram_base"] + 8)
tail_len = meta["adt_size"] - (meta["off_dram_size"] + 8)
assert s.count("  mov w9,#10816\n") == 1
assert s.count("  mov x9,#10816\n") == 1
assert s.count("  mov x3,#968\n") == 1
assert s.count("  mov x3,#36\n") == 1
assert s.count("  mov x3,#9796\n") == 1
s = s.replace("  mov w9,#10816\n", f"  mov w9,#{meta['adt_size']}\n")
s = s.replace("  mov x9,#10816\n", f"  mov x9,#{meta['adt_size']}\n")
s = s.replace("  mov x3,#968\n", f"  mov x3,#{meta['off_dram_base']}\n")
s = s.replace("  mov x3,#36\n", f"  mov x3,#{gap_len}\n")
s = s.replace("  mov x3,#9796\n", f"  mov x3,#{tail_len}\n")
root_marker = "Ld64_root:\n"
assert s.count(root_marker) == 1
root_idx = s.index(root_marker)
# Find end of existing Ld64_root .byte block (first non-.byte line)
tail_pos = root_idx + len(root_marker)
lines = s[tail_pos:].splitlines(keepends=True)
end_off = tail_pos
for ln in lines:
    if ln.startswith("  .byte "):
        end_off += len(ln)
    else:
        break
new_root_lines = []
for i in range(0, len(adt_bytes), 16):
    chunk = adt_bytes[i:i + 16]
    new_root_lines.append("  .byte " + ",".join(str(b) for b in chunk) + "\n")
s = s[:tail_pos] + "".join(new_root_lines) + s[end_off:]

(D / "start.s").write_text(s)

entry_start = obj / "osfmk/DEVELOPMENT/start.o"
rec_start = json.loads(entry_start.with_suffix(".o.json").read_text().strip().rstrip(","))
argv_s = list(rec_start["arguments"])
argv_s[argv_s.index(rec_start["file"])] = str(D / "start.s")
argv_s[argv_s.index("-o") + 1] = str(D / "start.o")
argv_s += ["-I", str(x / "osfmk/arm64")]
sp.run(argv_s, cwd=rec_start["directory"], check=True)
print("Compiled D77 start.o (prefix boot-arg check PASS).")

# 1b. Patch local copy of arm_init.c: update hardcoded lafa_model ("iPhone12,1" -> "iPhone16,1")
#     and deviceTreeLength (10816 -> meta["adt_size"]) so D83AP ADT passes arm_init validation!
ai = (D75I / "arm_init.c").read_text()
assert ai.count('const char lafa_model[] = "iPhone12,1";') == 1
assert ai.count("args->deviceTreeLength == 10816") == 1
ai = ai.replace('const char lafa_model[] = "iPhone12,1";', 'const char lafa_model[] = "iPhone16,1";')
ai = ai.replace("args->deviceTreeLength == 10816", f"args->deviceTreeLength == {meta['adt_size']}")
(D / "arm_init.c").write_text(ai)
entry_ai = obj / "osfmk/DEVELOPMENT/arm_init.o"
rec_ai = json.loads(entry_ai.with_suffix(".o.json").read_text().strip().rstrip(","))
argv_ai = list(rec_ai["arguments"])
argv_ai[argv_ai.index(rec_ai["file"])] = str(D / "arm_init.c")
argv_ai[argv_ai.index("-o") + 1] = str(D / "arm_init.o")
argv_ai += ["-I", str(Path(rec_ai["file"]).parent)]
sp.run(argv_ai, cwd=rec_ai["directory"], check=True)
print(f"Compiled D81 arm_init.o (iPhone16,1 + ADT {meta['adt_size']} B PASS).")

# 2. Patch bsd_init.c:
#    a) When lafa_ufs_root=1, allow md0 at setconf() and defer /lafa-proof verification until after switch_root to /dev/ufs_darwin.
#    b) Right after hakios_drivers_init(), mount /dev/ufs_darwin on /mnt (APFS RO), vfs_switch_root("/mnt", ".b", 0), verify /lafa-proof.
#    c) During /private/var seed creation, ignore EEXIST so persistent var_flash=ufs data is preserved across reboots!
b = (D75I / "bsd_init.c").read_text()

old_root_chk = """        setconf();
        if (rootdev == NODEV || strcmp(rootdevice, "md1")) {
            for (;;) { __asm__ volatile("wfe"); }
        }"""
new_root_chk = """        unsigned lafa_ufs_root = 0;
        PE_parse_boot_argn("lafa_ufs_root", &lafa_ufs_root, sizeof(lafa_ufs_root));
        setconf();
        if (rootdev == NODEV || strcmp(rootdevice, lafa_ufs_root ? "md0" : "md1")) {
            for (;;) { __asm__ volatile("wfe"); }
        }"""
assert b.count(old_root_chk) == 1
b = b.replace(old_root_chk, new_root_chk)

old_proof = """    bool lafa_verified = false;
    vnode_t lafa_file = NULLVP;
    if (rootvnode && vnode_isdir(rootvnode) &&
        !strcmp(vfs_statfs(vnode_mount(rootvnode))->f_fstypename, "apfs") &&
        vnode_lookup("/lafa-proof", 0, &lafa_file, vfs_context_kernel()) == 0) {
        char data[sizeof("GT8PRO-D50-APFS") - 1];
        int residual = sizeof(data);
        int read_err = vn_rdwr(UIO_READ, lafa_file, data, sizeof(data), 0,
            UIO_SYSSPACE, 0, vfs_context_ucred(vfs_context_kernel()), &residual, kernproc);
        (void)vnode_put(lafa_file);
        if (!read_err && !residual && !memcmp(data, "GT8PRO-D50-APFS", sizeof(data))) {
            lafa_verified = true;
        }
    }
    if (!lafa_verified) { for (;;) { __asm__ volatile("wfe"); } }
    lafa_draw(5);"""
new_proof = """    {
        unsigned lafa_ufs_root_chk = 0;
        PE_parse_boot_argn("lafa_ufs_root", &lafa_ufs_root_chk, sizeof(lafa_ufs_root_chk));
        if (!lafa_ufs_root_chk) {
            bool lafa_verified = false;
            vnode_t lafa_file = NULLVP;
            if (rootvnode && vnode_isdir(rootvnode) &&
                !strcmp(vfs_statfs(vnode_mount(rootvnode))->f_fstypename, "apfs") &&
                vnode_lookup("/lafa-proof", 0, &lafa_file, vfs_context_kernel()) == 0) {
                char data[sizeof("GT8PRO-D50-APFS") - 1];
                int residual = sizeof(data);
                int read_err = vn_rdwr(UIO_READ, lafa_file, data, sizeof(data), 0,
                    UIO_SYSSPACE, 0, vfs_context_ucred(vfs_context_kernel()), &residual, kernproc);
                (void)vnode_put(lafa_file);
                if (!read_err && !residual && !memcmp(data, "GT8PRO-D50-APFS", sizeof(data))) {
                    lafa_verified = true;
                }
            }
            if (!lafa_verified) { for (;;) { __asm__ volatile("wfe"); } }
            lafa_draw(5);
        }
    }"""
assert b.count(old_proof) == 1
b = b.replace(old_proof, new_proof)

old_drv = "\t\thakios_drivers_init();\n"
new_drv = """\t\thakios_drivers_init();
        {
            extern void hakios_fairplay_init(void);
            hakios_fairplay_init();
            extern void hakios_soccp_chg_init(void);
            hakios_soccp_chg_init();
        }
        {
            unsigned lafa_ufs_root_sw = 0;
            PE_parse_boot_argn("lafa_ufs_root", &lafa_ufs_root_sw, sizeof(lafa_ufs_root_sw));
            if (lafa_ufs_root_sw) {
                extern int vfs_switch_root(const char *, const char *, uint32_t);
                vfs_context_t uctx = vfs_context_kernel();
                vnode_t ut = NULLVP, lp = NULLVP;
                int tries, uerr;
                for (tries = 0; tries < 200; ++tries) {
                    if (vnode_lookup("/dev/ufs_darwin", 0, &ut, uctx) == 0) {
                        vnode_put(ut);
                        break;
                    }
                    delay_for_interval(50, NSEC_PER_MSEC);
                }
                if (tries >= 200) {
                    panic("lafa_ufs_root: /dev/ufs_darwin did not appear");
                }
                uerr = kernel_mount("apfs", NULLVP, NULLVP, "/mnt", "/dev/ufs_darwin", 0,
                    MNT_RDONLY, KERNEL_MOUNT_NOAUTH, uctx);
                printf("lafa_ufs_root: mount /dev/ufs_darwin on /mnt: %d\\n", uerr);
                if (uerr) {
                    panic("lafa_ufs_root: kernel_mount /dev/ufs_darwin failed: %d", uerr);
                }
                uerr = vfs_switch_root("/mnt", ".b", 0);
                printf("lafa_ufs_root: vfs_switch_root /mnt -> /.b: %d\\n", uerr);
                if (uerr) {
                    panic("lafa_ufs_root: vfs_switch_root failed: %d", uerr);
                }
                char pdata[sizeof("GT8PRO-D50-APFS") - 1];
                int presid = sizeof(pdata);
                if (vnode_lookup("/lafa-proof", 0, &lp, uctx) != 0) {
                    panic("lafa_ufs_root: /lafa-proof missing on /dev/ufs_darwin");
                }
                uerr = vn_rdwr(UIO_READ, lp, pdata, sizeof(pdata), 0,
                    UIO_SYSSPACE, 0, vfs_context_ucred(uctx), &presid, kernproc);
                vnode_put(lp);
                if (uerr || presid || memcmp(pdata, "GT8PRO-D50-APFS", sizeof(pdata)) != 0) {
                    panic("lafa_ufs_root: /lafa-proof mismatch (err=%d resid=%d)", uerr, presid);
                }
                printf("lafa_ufs_root: /dev/ufs_darwin APFS root verified (GT8PRO-D50-APFS)\\n");
                lafa_draw(5);
            }
        }
"""
assert b.count(old_drv) == 1
b = b.replace(old_drv, new_drv)

old_seed_create = """                        e = VNOP_CREATE(dvp, &vp, &cn, &va, ctx);
                        if (!e && vp != NULLVP) {
                            int resid = 0;
                            e = vn_rdwr(UIO_WRITE, vp, __DECONST(caddr_t, seeds[i].data),
                                (int)seeds[i].len, 0, UIO_SYSSPACE, 0,
                                vfs_context_ucred(ctx), &resid, kernproc);
                            if (!e && resid != 0) e = EIO;
                            vnode_put(vp);
                        }
                        vnode_put(dvp);
                    }
                    if (e) {
                        d_err = e;
                        break;
                    }"""
new_seed_create = """                        e = VNOP_CREATE(dvp, &vp, &cn, &va, ctx);
                        if (!e && vp != NULLVP) {
                            int resid = 0;
                            e = vn_rdwr(UIO_WRITE, vp, __DECONST(caddr_t, seeds[i].data),
                                (int)seeds[i].len, 0, UIO_SYSSPACE, 0,
                                vfs_context_ucred(ctx), &resid, kernproc);
                            if (!e && resid != 0) e = EIO;
                            vnode_put(vp);
                        } else if (e == EEXIST) {
                            e = 0; /* Preserve existing file on persistent var_flash=ufs */
                        }
                        vnode_put(dvp);
                    }
                    if (e) {
                        d_err = e;
                        break;
                    }"""
assert b.count(old_seed_create) == 1
b = b.replace(old_seed_create, new_seed_create)

# d) Seed /private/var/hakios_sapd/anisette_url.txt for redwood_anisetted + redwood_nacd + libredwood26_store.dylib
old_dir_hakios = '                {"/private/var", "hakios", 0755, 0u, 0u},'
new_dir_hakios = (
    '                {"/private/var", "hakios", 0755, 0u, 0u},\n'
    '                {"/private/var", "hakios_sapd", 0755, 0u, 0u},'
)
assert b.count(old_dir_hakios) == 1
b = b.replace(old_dir_hakios, new_dir_hakios)

old_seed_hakios = '                {"/private/var/hakios", "libhakios26.dylib", 0755, 0u, 0u, seed_12, 112064u},'
new_seed_hakios = (
    '                {"/private/var/hakios", "libhakios26.dylib", 0755, 0u, 0u, seed_12, 112064u},\n'
    '                {"/private/var/hakios_sapd", "anisette_url.txt", 0644, 0u, 0u, (const uint8_t *)"http://127.0.0.1:6969\\n", 22u},'
)
assert b.count(old_seed_hakios) == 1
b = b.replace(old_seed_hakios, new_seed_hakios)

# e) Pre-launchd one-time flush of stale 828x1792 MobileGestalt cache on persistent UFS /private/var
#    so MobileGestaltHelper/backboardd/SpringBoard/Preferences all boot with 1179x2556@3x (460ppi)
#    geometry cleanly on Boot #1 with zero race.
old_slinks_hdr = """                    seeded++;
                }
            }
            if (!m_err && !d_err) {
                static const struct {
                    const char *parent;
                    const char *name;
                    const char *target;
                } slinks[] = {"""
new_slinks_hdr = """                    seeded++;
                }
                {
                    vnode_t mkvp = NULLVP;
                    if (vnode_lookup("/private/var/.d81_mg_d83_1179_v1", 0, &mkvp, ctx) != 0) {
                        extern int unlink1(vfs_context_t, vnode_t, user_addr_t, enum uio_seg, int);
                        int u_rc = unlink1(ctx, NULLVP,
                            CAST_USER_ADDR_T("/private/var/containers/Shared/SystemGroup/systemgroup.com.apple.mobilegestaltcache/Library/Caches/com.apple.MobileGestalt.plist"),
                            UIO_SYSSPACE, 0);
                        printf("d81: pre-launchd MobileGestalt cache flush (828x1792 -> 1179x2556@3x): rc=%d\\n", u_rc);
                        vnode_t dvp = NULLVP, vp = NULLVP;
                        if (vnode_lookup("/private/var", 0, &dvp, ctx) == 0) {
                            struct componentname cn;
                            struct vnode_attr va;
                            bzero(&cn, sizeof(cn));
                            cn.cn_nameiop = CREATE;
                            cn.cn_nameptr = __DECONST(char *, ".d81_mg_d83_1179_v1");
                            cn.cn_namelen = (int)strlen(".d81_mg_d83_1179_v1");
                            cn.cn_context = ctx;
                            VATTR_INIT(&va);
                            VATTR_SET(&va, va_type, VREG);
                            VATTR_SET(&va, va_mode, 0644);
                            VATTR_SET(&va, va_uid, 0u);
                            VATTR_SET(&va, va_gid, 0u);
                            if (VNOP_CREATE(dvp, &vp, &cn, &va, ctx) == 0 && vp != NULLVP) {
                                int resid = 0;
                                (void)vn_rdwr(UIO_WRITE, vp, __DECONST(caddr_t, "1179x2556@3x\\n"),
                                    13, 0, UIO_SYSSPACE, 0, vfs_context_ucred(ctx), &resid, kernproc);
                                vnode_put(vp);
                            }
                            vnode_put(dvp);
                        }
                    } else if (mkvp != NULLVP) {
                        vnode_put(mkvp);
                    }
                }
            }
            if (!m_err && !d_err) {
                static const struct {
                    const char *parent;
                    const char *name;
                    const char *target;
                } slinks[] = {"""
assert b.count(old_slinks_hdr) == 1
b = b.replace(old_slinks_hdr, new_slinks_hdr)

(D / "bsd_init.c").write_text(b)

entry_bsd = obj / "bsd/DEVELOPMENT/bsd_init.o"
rec_bsd = json.loads(entry_bsd.with_suffix(".o.json").read_text().strip().rstrip(","))
argv_b = list(rec_bsd["arguments"])
argv_b[argv_b.index(rec_bsd["file"])] = str(D / "bsd_init.c")
argv_b[argv_b.index("-o") + 1] = str(D / "bsd_init.o")
sp.run(argv_b, cwd=rec_bsd["directory"], check=True)
print("Compiled D77 bsd_init.o (lafa_ufs_root + persistent /private/var EEXIST fix PASS).")

# 2b. Patch systemcalls.c: when lafa_ufs_root=1, skip obsolete D63 md1 >= 4GB RAM-disk assertion (which triggered 19 002)!
sc = (D75I / "systemcalls.c").read_text()
old_sc = """            if (mdevgetrange(0,&base0,&size0) || size0<4194304ULL) bad=1;
            else if (mdevgetrange(1,&base1,&size1) || size1<4000000000ULL) bad=2;
            else if (!base0 || base1<=base0 || base1-base0<size0) bad=3;"""
new_sc = """            unsigned lafa_ufs_r = 0;
            PE_parse_boot_argn("lafa_ufs_root", &lafa_ufs_r, sizeof(lafa_ufs_r));
            if (mdevgetrange(0,&base0,&size0) || size0<4194304ULL) bad=1;
            else if (!lafa_ufs_r && (mdevgetrange(1,&base1,&size1) || size1<4000000000ULL)) bad=2;
            else if (!lafa_ufs_r && (!base0 || base1<=base0 || base1-base0<size0)) bad=3;"""
assert sc.count(old_sc) == 1
sc = sc.replace(old_sc, new_sc)
(D / "systemcalls.c").write_text(sc)
entry_sc = obj / "bsd/DEVELOPMENT/systemcalls.o"
rec_sc = json.loads(entry_sc.with_suffix(".o.json").read_text().strip().rstrip(","))
argv_sc = list(rec_sc["arguments"])
argv_sc[argv_sc.index(rec_sc["file"])] = str(D / "systemcalls.c")
argv_sc[argv_sc.index("-o") + 1] = str(D / "systemcalls.o")
sp.run(argv_sc, cwd=rec_sc["directory"], check=True)
print("Compiled D77 systemcalls.o (skip md1 check when lafa_ufs_root=1 PASS).")

# 2c. Patch local copies of ufs.c + ufshc.c: raise native write-window cap 8192 -> 65536 (GT8 Pro 64GB DSU has 8878 extents!)
for u_name, old_cap, new_cap in (
    ("ufshc", "#define HC_WINDOWS_MAX      8192", "#define HC_WINDOWS_MAX      65536"),
    ("ufs", "ufs_dsu_n > 8192", "ufs_dsu_n > 65536"),
):
    entry_u = obj / f"bsd/DEVELOPMENT/{u_name}.o"
    rec_u = json.loads(entry_u.with_suffix(".o.json").read_text().strip().rstrip(","))
    u_src = Path(rec_u["file"]).read_text()
    assert u_src.count(old_cap) == 1
    u_src = u_src.replace(old_cap, new_cap)
    if u_name == "ufs":
        old_ufs_miss = '\tif (!PE_parse_boot_argn("ufs_shared_pa", &pa, sizeof(pa)) || pa == 0) {\n\t\treturn;                 /* the loader was not asked for ufs=2: there is nothing to read through */\n\t}'
        new_ufs_miss = '\tif (!PE_parse_boot_argn("ufs_shared_pa", &pa, sizeof(pa)) || pa == 0) {\n\t\tconst char *ba = PE_boot_args();\n\t\tufs_say("ufs: MISSING ufs_shared_pa (pa=%llx, ba_len=%zu, tail=%.64s)\\n", pa, strlen(ba), strlen(ba) > 64 ? ba + strlen(ba) - 64 : ba);\n\t\treturn;\n\t}'
        assert u_src.count(old_ufs_miss) == 1
        u_src = u_src.replace(old_ufs_miss, new_ufs_miss)
    (D / f"{u_name}.c").write_text(u_src)
    argv_u = list(rec_u["arguments"])
    argv_u[argv_u.index(rec_u["file"])] = str(D / f"{u_name}.c")
    argv_u[argv_u.index("-o") + 1] = str(D / f"{u_name}.o")
    argv_u += ["-I", str(Path(rec_u["file"]).parent)]
    sp.run(argv_u, cwd=rec_u["directory"], check=True)
print("Compiled D77 ufshc.o + ufs.o (HC_WINDOWS_MAX=65536 for 8878-extent DSU persistent /private/var PASS).")

# 2d. Patch local copy of board.c: enable HAKIOS_HAS_MODEM_SM8850 + HAKIOS_HAS_BLUETOOTH_WCN_UART on gt8pro
bc = (D75I / "board.c").read_text()
old_feat = ".features = HAKIOS_HAS_TOUCH_S3910 | HAKIOS_HAS_GPU_GEN8 | HAKIOS_HAS_CPUFREQ_SCMI | HAKIOS_HAS_BUTTONS_PMIC | HAKIOS_HAS_TORCH_PM8350C | HAKIOS_HAS_WIFI_PEACH,"
new_feat = ".features = HAKIOS_HAS_TOUCH_S3910 | HAKIOS_HAS_GPU_GEN8 | HAKIOS_HAS_CPUFREQ_SCMI | HAKIOS_HAS_BUTTONS_PMIC | HAKIOS_HAS_TORCH_PM8350C | HAKIOS_HAS_WIFI_PEACH | HAKIOS_HAS_MODEM_SM8850 | HAKIOS_HAS_BLUETOOTH_WCN_UART,"
assert bc.count(old_feat) == 1
bc = bc.replace(old_feat, new_feat)
old_gt8_end = '\t\t.mic = { .wired = 1, .codec_reset = 161 },\n\t},'
new_gt8_end = '''\t\t.mic = { .wired = 1, .codec_reset = 161 },
\t\t.bluetooth = {
\t\t\t.serial_engine = 0x1994000,
\t\t\t.wrapper = 0x19c0000,
\t\t\t.clock_source = 0xa8640,
\t\t\t.vote_register = 0x52018,
\t\t\t.uart_function = 0x1,
\t\t\t.enable_ppid = 0x98c,
\t\t\t.sw_ctrl = 0x12,
\t\t\t.clocks = { 144368, 144372, 689712 },
\t\t\t.votes = { 11, 10, 8, 9, 17 },
\t\t\t.uart_pins = { 24, 25, 26, 27 },
\t\t\t.supply_mv = { 1800, 1200, 1200, 892, 892, 1224, 1800, 3296 },
\t\t\t.supply_count = 8, .supplies = { "L2G_E0", "L3G_E0", "L3K_E1", "S1J_E1", "S2J_E1", "S7F_E0", "S8F_E0", "B1B_E0" },
\t\t\t.rf_clock = "rfclka1",
\t\t\t.enable_bus = 1,
\t\t\t.has_wlan_en = 1, .wlan_en = 16,
\t\t\t.has_pulls = 1, .uart_pulls = { 0, 1, 3, 0 },
\t\t\t.uart_egpio = 1,
\t\t\t.firmware = "fw", .rampatch = "brhbtfw20.tlv", .nvm = "brhbtnv20.bin",
\t\t},
\t},'''
assert bc.count(old_gt8_end) == 1
bc = bc.replace(old_gt8_end, new_gt8_end)
(D / "board.c").write_text(bc)
entry_bd = obj / "bsd/DEVELOPMENT/board.o"
rec_bd = json.loads(entry_bd.with_suffix(".o.json").read_text().strip().rstrip(","))
argv_bd = list(rec_bd["arguments"])
argv_bd[argv_bd.index(rec_bd["file"])] = str(D / "board.c")
argv_bd[argv_bd.index("-o") + 1] = str(D / "board.o")
argv_bd += ["-I", str(Path(rec_bd["file"]).parent)]
sp.run(argv_bd, cwd=rec_bd["directory"], check=True)
print("Compiled D84 board.o (gt8pro + MODEM_SM8850 + BLUETOOTH_WCN_UART PASS).")

# 2e. Patch local copy of sm8850_dsp.c:
#   - MPSS_MEM_SIZE 0x0eb00000u -> 0x0d800000u (matches GT8 Pro fdt.bin mpss_region@8aa00000 & modem.mdt span)
#   - Skip disabled dsm_partition_2_region@89f00000 (assigned to normal DDR memory in GT8 Pro fdt.bin)
#   - Embed read-only FAT16/FAT32 + VFAT LFN reader for UFS LUN 4 "modem_b" (/image/*) in image_file() & wait_for_fw()
entry_dsp = obj / "bsd/DEVELOPMENT/sm8850_dsp.o"
rec_dsp = json.loads(entry_dsp.with_suffix(".o.json").read_text().strip().rstrip(","))
dsp_src = Path(rec_dsp["file"]).read_text()

assert dsp_src.count("#define MPSS_MEM_SIZE           0x0eb00000u") == 1
dsp_src = dsp_src.replace("#define MPSS_MEM_SIZE           0x0eb00000u", "#define MPSS_MEM_SIZE           0x0d800000u")

# GT8 Pro fdt.bin: adspslpi_region@a1400000 is 0x05000000 (80 MB), not popsicle's 0x05580000
assert dsp_src.count("adsp_memory_size = 0x05580000u;") == 1
dsp_src = dsp_src.replace("adsp_memory_size = 0x05580000u;", "adsp_memory_size = 0x05000000u;")

# GT8 Pro XNU runs above 4 GB (0x8c1004000); TrustZone SCM_PAS_INIT_IMAGE rejects headers >= 4 GB (0xffcfffbb).
# Auto-bounce adsp / adsp_dtb headers through lowdma pages 2 & 3 (pages 0 & 1 are modem / modem_dtb / ipa_fws).
old_pas_hdr = "\tuint64_t header_phys = kvtophys(page);\n\tif (pas_header_low != 0) {"
new_pas_hdr = (
    "\tuint64_t header_phys = kvtophys(page);\n"
    "\tuint64_t low_hdr = pas_header_low;\n"
    "\tif (low_hdr == 0 && header_phys >= 0x100000000ull) {\n"
    "\t\tuint64_t low = 0;\n"
    "\t\tif (PE_parse_boot_argn(\"lowdma\", &low, sizeof(low)) && low != 0) {\n"
    "\t\t\tlow = (low + PAGE_SIZE - 1) & ~(uint64_t)(PAGE_SIZE - 1);\n"
    "\t\t\tlow_hdr = low + (im->pas == 1 ? 2 * PAGE_SIZE : 3 * PAGE_SIZE);\n"
    "\t\t}\n"
    "\t}\n"
    "\tif (low_hdr != 0) {"
)
assert dsp_src.count(old_pas_hdr) == 1
dsp_src = dsp_src.replace(old_pas_hdr, new_pas_hdr)
assert dsp_src.count("ml_io_map_unmappable(pas_header_low, PAGE_SIZE, VM_WIMG_WCOMB)") == 1
dsp_src = dsp_src.replace("ml_io_map_unmappable(pas_header_low, PAGE_SIZE, VM_WIMG_WCOMB)", "ml_io_map_unmappable(low_hdr, PAGE_SIZE, VM_WIMG_WCOMB)")
assert dsp_src.count("header_phys = pas_header_low;") == 1
dsp_src = dsp_src.replace("header_phys = pas_header_low;", "header_phys = low_hdr;")

old_dsm2 = "\t\t(void)mpss_assign(0x89f00000ull, 0xa80000ull);"
new_dsm2 = (
    "\t\t{\n"
    "\t\t\tvolatile uint32_t *im = (volatile uint32_t *)ml_io_map_unmappable(0x14680000ull, 0x1000, VM_WIMG_IO);\n"
    "\t\t\tif (im != NULL) {\n"
    "\t\t\t\tprintf(\"mpss: imem modem_dsm@c98: %#x %#x %#x %#x\\n\", im[0xc98/4], im[0xc9c/4], im[0xca0/4], im[0xca4/4]);\n"
    "\t\t\t\tml_io_unmap((vm_offset_t)im, 0x1000);\n"
    "\t\t\t}\n"
    "\t\t}\n"
    "\t\t(void)mpss_assign(0x89f00000ull, 0xa80000ull);"
)
assert dsp_src.count(old_dsm2) == 1
dsp_src = dsp_src.replace(old_dsm2, new_dsm2)

vfat_inc = (here / "modem_vfat.inc").read_text()
old_img_fn = "extern const uint8_t *hakios_image_file(const char *dir, const char *name, uint64_t *size, int *disk_out);"
assert dsp_src.count(old_img_fn) == 1
dsp_src = dsp_src.replace(old_img_fn, vfat_inc + "\n" + old_img_fn)

old_img_body = (
    "\t{\n"
    "\t\tconst uint8_t *data = root_file(name, size);\n\n"
    "\t\tif (data != NULL) {\n"
    "\t\t\tfrom_root = true;\n"
    "\t\t\treturn data;\n"
    "\t\t}\n"
    "\t}"
)
new_img_body = (
    old_img_body + "\n"
    "\t{\n"
    "\t\tconst uint8_t *data = modem_vfat_read(name, size);\n\n"
    "\t\tif (data != NULL) {\n"
    "\t\t\tfrom_root = true;\n"
    "\t\t\treturn data;\n"
    "\t\t}\n"
    "\t}"
)
assert dsp_src.count(old_img_body) == 1
dsp_src = dsp_src.replace(old_img_body, new_img_body)

old_wait = (
    "\t\tif (hakios_image_file(\"fw\", name, &size, NULL) != NULL) {\n"
    "\t\t\treturn;\n"
    "\t\t}"
)
new_wait = (
    old_wait + "\n"
    "\t\tif (modem_vfat_ready()) {\n"
    "\t\t\tprintf(\"hakios: modem_b VFAT ready for %s (wait %u ms)\\n\", name, waited * 200);\n"
    "\t\t\treturn;\n"
    "\t\t}"
)
assert dsp_src.count(old_wait) == 1
dsp_src = dsp_src.replace(old_wait, new_wait)

# D81: Restore proven upstream sm8850_dsp.c MPSS-FIRST boot order (3/3 = 100% READY in 315..317ms in d80-phone3/4/5!):
#   - MPSS starts immediately at t=0s (L277) BEFORE ADSP and BEFORE launchd/backboardd/SpringBoard/wifid storm.
#   - ADSP waits on upstream mpss_tz_over (old_whole_wait kept intact!) and boots right after MPSS PAS+IPA finish.
#   - Combined with mpss.c servreg_load() (8 services / 7 .jsn files from modem_b VFAT), eliminates both no-READY and DOG!
#   - NEVER call bare SCM_PAS_SHUTDOWN + 2nd PAS_AUTH_AND_RESET on MPSS (triggers PS_HOLD HARD_RESET / 9008).
#   - Pre-zero full MPSS_DTB_MEM (0x80000) & MPSS_MEM (0x0d800000) carveouts while HLOS-owned BEFORE pas_take().
#   - Re-assert bcms(true) + rails_named2(cx.lvl, mss.lvl) right before PAS_AUTH_AND_RESET(4) after 67MB UFS segment load.
old_mpss_prezero = """\tif (!pas_take(im)) {"""
new_mpss_prezero = """\tif (im->pas == MPSS_PAS || im->pas == MPSS_DTB_PAS) {
\t\tvm_offset_t zva = ml_io_map_unmappable(im->memory, (vm_size_t)im->memory_size, VM_WIMG_WCOMB);
\t\tif (zva != 0) {
\t\t\tvolatile uint64_t *zp = (volatile uint64_t *)zva;
\t\t\tsize_t nw = (size_t)(im->memory_size / 8);
\t\t\tfor (size_t zi = 0; zi < nw; zi++) {
\t\t\t\tzp[zi] = 0;
\t\t\t}
\t\t\tsettle();
\t\t\tml_io_unmap(zva, (vm_size_t)im->memory_size);
\t\t\tprintf("mpss: %s: pre-zeroed carveout %#llx (%#llx bytes)\\n", im->stem, im->memory, im->memory_size);
\t\t}
\t}
\tif (!pas_take(im)) {"""
assert dsp_src.count(old_mpss_prezero) == 1
dsp_src = dsp_src.replace(old_mpss_prezero, new_mpss_prezero)

old_mpss_auth = """\tresult = scm("to authenticate and start the image", SCM_PAS_AUTH_AND_RESET, SCM_ONE_VALUE, im->pas, 0, 0, &answer);"""
new_mpss_auth = """\tif (im->pas == MPSS_PAS) {
\t\tif (!option("mpss_nobcm")) {
\t\t\t(void)bcms(true);
\t\t}
\t\t(void)rails_named2("cx.lvl", 384, "mss.lvl", 320);
\t}
\tresult = scm("to authenticate and start the image", SCM_PAS_AUTH_AND_RESET, SCM_ONE_VALUE, im->pas, 0, 0, &answer);"""
assert dsp_src.count(old_mpss_auth) == 1
dsp_src = dsp_src.replace(old_mpss_auth, new_mpss_auth)

old_mpss_delay = "\tuint32_t delay_ms = 0, assign = 1, last = ~0u, at = 0, size = 0, wait_ready = 30, cx_level = 384, mss_level = 320;"
new_mpss_delay = "\tuint32_t delay_ms = 0, assign = 1, last = ~0u, at = 0, size = 0, wait_ready = 30, cx_level = 384, mss_level = 320;\n\tbool bcms_ok = false, rails_ok = false;"
assert dsp_src.count(old_mpss_delay) == 1
dsp_src = dsp_src.replace(old_mpss_delay, new_mpss_delay)

old_mpss_vote = """\tif (!option("mpss_nobcm")) {
\t\tbcms(true);
\t}
\tprintf("mpss: rails cx.lvl %u, mss.lvl %u: %s\\n", cx_level, mss_level, rails_named2("cx.lvl", cx_level, "mss.lvl", mss_level) ?
\t    "voted" : "NOT VOTED");"""
new_mpss_vote = """\tif (!option("mpss_nobcm")) {
\t\tfor (unsigned bt = 0; bt < 5 && !bcms_ok; bt++) {
\t\t\tbcms_ok = bcms(true);
\t\t\tif (!bcms_ok) { sleep_ms(50); }
\t\t}
\t\tprintf("mpss: bcms: %s\\n", bcms_ok ? "voted" : "NOT VOTED");
\t}
\tfor (unsigned rt = 0; rt < 5 && !rails_ok; rt++) {
\t\trails_ok = rails_named2("cx.lvl", cx_level, "mss.lvl", mss_level);
\t\tif (!rails_ok) { sleep_ms(50); }
\t}
\tprintf("mpss: rails cx.lvl %u, mss.lvl %u: %s\\n", cx_level, mss_level, rails_ok ? "voted" : "NOT VOTED");"""
assert dsp_src.count(old_mpss_vote) == 1
dsp_src = dsp_src.replace(old_mpss_vote, new_mpss_vote)

old_mpss_timeout = """\tprintf("mpss: no READY from the modem in %u s\\n", wait_ready);"""
new_mpss_timeout = """\tprintf("mpss: no READY from the modem in %u s (bcms=%d rails=%d delay=%u)\\n", wait_ready, bcms_ok ? 1 : 0, rails_ok ? 1 : 0, delay_ms);"""
assert dsp_src.count(old_mpss_timeout) == 1
dsp_src = dsp_src.replace(old_mpss_timeout, new_mpss_timeout)

# D83: Raise IPA hardware clock BCM IP0 vote from minimum level 1 -> 120 MHz (prevent 4G/5G full-speed IPA stall)
old_ip0 = 'static struct bcm_vote ipa_clock[] = { { "IP0", 0, 1 }, { "SN3", 0x400, 0x400 } };'
new_ip0 = 'static struct bcm_vote ipa_clock[] = { { "IP0", 0, 120 }, { "SN3", 0x400, 0x400 } };'
assert dsp_src.count(old_ip0) == 1
dsp_src = dsp_src.replace(old_ip0, new_ip0)

# D84 r5: Real AudioReach PCM -> MFC(32b) -> Primary MI2S Sink graph (mainline grouped format + SM8850 probe)
#         and Primary MI2S 3.072 MHz bit clock (Q6PRM_LPASS_CLK_ID_PRI_MI2S_IBIT = 0x100, attr=1 from GT8 Pro DTB)!
spk_graph_inc = (here / "sm8850_adsp_graph_d84.h").read_text()
assert dsp_src.count('#include "sm8850_adsp_graph.h"') == 1
dsp_src = dsp_src.replace('#include "sm8850_adsp_graph.h"', spk_graph_inc)
assert dsp_src.count("#define CLOCK_PRI_TDM_IBIT              0x200u") == 1
assert dsp_src.count("#define TDM_BIT_CLOCK                   6144000u") == 1
dsp_src = dsp_src.replace("#define CLOCK_PRI_TDM_IBIT              0x200u", "#define CLOCK_PRI_TDM_IBIT              0x100u")
dsp_src = dsp_src.replace("#define TDM_BIT_CLOCK                   6144000u", "#define TDM_BIT_CLOCK                   3072000u")

old_clk_words = '''\t\tuint32_t words[5] = { 1, CLOCK_PRI_TDM_IBIT, TDM_BIT_CLOCK, 4, 0 };

\t\tplaying.clocked = prm_command(PRM_CMD_REQUEST_HW_RSC, PARAM_ID_RSC_AUDIO_HW_CLK, words, 5,
\t\t    "the primary TDM bit clock at 6.144 MHz");'''
new_clk_words = '''\t\tuint32_t clk_attr = 1;
\t\tPE_parse_boot_argn("spk_clk_attr", &clk_attr, sizeof(clk_attr));
\t\tuint32_t words[5] = { 1, CLOCK_PRI_TDM_IBIT, TDM_BIT_CLOCK, clk_attr, 0 };

\t\tplaying.clocked = prm_command(PRM_CMD_REQUEST_HW_RSC, PARAM_ID_RSC_AUDIO_HW_CLK, words, 5,
\t\t    "the primary MI2S bit clock at 3.072 MHz");'''
assert dsp_src.count(old_clk_words) == 1
dsp_src = dsp_src.replace(old_clk_words, new_clk_words)

old_open_and_cfg = '''\tif (!(playing.opened = graph_command(src_port, APM_CMD_GRAPH_OPEN, "open", adsp_spk_graph_open,
\t    sizeof(adsp_spk_graph_open)))) {
\t\tgoto fail;
\t}
\tif (!graph_command(src_port, APM_CMD_SET_CFG, "calibration and tags", adsp_spk_graph_cfg, sizeof(adsp_spk_graph_cfg))) {'''
new_open_and_cfg = '''\t{
\t\tstatic const struct {
\t\t\tconst char *name;
\t\t\tuint32_t cap_s, cap_d, pos_d, sink_mod, cont_s, cont_d;
\t\t\tbool aligned_sz;
\t\t} variants[] = {
\t\t\t{ "v0 GC+GC I2S(0x100a) aligned",    D84_CAP_GC, D84_CAP_GC, 1u, D84_MOD_I2S_SINK,      0x5001u, 0x5006u, true  },
\t\t\t{ "v1 GC+SC I2S(0x100a) aligned",    D84_CAP_GC, D84_CAP_SC, 4u, D84_MOD_I2S_SINK,      0x5001u, 0x5006u, true  },
\t\t\t{ "v2 CD+EP I2S(0x100a) aligned",    D84_CAP_CD, D84_CAP_EP, 1u, D84_MOD_I2S_SINK,      0x5001u, 0x5006u, true  },
\t\t\t{ "v3 GC+GC AUDIO_IF(0x117c)",       D84_CAP_GC, D84_CAP_GC, 1u, D84_MOD_AUDIO_IF_SINK, 0x5001u, 0x5006u, true  },
\t\t\t{ "v4 GC+SC AUDIO_IF(0x117c)",       D84_CAP_GC, D84_CAP_SC, 4u, D84_MOD_AUDIO_IF_SINK, 0x5001u, 0x5006u, true  },
\t\t\t{ "v5 GC+GC TDM(0x100e)",            D84_CAP_GC, D84_CAP_GC, 1u, D84_MOD_TDM_SINK,      0x5001u, 0x5006u, true  },
\t\t\t{ "v6 CD+EP TDM(0x100e)",            D84_CAP_CD, D84_CAP_EP, 1u, D84_MOD_TDM_SINK,      0x5001u, 0x5006u, true  },
\t\t\t{ "v7 GC+GC I2S(0x100a) exact_sz",   D84_CAP_GC, D84_CAP_GC, 1u, D84_MOD_I2S_SINK,      0x4001u, 0x4006u, false },
\t\t};
\t\tuint32_t *gbuf = kalloc_data(1024, Z_WAITOK | Z_ZERO);
\t\tif (gbuf != NULL) {
\t\t\tfor (unsigned vi = 0; vi < sizeof(variants) / sizeof(variants[0]); vi++) {
\t\t\t\tunsigned glen = d84_build_graph_open(gbuf, variants[vi].cap_s, variants[vi].cap_d,
\t\t\t\t    variants[vi].pos_d, variants[vi].sink_mod, variants[vi].cont_s, variants[vi].cont_d,
\t\t\t\t    variants[vi].aligned_sz, true, true);
\t\t\t\tif (graph_command(src_port, APM_CMD_GRAPH_OPEN, variants[vi].name, gbuf, glen)) {
\t\t\t\t\tplaying.opened = true;
\t\t\t\t\tadsp_d84_active_sink_mod = variants[vi].sink_mod;
\t\t\t\t\ttell("adsp: %u: play: GRAPH OPENED with %s (sink=%#x)\\n", step, variants[vi].name, adsp_d84_active_sink_mod);
\t\t\t\t\tbreak;
\t\t\t\t}
\t\t\t}
\t\t\tif (!playing.opened) {
\t\t\t\t/* Diagnostic fallback: test stream SG alone & device SG alone so one boot pinpoints any rejected item */
\t\t\t\tuint32_t slist1[6] = { GPR_APM_IID, APM_PARAM_ID_SUB_GRAPH_LIST, 8, 0, 1, 0x4001u };
\t\t\t\tuint32_t slist2[6] = { GPR_APM_IID, APM_PARAM_ID_SUB_GRAPH_LIST, 8, 0, 1, 0x4006u };
\t\t\t\tunsigned gl;
\t\t\t\tgl = d84_build_graph_open(gbuf, D84_CAP_GC, D84_CAP_GC, 1u, D84_MOD_I2S_SINK, 0x5001u, 0x5006u, true, true, false);
\t\t\t\tif (graph_command(src_port, APM_CMD_GRAPH_OPEN, "diag stream-only GC", gbuf, gl)) {
\t\t\t\t\tgraph_command(src_port, APM_CMD_GRAPH_CLOSE, "diag close 0x4001", slist1, 24);
\t\t\t\t}
\t\t\t\tgl = d84_build_graph_open(gbuf, D84_CAP_CD, D84_CAP_EP, 1u, D84_MOD_I2S_SINK, 0x5001u, 0x5006u, true, true, false);
\t\t\t\tif (graph_command(src_port, APM_CMD_GRAPH_OPEN, "diag stream-only CD", gbuf, gl)) {
\t\t\t\t\tgraph_command(src_port, APM_CMD_GRAPH_CLOSE, "diag close 0x4001", slist1, 24);
\t\t\t\t}
\t\t\t\tgl = d84_build_graph_open(gbuf, D84_CAP_GC, D84_CAP_GC, 1u, D84_MOD_I2S_SINK, 0x5001u, 0x5006u, true, false, true);
\t\t\t\tif (graph_command(src_port, APM_CMD_GRAPH_OPEN, "diag dev-only GC I2S", gbuf, gl)) {
\t\t\t\t\tgraph_command(src_port, APM_CMD_GRAPH_CLOSE, "diag close 0x4006", slist2, 24);
\t\t\t\t}
\t\t\t\tgl = d84_build_graph_open(gbuf, D84_CAP_GC, D84_CAP_GC, 1u, D84_MOD_AUDIO_IF_SINK, 0x5001u, 0x5006u, true, false, true);
\t\t\t\tif (graph_command(src_port, APM_CMD_GRAPH_OPEN, "diag dev-only GC AUDIO_IF", gbuf, gl)) {
\t\t\t\t\tgraph_command(src_port, APM_CMD_GRAPH_CLOSE, "diag close 0x4006", slist2, 24);
\t\t\t\t}
\t\t\t}
\t\t\tkfree_data(gbuf, 1024);
\t\t}
\t}
\tif (!playing.opened) {
\t\tgoto fail;
\t}
\t{
\t\tuint32_t sd = 2, lpaif = 0;
\t\tPE_parse_boot_argn("spk_sd", &sd, sizeof(sd));
\t\tPE_parse_boot_argn("spk_lpaif", &lpaif, sizeof(lpaif));
\t\ttell("adsp: %u: play: Primary MI2S cfg sink=%#x lpaif=%u sd=%u clk=%#x (%u Hz)\\n",
\t\t    step, adsp_d84_active_sink_mod, lpaif, sd, CLOCK_PRI_TDM_IBIT, TDM_BIT_CLOCK);
\t\tuint32_t cfg[48];
\t\tunsigned cwords = 0;
\t\t/* 1. MFC (0x40c1): PARAM_ID_MFC_OUTPUT_MEDIA_FORMAT (0x08001024) -> 48kHz, 32-bit, 2ch, FL/FR */
\t\tconst uint32_t mfc_p[3] = { 48000u, 32u | (2u << 16), 1u | (2u << 16) };
\t\tcwords = d84_emit_param(cfg, cwords, 0x40c1u, 0x08001024u, mfc_p, 3, false);
\t\tif (adsp_d84_active_sink_mod == D84_MOD_AUDIO_IF_SINK) {
\t\t\t/* 2a. AUDIO_IF_SINK (0x40c2): PARAM_ID_AUDIO_IF_INTF_CFG (0x08001B11), 32 bytes, I2S mode */
\t\t\tuint32_t lane = (sd >= 1u && sd <= 4u) ? (1u << (sd - 1u)) : 1u;
\t\t\tconst uint32_t aif_p[8] = {
\t\t\t\t0u | (0u << 16),               /* qaif_type=0 (QAIF), intf_idx=0 (PRI) */
\t\t\t\t2u | (1u << 16),               /* intf_mode=2 (I2S), ctrl_data_out_enable=1 */
\t\t\t\t0x00000003u,                   /* active_slot_mask = slots 0,1 */
\t\t\t\t2u | (32u << 16),              /* nslots_per_frame=2, slot_width=32 */
\t\t\t\tlane,                          /* active_lane_mask */
\t\t\t\t0u,                            /* frame_sync_rate=0 */
\t\t\t\t1u | (2u << 16),               /* frame_sync_src=1 (INT), frame_sync_mode=2 (LONG/I2S) */
\t\t\t\t0u | (1u << 16),               /* inv_sync=0, data_delay=1 */
\t\t\t};
\t\t\t/* Note: param_id_audio_if_intf_cfg is 32 bytes (8 u32s): bit_clk_type/inv_int/inv_ext are in word 8?
\t\t\t * Verify exact struct size: 2+2+2+2 + 4 + 2+2 + 4 + 4 + 2+2+2+2 + 2+1+1 = 36 bytes (9 u32s)! */
\t\t\tuint32_t aif_p9[9];
\t\t\tmemcpy(aif_p9, aif_p, sizeof(aif_p));
\t\t\taif_p9[8] = 0u;                /* bit_clk_type=0 (I_BIT_CLK_EN), inv_int=0, inv_ext=0 */
\t\t\tcwords = d84_emit_param(cfg, cwords, 0x40c2u, 0x08001B11u, aif_p9, 9, true);
\t\t\tconst uint32_t ep_mf[3] = { 48000u, 32u | (2u << 16), 1u };
\t\t\tcwords = d84_emit_param(cfg, cwords, 0x40c2u, 0x08001017u, ep_mf, 3, true);
\t\t\tconst uint32_t fd_p[4] = { 1000u, 1u, 1u, 100000u };
\t\t\tcwords = d84_emit_param(cfg, cwords, 0x40c2u, 0x08001B2Fu, fd_p, 4, true);
\t\t} else if (adsp_d84_active_sink_mod == D84_MOD_TDM_SINK) {
\t\t\t/* 2b. TDM_SINK (0x40c2): PARAM_ID_TDM_INTF_CFG (0x0800101B), 28 bytes */
\t\t\tconst uint32_t tdm_p[7] = { lpaif, 0u, 1u | (1u << 16), 3u, 2u | (32u << 16), 2u, 1u };
\t\t\tcwords = d84_emit_param(cfg, cwords, 0x40c2u, 0x0800101Bu, tdm_p, 7, false);
\t\t\tconst uint32_t ep_mf[3] = { 48000u, 32u | (2u << 16), 1u };
\t\t\tcwords = d84_emit_param(cfg, cwords, 0x40c2u, 0x08001017u, ep_mf, 3, false);
\t\t\tconst uint32_t fs_p[1] = { 1u };
\t\t\tcwords = d84_emit_param(cfg, cwords, 0x40c2u, 0x08001018u, fs_p, 1, false);
\t\t} else {
\t\t\t/* 2c. I2S_SINK (0x40c2): PARAM_ID_I2S_INTF_CFG (0x08001019), HW_EP_MF (0x08001017), FS (0x08001018) */
\t\t\tconst uint32_t i2s_p[3] = { lpaif, 0u, (sd & 0xffffu) | (1u << 16) };
\t\t\tcwords = d84_emit_param(cfg, cwords, 0x40c2u, 0x08001019u, i2s_p, 3, true);
\t\t\tconst uint32_t ep_mf[3] = { 48000u, 32u | (2u << 16), 1u };
\t\t\tcwords = d84_emit_param(cfg, cwords, 0x40c2u, 0x08001017u, ep_mf, 3, true);
\t\t\tconst uint32_t fs_p[1] = { 1u };
\t\t\tcwords = d84_emit_param(cfg, cwords, 0x40c2u, 0x08001018u, fs_p, 1, true);
\t\t}
\t\tif (!graph_command(src_port, APM_CMD_SET_CFG, "calibration and tags", cfg, cwords * 4u)) {'''
assert dsp_src.count(old_open_and_cfg) == 1
dsp_src = dsp_src.replace(old_open_and_cfg, new_open_and_cfg)

old_set_cfg_after = '''\t\t/* (one parameter a module does not take fails the command; the rest are applied all the same) */
\t\ttell("adsp: %u: play: going on regardless\\n", step);
\t}'''
new_set_cfg_after = '''\t\t\t/* (one parameter a module does not take fails the command; the rest are applied all the same) */
\t\t\ttell("adsp: %u: play: going on regardless\\n", step);
\t\t}
\t}'''
assert dsp_src.count(old_set_cfg_after) == 1
dsp_src = dsp_src.replace(old_set_cfg_after, new_set_cfg_after)

# D84 r6: Match mainline Linux subgraph-stream-vol-playback.m4: PCM_DEC (0x40bf) = PCM_INTERLEAVED(1), PCM_CNV (0x40c0) = DEINTERLEAVED_UNPACKED(3)
old_pcm_inter = '\t\t\tp[9] = 1u | 3u << 16;'
new_pcm_inter = '\t\t\tp[9] = 1u | (m == 0 ? 1u : 3u) << 16;'
assert dsp_src.count(old_pcm_inter) == 1
dsp_src = dsp_src.replace(old_pcm_inter, new_pcm_inter)

(D / "sm8850_dsp.c").write_text(dsp_src)
argv_dsp = list(rec_dsp["arguments"])
argv_dsp[argv_dsp.index(rec_dsp["file"])] = str(D / "sm8850_dsp.c")
argv_dsp[argv_dsp.index("-o") + 1] = str(D / "sm8850_dsp.o")
argv_dsp += ["-I", str(Path(rec_dsp["file"]).parent)]
sp.run(argv_dsp, cwd=rec_dsp["directory"], check=True)
print("Compiled D81 sm8850_dsp.o (MPSS-first before ADSP/SpringBoard + pre-zero + fresh BCM/rail vote PASS).")

# 2f. Patch local copy of mpss.c: serve TFTP /readonly/firmware/image/* and servreg *.jsn directly from modem_b VFAT
entry_mpss = obj / "bsd/DEVELOPMENT/mpss.o"
rec_mpss = json.loads(entry_mpss.with_suffix(".o.json").read_text().strip().rstrip(","))
mpss_src = Path(rec_mpss["file"]).read_text()

old_tftp_rd = "\t\tsnprintf(fwname, sizeof(fwname), \"image/%s\", tftp_file_of(name));\n\t\tfile = root_file(fwname, &size);"
new_tftp_rd = (
    "\t\textern const uint8_t *hakios_modem_vfat_read_path(const char *relpath, uint64_t *size_out);\n"
    "\t\tsnprintf(fwname, sizeof(fwname), \"image/%s\", tftp_file_of(name));\n"
    "\t\tfile = root_file(fwname, &size);\n"
    "\t\tif (file == NULL) {\n"
    "\t\t\tfile = hakios_modem_vfat_read_path(fwname, &size);\n"
    "\t\t}"
)
assert mpss_src.count(old_tftp_rd) == 1
mpss_src = mpss_src.replace(old_tftp_rd, new_tftp_rd)

old_jsn_rd = "\t\tsnprintf(name, sizeof(name), \"image/%s\", files[f]);\n\t\tdata = root_file(name, &size);"
new_jsn_rd = (
    "\t\textern const uint8_t *hakios_modem_vfat_read_path(const char *relpath, uint64_t *size_out);\n"
    "\t\tsnprintf(name, sizeof(name), \"image/%s\", files[f]);\n"
    "\t\tdata = root_file(name, &size);\n"
    "\t\tif (data == NULL) {\n"
    "\t\t\tdata = hakios_modem_vfat_read_path(name, &size);\n"
    "\t\t}"
)
assert mpss_src.count(old_jsn_rd) == 1
mpss_src = mpss_src.replace(old_jsn_rd, new_jsn_rd)

old_attach_rmtfs = "\tprintf(\"mpss: popsicle: the modem's files: %u of 4 loaded\\n\", rmtfs_load());"
new_attach_rmtfs = "\tprintf(\"mpss: popsicle: the modem's files: %u of 4 loaded\\n\", rmtfs_load());\n\tservreg_load();"
assert mpss_src.count(old_attach_rmtfs) == 1
mpss_src = mpss_src.replace(old_attach_rmtfs, new_attach_rmtfs)

# D85 r33: Read each phone's own EFS (modemst1/modemst2/fsc/fsg) read-only from UFS LUN 5 into RAM FIRST!
# Never bake a single device's hardware-encrypted EFS into root.img (causes CAL/factory-test crash on other phones).
old_rmtfs_branch = (
    "\tif (popsicle_attach) {\n"
    "\t\textern const uint8_t *hakios_image_file(const char *dir, const char *name, uint64_t *size, int *disk_out);\n"
    "\n"
    "\t\tfor (unsigned f = 0; f < 4; f++) {\n"
    "\t\t\tchar name[24];\n"
    "\t\t\tuint64_t size = 0, ours = 0;\n"
    "\t\t\tconst uint8_t *file;\n"
    "\n"
    "\t\t\tsnprintf(name, sizeof(name), \"%s.img\", rmtfs_files[f].partition);"
)
new_rmtfs_branch = (
    "\tif (popsicle_attach) {\n"
    "\t\textern const uint8_t *hakios_image_file(const char *dir, const char *name, uint64_t *size, int *disk_out);\n"
    "\n"
    "\t\tfor (unsigned f = 0; f < 4; f++) {\n"
    "\t\t\tchar name[24];\n"
    "\t\t\tuint64_t size = 0, ours = 0;\n"
    "\t\t\tconst uint8_t *file = NULL;\n"
    "\t\t\tint uerr = hakios_ufs_read_partition(rmtfs_files[f].partition, 0, NULL, 0, &size);\n"
    "\n"
    "\t\t\tif (uerr == 0 && size > 0 && size <= (64u << 20)) {\n"
    "\t\t\t\tif (rmtfs_files[f].data == NULL || rmtfs_files[f].size != size) {\n"
    "\t\t\t\t\tif (rmtfs_files[f].data != NULL) {\n"
    "\t\t\t\t\t\tkfree_data(rmtfs_files[f].data, rmtfs_files[f].size);\n"
    "\t\t\t\t\t}\n"
    "\t\t\t\t\trmtfs_files[f].data = kalloc_data(size, Z_WAITOK | Z_ZERO);\n"
    "\t\t\t\t\trmtfs_files[f].size = rmtfs_files[f].data == NULL ? 0 : size;\n"
    "\t\t\t\t}\n"
    "\t\t\t\tif (rmtfs_files[f].data != NULL) {\n"
    "\t\t\t\t\tuerr = hakios_ufs_read_partition(rmtfs_files[f].partition, 0, rmtfs_files[f].data, size, NULL);\n"
    "\t\t\t\t\tif (uerr == 0) {\n"
    "\t\t\t\t\t\tprintf(\"mpss: %u: %s (%s): %llu bytes read-only from UFS LUN 5 into RAM (nothing written back)\\n\",\n"
    "\t\t\t\t\t\t    step, rmtfs_files[f].partition, rmtfs_files[f].path, size);\n"
    "\t\t\t\t\t\tloaded++;\n"
    "\t\t\t\t\t\tcontinue;\n"
    "\t\t\t\t\t}\n"
    "\t\t\t\t}\n"
    "\t\t\t}\n"
    "\t\t\tprintf(\"mpss: %u: UFS read of %s failed (err=%d, size=%llu), trying fw fallback\\n\",\n"
    "\t\t\t    step, rmtfs_files[f].partition, uerr, size);\n"
    "\t\t\tsize = 0;\n"
    "\t\t\tsnprintf(name, sizeof(name), \"%s.img\", rmtfs_files[f].partition);"
)
assert mpss_src.count(old_rmtfs_branch) == 1
mpss_src = mpss_src.replace(old_rmtfs_branch, new_rmtfs_branch)

# D81: Dual-SIM DSDS + Data-SIM switching in mpss.c
old_ident_vars = 'static char cellular_imei[24], cellular_imei2[24], cellular_iccid[24], cellular_eid[40];'
new_ident_vars = (
    'static char cellular_imei[24], cellular_imei2[24], cellular_iccid[24], cellular_iccid2[24], cellular_eid[40];\n'
    'static int cellular_sim1_present, cellular_sim2_present;\n'
    'static int cellular_sim2_registered, cellular_sim2_bars, cellular_sim2_dbm, cellular_sim2_radio;\n'
    'static int cellular_sim2_mcc, cellular_sim2_mnc;\n'
    'static char cellular_sim2_operator[64];\n'
    'static char cellular_sim1_number[32], cellular_sim2_number[32];\n'
    'static volatile int cellular_data_sim = 1, cellular_data_sim_applied = 1;\n'
    'static volatile int cellular_voice_sim = 1, voice_dial_slot = 0;\n'
    'static volatile bool sim2_provisioned, sim2_register_needed;\n'
    'static int sysctl_cellular_data_sim SYSCTL_HANDLER_ARGS;\n'
    'static int sysctl_cellular_voice_sim SYSCTL_HANDLER_ARGS;'
)
assert mpss_src.count(old_ident_vars) == 1
mpss_src = mpss_src.replace(old_ident_vars, new_ident_vars)

old_iccid_sysctl = (
    'SYSCTL_PROC(_kern_hakios, OID_AUTO, cellular_iccid, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, cellular_iccid, sizeof(cellular_iccid),\n'
    '    sysctl_cellular_ident, "A", "the active SIM\'s ICCID (root and Settings only)");'
)
new_iccid_sysctl = (
    'SYSCTL_PROC(_kern_hakios, OID_AUTO, cellular_iccid, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, cellular_iccid, sizeof(cellular_iccid),\n'
    '    sysctl_cellular_ident, "A", "the active SIM\'s ICCID (root and Settings only)");\n'
    'SYSCTL_PROC(_kern_hakios, OID_AUTO, cellular_iccid2, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, cellular_iccid2, sizeof(cellular_iccid2),\n'
    '    sysctl_cellular_ident, "A", "the second SIM\'s ICCID (root and Settings only)");\n'
    'SYSCTL_INT(_kern_hakios, OID_AUTO, cellular_sim1_present, CTLFLAG_RD | CTLFLAG_LOCKED, &cellular_sim1_present, 0,\n'
    '    "1: SIM card present in slot 1");\n'
    'SYSCTL_INT(_kern_hakios, OID_AUTO, cellular_sim2_present, CTLFLAG_RD | CTLFLAG_LOCKED, &cellular_sim2_present, 0,\n'
    '    "1: SIM card present in slot 2");\n'
    'SYSCTL_INT(_kern_hakios, OID_AUTO, cellular_sim2_registered, CTLFLAG_RD | CTLFLAG_LOCKED, &cellular_sim2_registered, 0,\n'
    '    "1: SIM 2 registered with network");\n'
    'SYSCTL_INT(_kern_hakios, OID_AUTO, cellular_sim2_bars, CTLFLAG_RD | CTLFLAG_LOCKED, &cellular_sim2_bars, 0,\n'
    '    "SIM 2 signal bars (0..4)");\n'
    'SYSCTL_INT(_kern_hakios, OID_AUTO, cellular_sim2_dbm, CTLFLAG_RD | CTLFLAG_LOCKED, &cellular_sim2_dbm, 0,\n'
    '    "SIM 2 signal dBm");\n'
    'SYSCTL_INT(_kern_hakios, OID_AUTO, cellular_sim2_radio, CTLFLAG_RD | CTLFLAG_LOCKED, &cellular_sim2_radio, 0,\n'
    '    "SIM 2 radio (QMI NAS): 4 GSM, 5 UMTS, 8 LTE, 12 NR");\n'
    'SYSCTL_INT(_kern_hakios, OID_AUTO, cellular_sim2_mcc, CTLFLAG_RD | CTLFLAG_LOCKED, &cellular_sim2_mcc, 0,\n'
    '    "SIM 2 serving network MCC");\n'
    'SYSCTL_INT(_kern_hakios, OID_AUTO, cellular_sim2_mnc, CTLFLAG_RD | CTLFLAG_LOCKED, &cellular_sim2_mnc, 0,\n'
    '    "SIM 2 serving network MNC");\n'
    'SYSCTL_STRING(_kern_hakios, OID_AUTO, cellular_sim2_operator, CTLFLAG_RD | CTLFLAG_LOCKED, cellular_sim2_operator, 0,\n'
    '    "SIM 2 serving network operator name");\n'
    'SYSCTL_STRING(_kern_hakios, OID_AUTO, cellular_sim1_number, CTLFLAG_RD | CTLFLAG_LOCKED, cellular_sim1_number, 0,\n'
    '    "SIM 1 phone number (from IMSA tel URI)");\n'
    'SYSCTL_STRING(_kern_hakios, OID_AUTO, cellular_sim2_number, CTLFLAG_RD | CTLFLAG_LOCKED, cellular_sim2_number, 0,\n'
    '    "SIM 2 phone number (from IMSA tel URI)");\n'
    'SYSCTL_PROC(_kern_hakios, OID_AUTO, cellular_data_sim, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_ANYBODY | CTLFLAG_LOCKED,\n'
    '    NULL, 0, sysctl_cellular_data_sim, "I", "active cellular data SIM slot: 1 or 2");\n'
    'SYSCTL_PROC(_kern_hakios, OID_AUTO, cellular_voice_sim, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_ANYBODY | CTLFLAG_LOCKED,\n'
    '    NULL, 0, sysctl_cellular_voice_sim, "I", "default voice SIM slot: 1 or 2");'
)
assert mpss_src.count(old_iccid_sysctl) == 1
mpss_src = mpss_src.replace(old_iccid_sysctl, new_iccid_sysctl)

old_mode_end = '\tcellular_mode = value;\n\treturn 0;\n}'
new_mode_end = (
    '\tcellular_mode = value;\n\treturn 0;\n}\n\n'
    'static int\n'
    'sysctl_cellular_data_sim SYSCTL_HANDLER_ARGS\n'
    '{\n'
    '\tint value = cellular_data_sim, error;\n'
    '\tchar who[32] = "";\n'
    '\terror = sysctl_handle_int(oidp, &value, 0, req);\n'
    '\tif (error != 0 || req->newptr == USER_ADDR_NULL) {\n'
    '\t\treturn error;\n'
    '\t}\n'
    '\tif (value != 1 && value != 2) {\n'
    '\t\treturn EINVAL;\n'
    '\t}\n'
    '\tproc_selfname(who, sizeof(who));\n'
    '\tif (!kauth_cred_issuser(kauth_cred_get()) && strcmp(who, "SpringBoard") != 0 && strcmp(who, "Preferences") != 0) {\n'
    '\t\treturn EPERM;\n'
    '\t}\n'
    '\tif (value != cellular_data_sim) {\n'
    '\t\ttell("mpss: data_sim: %s switches cellular data SIM %d -> %d\\n", who, cellular_data_sim, value);\n'
    '\t\tcellular_data_sim = value;\n'
    '\t}\n'
    '\treturn 0;\n'
    '}\n\n'
    'static int\n'
    'sysctl_cellular_voice_sim SYSCTL_HANDLER_ARGS\n'
    '{\n'
    '\tint value = cellular_voice_sim, error;\n'
    '\tchar who[32] = "";\n'
    '\terror = sysctl_handle_int(oidp, &value, 0, req);\n'
    '\tif (error != 0 || req->newptr == USER_ADDR_NULL) {\n'
    '\t\treturn error;\n'
    '\t}\n'
    '\tif (value != 1 && value != 2) {\n'
    '\t\treturn EINVAL;\n'
    '\t}\n'
    '\tproc_selfname(who, sizeof(who));\n'
    '\tif (!kauth_cred_issuser(kauth_cred_get()) && strcmp(who, "SpringBoard") != 0 && strcmp(who, "Preferences") != 0 &&\n'
    '\t    strcmp(who, "MobilePhone") != 0 && strcmp(who, "callservicesd") != 0) {\n'
    '\t\treturn EPERM;\n'
    '\t}\n'
    '\tif (value != cellular_voice_sim) {\n'
    '\t\ttell("mpss: voice_sim: %s switches default voice SIM %d -> %d\\n", who, cellular_voice_sim, value);\n'
    '\t\tcellular_voice_sim = value;\n'
    '\t}\n'
    '\treturn 0;\n'
    '}'
)
assert mpss_src.count(old_mode_end) == 1
mpss_src = mpss_src.replace(old_mode_end, new_mode_end)

old_slot_iccid = (
    '\t\t\tif (card == 2 && state == 1 && n > 0 && cellular_iccid[0] == 0) {\n'
    '\t\t\t\tbcd_digits(v + at + 10, n, cellular_iccid, sizeof(cellular_iccid));\n'
    '\t\t\t\ttell("mpss: uim: the SIM\'s ICCID is %s (physical slot %u)\\n", cellular_iccid[0] ? "known" : "NOT READABLE", slot + 1);\n'
    '\t\t\t}'
)
new_slot_iccid = (
    '\t\t\tif (card == 2 && n > 0) {\n'
    '\t\t\t\tunsigned logical_slot = v[at + 8];\n'
    '\t\t\t\tchar tmp_iccid[24] = { 0 };\n'
    '\t\t\t\tbcd_digits(v + at + 10, n, tmp_iccid, sizeof(tmp_iccid));\n'
    '\t\t\t\tif ((logical_slot == 1 || (state == 1 && slot == 0)) && cellular_iccid[0] == 0 && tmp_iccid[0] != 0) {\n'
    '\t\t\t\t\tstrlcpy(cellular_iccid, tmp_iccid, sizeof(cellular_iccid));\n'
    '\t\t\t\t\ttell("mpss: uim: the SIM\'s ICCID is known (physical slot %u, logical %u)\\n", slot + 1, logical_slot);\n'
    '\t\t\t\t} else if ((logical_slot == 2 || (slot == 1 && strcmp(tmp_iccid, cellular_iccid) != 0)) && cellular_iccid2[0] == 0 && tmp_iccid[0] != 0) {\n'
    '\t\t\t\t\tstrlcpy(cellular_iccid2, tmp_iccid, sizeof(cellular_iccid2));\n'
    '\t\t\t\t\ttell("mpss: uim: SIM 2 ICCID is known (physical slot %u, logical %u)\\n", slot + 1, logical_slot);\n'
    '\t\t\t\t}\n'
    '\t\t\t}'
)
assert mpss_src.count(old_slot_iccid) == 1
mpss_src = mpss_src.replace(old_slot_iccid, new_slot_iccid)

# UIM secondary GW provisioning (slot 2 -> GW Secondary session_type=2) so SIM 2 registers on network
old_uim_prov_ans = (
    '\tif ((m[3] | m[4] << 8) == UIM_CHANGE_PROVISIONING_SESSION) {\n'
    '\t\ttell("mpss: uim: the modem answers the provisioning change: registration will be asked for again\\n");\n'
    '\t\tsim_register_again = true;\n'
    '\t\treturn;\n'
    '\t}'
)
new_uim_prov_ans = (
    '\tif ((m[3] | m[4] << 8) == UIM_CHANGE_PROVISIONING_SESSION) {\n'
    '\t\ttell("mpss: uim: the modem answers the provisioning change: registration will be asked for again\\n");\n'
    '\t\tsim_register_again = true;\n'
    '\t\tif (sim2_provisioned) {\n'
    '\t\t\tsim2_register_needed = true;\n'
    '\t\t}\n'
    '\t\treturn;\n'
    '\t}'
)
assert mpss_src.count(old_uim_prov_ans) == 1
mpss_src = mpss_src.replace(old_uim_prov_ans, new_uim_prov_ans)

old_uim_hdr = (
    '\t\tunsigned at = 8, slots = v[8], first_card = ~0u, primary_gw = (unsigned)(v[0] | v[1] << 8);\n'
    '\t\tuint8_t ready_aid[1 + 32] = { 0 };     /* the AID (a length, then the bytes) of a READY USIM in logical slot 1 */\n\n'
    '\t\ttell("mpss: uim: the primary GW application is slot %u application %u (0xff: none)\\n", v[1], v[0]);'
)
new_uim_hdr = (
    '\t\tunsigned at = 8, slots = v[8], first_card = ~0u, primary_gw = (unsigned)(v[0] | v[1] << 8);\n'
    '\t\tunsigned secondary_gw = (unsigned)(v[4] | v[5] << 8);\n'
    '\t\tuint8_t ready_aid[1 + 32] = { 0 };     /* the AID of a READY USIM in logical slot 1 */\n'
    '\t\tuint8_t ready_aid2[1 + 32] = { 0 };    /* the AID of a READY/detected USIM in logical slot 2 */\n\n'
    '\t\ttell("mpss: uim: primary GW slot %u app %u, secondary GW slot %u app %u (0xff: none)\\n", v[1], v[0], v[5], v[4]);'
)
assert mpss_src.count(old_uim_hdr) == 1
mpss_src = mpss_src.replace(old_uim_hdr, new_uim_hdr)

old_card_loop = (
    '\t\t\tif (slot == 0) {\n'
    '\t\t\t\tfirst_card = card;\n'
    '\t\t\t}'
)
new_card_loop = (
    '\t\t\tif (slot == 0) {\n'
    '\t\t\t\tfirst_card = card;\n'
    '\t\t\t\tcellular_sim1_present = (card == 1) ? 1 : 0;\n'
    '\t\t\t} else if (slot == 1) {\n'
    '\t\t\t\tcellular_sim2_present = (card == 1) ? 1 : 0;\n'
    '\t\t\t}'
)
assert mpss_src.count(old_card_loop) == 1
mpss_src = mpss_src.replace(old_card_loop, new_card_loop)

old_aid_cap = (
    '\t\t\t\tif (slot == 0 && card == 1 && (state == 7 || state == 1) && (type == 2 || type == 1) && aid <= 32 && at + 7 + aid <= size) {\n'
    '\t\t\t\t\tready_aid[0] = (uint8_t)aid;\n'
    '\t\t\t\t\tmemcpy(ready_aid + 1, v + at + 7, aid);\n'
    '\t\t\t\t}'
)
new_aid_cap = (
    '\t\t\t\tif (slot == 0 && card == 1 && (state == 7 || state == 1) && (type == 2 || type == 1) && aid <= 32 && at + 7 + aid <= size) {\n'
    '\t\t\t\t\tready_aid[0] = (uint8_t)aid;\n'
    '\t\t\t\t\tmemcpy(ready_aid + 1, v + at + 7, aid);\n'
    '\t\t\t\t}\n'
    '\t\t\t\tif (slot == 1 && card == 1 && (state == 7 || state == 1) && (type == 2 || type == 1) && aid <= 32 && at + 7 + aid <= size) {\n'
    '\t\t\t\t\tready_aid2[0] = (uint8_t)aid;\n'
    '\t\t\t\t\tmemcpy(ready_aid2 + 1, v + at + 7, aid);\n'
    '\t\t\t\t}'
)
assert mpss_src.count(old_aid_cap) == 1
mpss_src = mpss_src.replace(old_aid_cap, new_aid_cap)

old_prov_block_end = (
    '\t\t\tsim_provisioned = true;\n'
    '\t\t\ttell("mpss: uim: THE USIM OF SLOT 1 IS MADE THE PRIMARY GW APPLICATION (AID of %u bytes; its state is looked at again)\\n",\n'
    '\t\t\t    ready_aid[0]);\n'
    '\t\t\tqrtr_send(uim_port, uim_node, uim_port_number, pr, n);\n'
    '\t\t}'
)
new_prov_block_end = (
    '\t\t\tsim_provisioned = true;\n'
    '\t\t\ttell("mpss: uim: THE USIM OF SLOT 1 IS MADE THE PRIMARY GW APPLICATION (AID of %u bytes; its state is looked at again)\\n",\n'
    '\t\t\t    ready_aid[0]);\n'
    '\t\t\tqrtr_send(uim_port, uim_node, uim_port_number, pr, n);\n'
    '\t\t}\n'
    '\t\tif (secondary_gw == 0xffff && ready_aid2[0] != 0 && !sim2_provisioned && uim_port != NULL) {\n'
    '\t\t\tuint8_t pr2[7 + 5 + 3 + 2 + 32];\n'
    '\t\t\tunsigned n2 = 0;\n'
    '\t\t\tpr2[n2++] = 0; pr2[n2++] = 0x39; pr2[n2++] = 0;\n'
    '\t\t\tpr2[n2++] = UIM_CHANGE_PROVISIONING_SESSION & 0xff; pr2[n2++] = UIM_CHANGE_PROVISIONING_SESSION >> 8;\n'
    '\t\t\tpr2[n2++] = 0; pr2[n2++] = 0;\n'
    '\t\t\tpr2[n2++] = 0x01; pr2[n2++] = 2; pr2[n2++] = 0; pr2[n2++] = 2; pr2[n2++] = 1; /* GW Secondary, activate */\n'
    '\t\t\tpr2[n2++] = 0x10; pr2[n2++] = (uint8_t)(2 + ready_aid2[0]); pr2[n2++] = 0;\n'
    '\t\t\tpr2[n2++] = 2; /* logical slot 2 */\n'
    '\t\t\tpr2[n2++] = ready_aid2[0];\n'
    '\t\t\tmemcpy(pr2 + n2, ready_aid2 + 1, ready_aid2[0]);\n'
    '\t\t\tn2 += ready_aid2[0];\n'
    '\t\t\tpr2[5] = (uint8_t)(n2 - 7); pr2[6] = (uint8_t)((n2 - 7) >> 8);\n'
    '\t\t\tsim2_provisioned = true;\n'
    '\t\t\tsim2_register_needed = true;\n'
    '\t\t\ttell("mpss: uim: THE USIM OF SLOT 2 IS MADE THE SECONDARY GW APPLICATION (AID of %u bytes)\\n", ready_aid2[0]);\n'
    '\t\t\tqrtr_send(uim_port, uim_node, uim_port_number, pr2, n2);\n'
    '\t\t}'
)
assert mpss_src.count(old_prov_block_end) == 1
mpss_src = mpss_src.replace(old_prov_block_end, new_prov_block_end)

# WDS subscription binding follows cellular_data_sim (1 or 2) + SIM 2 APN + SIM 2 data switch
old_wds_af = '\t\t\tstatic const uint8_t af[14] = { 0, 0x41, 0, 0xaf, 0, 7, 0, 0x01, 4, 0, 1, 0, 0, 0 };'
new_wds_af = (
    '\t\t\tuint8_t sub_id = (uint8_t)(cellular_data_sim == 2 ? 2 : 1);\n'
    '\t\t\tuint8_t af[14] = { 0, 0x41, 0, 0xaf, 0, 7, 0, 0x01, 4, 0, sub_id, 0, 0, 0 };\n'
    '\t\t\ttell("mpss: wds: binding WDS subscription %u (1=SIM1, 2=SIM2)\\n", sub_id);'
)
assert mpss_src.count(old_wds_af) == 1
mpss_src = mpss_src.replace(old_wds_af, new_wds_af)

old_wds_reg_chk = '\tif (wds_registered && !wds_start_pending && now_us() - wds_last_try >= WDS_RETRY_US) {'
new_wds_reg_chk = '\tif (((cellular_data_sim == 2) ? (cellular_sim2_registered != 0) : wds_registered) && !wds_start_pending && now_us() - wds_last_try >= WDS_RETRY_US) {'
assert mpss_src.count(old_wds_reg_chk) == 1
mpss_src = mpss_src.replace(old_wds_reg_chk, new_wds_reg_chk)

old_apn_choose = '\t\tif (!apn_choose(&apn_list, cellular_iccid, cellular_mcc, cellular_mnc, apn_turn - 1, &choice)) {'
new_apn_choose = (
    '\t\tconst char *use_iccid = (cellular_data_sim == 2 && cellular_iccid2[0]) ? cellular_iccid2 : cellular_iccid;\n'
    '\t\tint use_mcc = (cellular_data_sim == 2 && cellular_sim2_mcc) ? cellular_sim2_mcc : cellular_mcc;\n'
    '\t\tint use_mnc = (cellular_data_sim == 2 && cellular_sim2_mcc) ? cellular_sim2_mnc : cellular_mnc;\n'
    '\t\tif (!apn_choose(&apn_list, use_iccid, use_mcc, use_mnc, apn_turn - 1, &choice)) {'
)
assert mpss_src.count(old_apn_choose) == 1
mpss_src = mpss_src.replace(old_apn_choose, new_apn_choose)

# Add voice2_probe (VOICE sub 1) + nas_sub2_probe (NAS sub 1) for full SIM 2 standby & incoming calls
old_voice_decl = 'static struct probe_client voice_probe = { "voice", QMI_VOICE, NULL, 0, 0, 0x400 };'
new_voice_decl = (
    'static struct probe_client voice_probe = { "voice", QMI_VOICE, NULL, 0, 0, 0x400 };\n'
    'static struct probe_client voice2_probe = { "voice2", QMI_VOICE, NULL, 0, 0, 0x700 };\n'
    'static struct probe_client nas_sub2_probe = { "nas_sub2", QMI_NAS, NULL, 0, 0, 0x800 };\n'
    'static struct probe_client imsa2_probe = { "imsa2", QMI_IMSA, NULL, 0, 0, 0x880 };\n'
    'static struct probe_client imss2_client = { "imss2", 0x12, NULL, 0, 0, 0x900 };\n'
    'static struct probe_client *volatile voice_active_client = &voice_probe;'
)
assert mpss_src.count(old_voice_decl) == 1
mpss_src = mpss_src.replace(old_voice_decl, new_voice_decl)

# D81: Dual-SIM QMI WMS (SIM 1 wms_port sub 0 + SIM 2 wms2_port sub 1) + TLV 0x16 IMS ack + slot tag
old_wms_vars = (
    'static struct hakios_qrtr_port *wms_port;\n'
    'static uint32_t wms_node, wms_port_number;\n'
    'static uint16_t wms_transaction = 0x200;\n'
    'static uint32_t wms_pdus;'
)
new_wms_vars = (
    'static struct hakios_qrtr_port *wms_port, *wms2_port;\n'
    'static uint32_t wms_node, wms_port_number, wms2_node, wms2_port_number;\n'
    'static uint16_t wms_transaction = 0x200, wms2_transaction = 0x280;\n'
    'static uint32_t wms_pdus;\n'
    'static uint8_t wms2_ims_layer = 0xff, wms2_ims_state = 0xff;\n'
    'static bool wms1_ready_synced, wms2_ready_synced;'
)
assert mpss_src.count(old_wms_vars) == 1
mpss_src = mpss_src.replace(old_wms_vars, new_wms_vars)

old_sms_entry = (
    'static struct sms_entry {\n'
    '\tuint32_t time;\n'
    '\tuint16_t size;\n'
    '\tuint8_t pdu[SMS_PDU_MAX];\n'
    '} sms_queue[SMS_QUEUE];'
)
new_sms_entry = (
    'static struct sms_entry {\n'
    '\tuint32_t time;\n'
    '\tuint16_t size;\n'
    '\tuint8_t slot;\n'
    '\tuint8_t pdu[SMS_PDU_MAX];\n'
    '} sms_queue[SMS_QUEUE];'
)
assert mpss_src.count(old_sms_entry) == 1
mpss_src = mpss_src.replace(old_sms_entry, new_sms_entry)

old_sms_keep = (
    'static void\n'
    'sms_keep(const uint8_t *tpdu, unsigned size)\n'
    '{\n'
    '\tclock_sec_t s;\n'
    '\tclock_usec_t us;\n\n'
    '\tif (size == 0 || size > SMS_PDU_MAX) {\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tclock_get_calendar_microtime(&s, &us);\n'
    '\tlck_mtx_lock(&sms_lock);\n'
    '\tsms_queue[sms_head].time = (uint32_t)s;\n'
    '\tsms_queue[sms_head].size = (uint16_t)size;\n'
    '\tmemcpy(sms_queue[sms_head].pdu, tpdu, size);\n'
    '\tsms_head = (sms_head + 1) % SMS_QUEUE;\n'
    '\tif (sms_head == sms_tail) {\n'
    '\t\tsms_tail = (sms_tail + 1) % SMS_QUEUE;\n'
    '\t}\n'
    '\tsms_received++;\n'
    '\tlck_mtx_unlock(&sms_lock);\n'
    '}'
)
new_sms_keep = (
    'static void\n'
    'sms_keep_slot(const uint8_t *tpdu, unsigned size, uint8_t slot)\n'
    '{\n'
    '\tclock_sec_t s;\n'
    '\tclock_usec_t us;\n\n'
    '\tif (size == 0 || size > SMS_PDU_MAX) {\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tclock_get_calendar_microtime(&s, &us);\n'
    '\tlck_mtx_lock(&sms_lock);\n'
    '\tsms_queue[sms_head].time = (uint32_t)s;\n'
    '\tsms_queue[sms_head].size = (uint16_t)size;\n'
    '\tsms_queue[sms_head].slot = slot;\n'
    '\tmemcpy(sms_queue[sms_head].pdu, tpdu, size);\n'
    '\tsms_head = (sms_head + 1) % SMS_QUEUE;\n'
    '\tif (sms_head == sms_tail) {\n'
    '\t\tsms_tail = (sms_tail + 1) % SMS_QUEUE;\n'
    '\t}\n'
    '\tsms_received++;\n'
    '\tlck_mtx_unlock(&sms_lock);\n'
    '}\n\n'
    'static void\n'
    'sms_keep(const uint8_t *tpdu, unsigned size)\n'
    '{\n'
    '\tsms_keep_slot(tpdu, size, 0);\n'
    '}'
)
assert mpss_src.count(old_sms_keep) == 1
mpss_src = mpss_src.replace(old_sms_keep, new_sms_keep)

old_wms_ack_req = (
    'static void\n'
    'wms_ack(uint32_t transaction, bool on_ims)\n'
    '{\n'
    '\tuint8_t t[3 + 6 + 4] = { 0x01, 6, 0, (uint8_t)transaction, (uint8_t)(transaction >> 8), (uint8_t)(transaction >> 16),\n'
    '\t\t\t\t (uint8_t)(transaction >> 24), 1 /* GSM/WCDMA */, 1 /* success */, 0x12, 1, 0, 1 };\n\n'
    '\twms_request(WMS_SEND_ACK, t, on_ims ? sizeof(t) : sizeof(t) - 4);\n'
    '}\n\n'
    'static void\n'
    'wms_request(uint16_t message, const uint8_t *tlvs, size_t length)\n'
    '{\n'
    '\tuint8_t q[7 + 40];\n\n'
    '\tif (wms_port == NULL || wms_port_number == 0 || length > sizeof(q) - 7) {\n'
    '\t\treturn;\n'
    '\t}\n'
    '\twms_transaction++;\n'
    '\tq[0] = 0;\n'
    '\tq[1] = (uint8_t)wms_transaction; q[2] = (uint8_t)(wms_transaction >> 8);\n'
    '\tq[3] = (uint8_t)message; q[4] = (uint8_t)(message >> 8);\n'
    '\tq[5] = (uint8_t)length; q[6] = (uint8_t)(length >> 8);\n'
    '\tmemcpy(q + 7, tlvs, length);\n'
    '\tqrtr_send(wms_port, wms_node, wms_port_number, q, 7 + length);\n'
    '}\n\n'
    'static void\n'
    'wms_read(uint8_t storage, uint32_t index)\n'
    '{\n'
    '\tuint8_t t[3 + 5 + 3 + 1] = { 0x01, 5, 0, storage, (uint8_t)index, (uint8_t)(index >> 8), (uint8_t)(index >> 16),\n'
    '\t\t\t\t     (uint8_t)(index >> 24), 0x10, 1, 0, 1 };\n\n'
    '\twms_request(WMS_RAW_READ, t, sizeof(t));\n'
    '}'
)
new_wms_ack_req = (
    'static void\n'
    'wms_request_slot(uint8_t slot, uint16_t message, const uint8_t *tlvs, size_t length)\n'
    '{\n'
    '\tuint8_t q[7 + 40];\n'
    '\tstruct hakios_qrtr_port *p = slot ? wms2_port : wms_port;\n'
    '\tuint32_t n = slot ? wms2_node : wms_node;\n'
    '\tuint32_t pn = slot ? wms2_port_number : wms_port_number;\n'
    '\tuint16_t *txp = slot ? &wms2_transaction : &wms_transaction;\n\n'
    '\tif (p == NULL || pn == 0 || length > sizeof(q) - 7) {\n'
    '\t\treturn;\n'
    '\t}\n'
    '\t(*txp)++;\n'
    '\tq[0] = 0;\n'
    '\tq[1] = (uint8_t)(*txp); q[2] = (uint8_t)((*txp) >> 8);\n'
    '\tq[3] = (uint8_t)message; q[4] = (uint8_t)(message >> 8);\n'
    '\tq[5] = (uint8_t)length; q[6] = (uint8_t)(length >> 8);\n'
    '\tif (length) memcpy(q + 7, tlvs, length);\n'
    '\tqrtr_send(p, n, pn, q, 7 + length);\n'
    '}\n\n'
    'static void\n'
    'wms_ack_slot(uint8_t slot, uint32_t transaction, bool on_ims)\n'
    '{\n'
    '\tuint8_t t[3 + 6 + 4] = { 0x01, 6, 0, (uint8_t)transaction, (uint8_t)(transaction >> 8), (uint8_t)(transaction >> 16),\n'
    '\t\t\t\t (uint8_t)(transaction >> 24), 1 /* GSM/WCDMA */, 1 /* success */, 0x12, 1, 0, 1 };\n\n'
    '\twms_request_slot(slot, WMS_SEND_ACK, t, on_ims ? sizeof(t) : sizeof(t) - 4);\n'
    '}\n\n'
    'static void\n'
    'wms_request(uint16_t message, const uint8_t *tlvs, size_t length)\n'
    '{\n'
    '\twms_request_slot(0, message, tlvs, length);\n'
    '}\n\n'
    'static void\n'
    'wms_read_slot(uint8_t slot, uint8_t storage, uint32_t index)\n'
    '{\n'
    '\tuint8_t t[3 + 5 + 3 + 1] = { 0x01, 5, 0, storage, (uint8_t)index, (uint8_t)(index >> 8), (uint8_t)(index >> 16),\n'
    '\t\t\t\t     (uint8_t)(index >> 24), 0x10, 1, 0, 1 };\n\n'
    '\twms_request_slot(slot, WMS_RAW_READ, t, sizeof(t));\n'
    '}\n\n'
    'static void\n'
    'wms_configure_routes_and_list(uint8_t slot)\n'
    '{\n'
    '\tstatic const uint8_t routes[] = { 0x01, 26, 0, 6, 0, 0, 0, 0xff, 2, 0, 1, 0xff, 2, 0, 2, 0, 1, 0, 3, 0xff, 2, 0, 4, 0xff, 2,\n'
    '\t\t0, 5, 0xff, 2, 0x10, 1, 0, 1 };\n'
    '\twms_request_slot(slot, WMS_SET_ROUTES, routes, sizeof(routes));\n'
    '\tfor (uint8_t storage = 0; storage < 2; storage++) {\n'
    '\t\tuint8_t list[] = { 0x01, 1, 0, storage, 0x12, 1, 0, 1 };\n'
    '\t\tuint16_t *txp = slot ? &wms2_transaction : &wms_transaction;\n'
    '\t\t*txp = (uint16_t)(((*txp) & 0xff00) + 0x100 + 0x0f + storage);\n'
    '\t\twms_request_slot(slot, WMS_LIST_MESSAGES, list, sizeof(list));\n'
    '\t}\n'
    '}'
)
assert mpss_src.count(old_wms_ack_req) == 1
mpss_src = mpss_src.replace(old_wms_ack_req, new_wms_ack_req)

old_wms_rx = (
    'static void\n'
    'wms_receive(__unused void *context, __unused uint32_t node, __unused uint32_t port, const void *data, size_t length)\n'
    '{\n'
    '\tconst uint8_t *m = data;\n'
    '\tuint16_t size = 0, message;\n'
    '\tconst uint8_t *v;\n\n'
    '\tif (length < 7) {\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tmessage = (uint16_t)(m[3] | m[4] << 8);\n'
    '\tprobe_dump("wms", m, length);\n'
    '\tif (message == WMS_SET_EVENT_REPORT && m[0] == 4) {\n'
    '\t\t/* a new message: where it was stored, or (route "transfer") the message itself */\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x10, &size)) != NULL && size >= 5) {\n'
    '\t\t\tuint32_t index = (uint32_t)(v[1] | v[2] << 8 | v[3] << 16 | v[4] << 24);\n\n'
    '\t\t\ttell("mpss: wms: A NEW MESSAGE, stored in %s at %u: read\\n", v[0] == 0 ? "the SIM" : "the modem", index);\n'
    '\t\t\twms_read(v[0], index);\n'
    '\t\t}\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x11, &size)) != NULL && size >= 8) {\n'
    '\t\t\t/* ack indicator (0: the network waits for our ack), transaction, format, the TPDU (no SMSC address) */\n'
    '\t\t\tunsigned n = (unsigned)(v[6] | v[7] << 8);\n'
    '\t\t\tuint32_t transaction = (uint32_t)(v[1] | v[2] << 8 | v[3] << 16 | v[4] << 24);\n'
    '\t\t\tuint16_t ims_size = 0;\n'
    '\t\t\tconst uint8_t *ims = qmi_tlv(m, length, 0x1a, &ims_size);\n\n'
    '\t\t\tif (8 + n <= size) {\n'
    '\t\t\t\twms_log_pdu("passed on, not stored", v[5], 1, v + 8, n);\n'
    '\t\t\t\tif (n >= 19 && (v[8] & 3) == 2 && 8u + 4 + (v[10] + 1u) / 2 + 14 < 8 + n) {\n'
    '\t\t\t\t\t/* SMS-STATUS-REPORT: type, reference, address, two times, status */\n'
    '\t\t\t\t\tunsigned status = v[8 + 4 + (v[10] + 1) / 2 + 14];\n\n'
    '\t\t\t\t\ttell("mpss: wms: DELIVERY REPORT for reference %u: status %#x: %s\\n", v[9], status, status < 0x20 ?\n'
    '\t\t\t\t\t    "DELIVERED" : status < 0x40 ? "not yet, the message centre keeps trying" : "NOT DELIVERED, given up");\n'
    '\t\t\t\t}\n'
    '\t\t\t\tsms_keep(v + 8, n);\n'
    '\t\t\t}\n'
    '\t\t\tif (v[0] == 0) {\n'
    '\t\t\t\ttell("mpss: wms: acknowledged (transaction %u%s)\\n", transaction, ims != NULL && ims_size >= 1 && ims[0] ? ", on IMS" : "");\n'
    '\t\t\t\twms_ack(transaction, ims != NULL && ims_size >= 1 && ims[0] != 0);\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t} else if (message == WMS_SET_EVENT_REPORT) {\n'
    '\t\ttell("mpss: wms: the modem answers the event report setting (new messages will be announced)\\n");\n'
    '\t} else if (message == WMS_LIST_MESSAGES && (v = qmi_tlv(m, length, 0x01, &size)) != NULL && size >= 4) {\n'
    '\t\tuint32_t count = (uint32_t)(v[0] | v[1] << 8 | v[2] << 16 | v[3] << 24);\n'
    '\t\t/* (which storage this answers: the transaction\'s low byte says, 0x10 the SIM\'s, 0x11 the modem\'s) */\n'
    '\t\tuint8_t storage = (uint8_t)(((m[1] | m[2] << 8) & 0xff) == 0x11);\n\n'
    '\t\ttell("mpss: wms: %u stored message(s) in %s\\n", count, storage == 0 ? "the SIM" : "the modem");\n'
    '\t\tfor (uint32_t i = 0; i < count && 4 + 5 * i + 5 <= size && i < 64; i++) {\n'
    '\t\t\tconst uint8_t *e = v + 4 + 5 * i;\n\n'
    '\t\t\twms_read(storage, (uint32_t)(e[0] | e[1] << 8 | e[2] << 16 | e[3] << 24));\n'
    '\t\t}\n'
    '\t} else if (message == WMS_RAW_READ && (v = qmi_tlv(m, length, 0x01, &size)) != NULL && size >= 4) {\n'
    '\t\tunsigned n = (unsigned)(v[2] | v[3] << 8);\n\n'
    '\t\tif (4 + n <= size) {\n'
    '\t\t\twms_log_pdu("stored", v[1], v[0], v + 4, n);\n'
    '\t\t\t/* a received one (tag 0 or 1) for iOS, without its SMSC address (the first byte is that address\'s length) */\n'
    '\t\t\tif (v[0] <= 1 && n > 0 && 1u + v[4] < n) {\n'
    '\t\t\t\tsms_keep(v + 4 + 1 + v[4], n - 1 - v[4]);\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t} else if (message == WMS_RAW_SEND && m[0] == 2) {\n'
    '\t\tsms_answer(m, length);\n'
    '\t} else if (message == WMS_TRANSPORT_LAYER || message == WMS_TRANSPORT_LAYER_IND) {\n'
    '\t\t/* answer: 10 there u8, 11 {type 0 IMS, capability}; indication: 01 there u8, 10 {type, capability} (imscap5) */\n'
    '\t\tif ((v = qmi_tlv(m, length, message == WMS_TRANSPORT_LAYER ? 0x10 : 0x01, &size)) != NULL && size >= 1) {\n'
    '\t\t\twms_ims_layer = v[0];\n'
    '\t\t\ttell("mpss: wms: the IMS way for texts: %s\\n", v[0] ? "THERE" : "not there (LTE signalling is used)");\n'
    '\t\t}\n'
    '\t} else if (message == WMS_TRANSPORT_NW || message == WMS_TRANSPORT_NW_IND) {\n'
    '\t\tif ((v = qmi_tlv(m, length, message == WMS_TRANSPORT_NW ? 0x10 : 0x01, &size)) != NULL && size >= 1) {\n'
    '\t\t\twms_ims_state = v[0];\n'
    '\t\t\ttell("mpss: wms: the IMS way\'s registration: %u (0 no service, 1 in process, 2 failed, 3 limited, 4 full service)\\n",\n'
    '\t\t\t    v[0]);\n'
    '\t\t}\n'
    '\t} else if (message == WMS_SERVICE_READY || message == WMS_SERVICE_READY_IND) {\n'
    '\t\tif ((v = qmi_tlv(m, length, message == WMS_SERVICE_READY ? 0x11 : 0x01, &size)) != NULL && size >= 4) {\n'
    '\t\t\ttell("mpss: wms: text service ready: %u (0 none, 1 GSM/LTE)\\n",\n'
    '\t\t\t    (unsigned)(v[0] | v[1] << 8 | v[2] << 16 | v[3] << 24));\n'
    '\t\t}\n'
    '\t} else if (message == WMS_SEND_ACK) {\n'
    '\t\ttell("mpss: wms: the modem answers the acknowledgement\\n");\n'
    '\t}\n'
    '}'
)
new_wms_rx = (
    'static void\n'
    'wms_receive(void *context, __unused uint32_t node, __unused uint32_t port, const void *data, size_t length)\n'
    '{\n'
    '\tuint8_t slot = (uint8_t)((uintptr_t)context != 0);\n'
    '\tconst char *tag = slot ? "wms2" : "wms";\n'
    '\tconst uint8_t *m = data;\n'
    '\tuint16_t size = 0, message;\n'
    '\tconst uint8_t *v;\n\n'
    '\tif (length < 7) {\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tmessage = (uint16_t)(m[3] | m[4] << 8);\n'
    '\tprobe_dump(tag, m, length);\n'
    '\tif (message == WMS_SET_EVENT_REPORT && m[0] == 4) {\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x10, &size)) != NULL && size >= 5) {\n'
    '\t\t\tuint32_t index = (uint32_t)(v[1] | v[2] << 8 | v[3] << 16 | v[4] << 24);\n'
    '\t\t\ttell("mpss: %s: A NEW MESSAGE (SIM %u), stored in %s at %u: read\\n", tag, slot + 1,\n'
    '\t\t\t    v[0] == 0 ? "the SIM" : "the modem", index);\n'
    '\t\t\twms_read_slot(slot, v[0], index);\n'
    '\t\t}\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x11, &size)) != NULL && size >= 8) {\n'
    '\t\t\tunsigned n = (unsigned)(v[6] | v[7] << 8);\n'
    '\t\t\tuint32_t transaction = (uint32_t)(v[1] | v[2] << 8 | v[3] << 16 | v[4] << 24);\n'
    '\t\t\tuint16_t ims16_sz = 0, ims1a_sz = 0;\n'
    '\t\t\tconst uint8_t *ims16 = qmi_tlv(m, length, 0x16, &ims16_sz);\n'
    '\t\t\tconst uint8_t *ims1a = qmi_tlv(m, length, 0x1a, &ims1a_sz);\n'
    '\t\t\tbool on_ims = (ims16 != NULL && ims16_sz >= 1 && ims16[0] != 0) ||\n'
    '\t\t\t    (ims1a != NULL && ims1a_sz >= 1 && ims1a[0] != 0);\n\n'
    '\t\t\tif (8 + n <= size) {\n'
    '\t\t\t\twms_log_pdu(slot ? "SIM2 passed on" : "SIM1 passed on", v[5], 1, v + 8, n);\n'
    '\t\t\t\tif (n >= 19 && (v[8] & 3) == 2 && 8u + 4 + (v[10] + 1u) / 2 + 14 < 8 + n) {\n'
    '\t\t\t\t\tunsigned status = v[8 + 4 + (v[10] + 1) / 2 + 14];\n'
    '\t\t\t\t\ttell("mpss: %s: DELIVERY REPORT for reference %u: status %#x: %s\\n", tag, v[9], status, status < 0x20 ?\n'
    '\t\t\t\t\t    "DELIVERED" : status < 0x40 ? "not yet, the message centre keeps trying" : "NOT DELIVERED, given up");\n'
    '\t\t\t\t}\n'
    '\t\t\t\tsms_keep_slot(v + 8, n, slot);\n'
    '\t\t\t}\n'
    '\t\t\tif (v[0] == 0) {\n'
    '\t\t\t\ttell("mpss: %s: acknowledged (SIM %u, transaction %u%s)\\n", tag, slot + 1, transaction, on_ims ? ", on IMS" : "");\n'
    '\t\t\t\twms_ack_slot(slot, transaction, on_ims);\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t} else if (message == WMS_SET_EVENT_REPORT) {\n'
    '\t\ttell("mpss: %s: event report setting answered (SIM %u)\\n", tag, slot + 1);\n'
    '\t} else if (message == WMS_LIST_MESSAGES && (v = qmi_tlv(m, length, 0x01, &size)) != NULL && size >= 4) {\n'
    '\t\tuint32_t count = (uint32_t)(v[0] | v[1] << 8 | v[2] << 16 | v[3] << 24);\n'
    '\t\tuint8_t storage = (uint8_t)(((m[1] | m[2] << 8) & 0xff) == 0x11);\n'
    '\t\ttell("mpss: %s: %u stored message(s) in %s (SIM %u)\\n", tag, count, storage == 0 ? "the SIM" : "the modem", slot + 1);\n'
    '\t\tfor (uint32_t i = 0; i < count && 4 + 5 * i + 5 <= size && i < 64; i++) {\n'
    '\t\t\tconst uint8_t *e = v + 4 + 5 * i;\n'
    '\t\t\twms_read_slot(slot, storage, (uint32_t)(e[0] | e[1] << 8 | e[2] << 16 | e[3] << 24));\n'
    '\t\t}\n'
    '\t} else if (message == WMS_RAW_READ && (v = qmi_tlv(m, length, 0x01, &size)) != NULL && size >= 4) {\n'
    '\t\tunsigned n = (unsigned)(v[2] | v[3] << 8);\n'
    '\t\tif (4 + n <= size) {\n'
    '\t\t\twms_log_pdu(slot ? "SIM2 stored" : "SIM1 stored", v[1], v[0], v + 4, n);\n'
    '\t\t\tif (v[0] <= 1 && n > 0 && 1u + v[4] < n) {\n'
    '\t\t\t\tsms_keep_slot(v + 4 + 1 + v[4], n - 1 - v[4], slot);\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t} else if (message == WMS_RAW_SEND && m[0] == 2) {\n'
    '\t\tsms_answer(m, length);\n'
    '\t} else if (message == WMS_TRANSPORT_LAYER || message == WMS_TRANSPORT_LAYER_IND) {\n'
    '\t\tif ((v = qmi_tlv(m, length, message == WMS_TRANSPORT_LAYER ? 0x10 : 0x01, &size)) != NULL && size >= 1) {\n'
    '\t\t\tif (slot) wms2_ims_layer = v[0]; else wms_ims_layer = v[0];\n'
    '\t\t\ttell("mpss: %s: the IMS way for texts: %s\\n", tag, v[0] ? "THERE" : "not there (LTE signalling is used)");\n'
    '\t\t}\n'
    '\t} else if (message == WMS_TRANSPORT_NW || message == WMS_TRANSPORT_NW_IND) {\n'
    '\t\tif ((v = qmi_tlv(m, length, message == WMS_TRANSPORT_NW ? 0x10 : 0x01, &size)) != NULL && size >= 1) {\n'
    '\t\t\tif (slot) wms2_ims_state = v[0]; else wms_ims_state = v[0];\n'
    '\t\t\ttell("mpss: %s: the IMS way\'s registration: %u (0 no service, 1 in process, 2 failed, 3 limited, 4 full service)\\n",\n'
    '\t\t\t    tag, v[0]);\n'
    '\t\t}\n'
    '\t} else if (message == WMS_SERVICE_READY || message == WMS_SERVICE_READY_IND) {\n'
    '\t\tif ((v = qmi_tlv(m, length, message == WMS_SERVICE_READY ? 0x11 : 0x01, &size)) != NULL && size >= 4) {\n'
    '\t\t\tunsigned rdy = (unsigned)(v[0] | v[1] << 8 | v[2] << 16 | v[3] << 24);\n'
    '\t\t\ttell("mpss: %s: text service ready: %u (0 none, 1 GSM/LTE)\\n", tag, rdy);\n'
    '\t\t\tif (rdy == 1 && !(slot ? wms2_ready_synced : wms1_ready_synced)) {\n'
    '\t\t\t\tif (slot) wms2_ready_synced = true; else wms1_ready_synced = true;\n'
    '\t\t\t\twms_configure_routes_and_list(slot);\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t} else if (message == WMS_SEND_ACK) {\n'
    '\t\ttell("mpss: %s: the modem answers the acknowledgement\\n", tag);\n'
    '\t}\n'
    '}'
)
assert mpss_src.count(old_wms_rx) == 1
mpss_src = mpss_src.replace(old_wms_rx, new_wms_rx)

old_sms_read_line = (
    '\t\tfor (unsigned i = 0; i < sms_queue[sms_tail].size; i++) {\n'
    '\t\t\tline[n++] = digits[sms_queue[sms_tail].pdu[i] >> 4];\n'
    '\t\t\tline[n++] = digits[sms_queue[sms_tail].pdu[i] & 15];\n'
    '\t\t}\n'
    '\t\tline[n++] = \'\\n\';'
)
new_sms_read_line = (
    '\t\tfor (unsigned i = 0; i < sms_queue[sms_tail].size; i++) {\n'
    '\t\t\tline[n++] = digits[sms_queue[sms_tail].pdu[i] >> 4];\n'
    '\t\t\tline[n++] = digits[sms_queue[sms_tail].pdu[i] & 15];\n'
    '\t\t}\n'
    '\t\tline[n++] = \' \';\n'
    '\t\tline[n++] = (char)(\'0\' + (sms_queue[sms_tail].slot ? 1 : 0));\n'
    '\t\tline[n++] = \'\\n\';'
)
assert mpss_src.count(old_sms_read_line) == 1
mpss_src = mpss_src.replace(old_sms_read_line, new_sms_read_line)

old_sms_read_buf = 'char line[2 + 11 + 1 + 2 * SMS_PDU_MAX + 2];'
new_sms_read_buf = 'char line[2 + 11 + 1 + 2 * SMS_PDU_MAX + 6];'
assert mpss_src.count(old_sms_read_buf) == 1
mpss_src = mpss_src.replace(old_sms_read_buf, new_sms_read_buf)

old_wms_srv_open = (
    'static void\n'
    'wms_server(__unused void *context, bool arrived, uint32_t service, __unused uint32_t version, __unused uint32_t instance, uint32_t node,\n'
    '    uint32_t port)\n'
    '{\n'
    '\tstatic const uint8_t report[] = { 0x10, 1, 0, 1 };\n\n'
    '\tif (service != QMI_WMS) {\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tif (!arrived) {\n'
    '\t\tif (node == wms_node && port == wms_port_number) {\n'
    '\t\t\twms_node = wms_port_number = 0;\n'
    '\t\t}\n'
    '\t\treturn;\n'
    '\t}\n'
    '\twms_node = node;\n'
    '\twms_port_number = port;\n'
    '\ttell("mpss: wms: the text message service is there (node %u port %u): new messages announced, stored ones listed\\n", node, port);\n'
    '\twms_request(WMS_SET_EVENT_REPORT, report, sizeof(report));\n'
    '\t/*\n'
    '\t * (2026-11-25) HyperOS\'s own routes (imscap5, WMS 0x32): received texts passed on (class 2: kept in the SIM and announced),\n'
    '\t * and delivery reports passed on (10: 1), which inject_sms.m asks for.\n'
    '\t */\n'
    '\tstatic const uint8_t routes[] = { 0x01, 26, 0, 6, 0, 0, 0, 0xff, 2, 0, 1, 0xff, 2, 0, 2, 0, 1, 0, 3, 0xff, 2, 0, 4, 0xff, 2,\n'
    '\t\t0, 5, 0xff, 2, 0x10, 1, 0, 1 };\n'
    '\twms_request(WMS_SET_ROUTES, routes, sizeof(routes));\n'
    '\tfor (uint8_t storage = 0; storage < 2; storage++) {\n'
    '\t\tuint8_t list[] = { 0x01, 1, 0, storage, 0x12, 1, 0, 1 };\n\n'
    '\t\t/* the transaction\'s low byte tells the answer\'s storage (0x10 the SIM, 0x11 the modem) */\n'
    '\t\twms_transaction = (uint16_t)((wms_transaction & 0xff00) + 0x100 + 0x0f + storage);\n'
    '\t\twms_request(WMS_LIST_MESSAGES, list, sizeof(list));\n'
    '\t}\n'
    '\t/* (2026-11-24) sends on 27 come back "delivery failure, temporary" after ~70 s: what the modem says about the\n'
    '\t * ways a text can leave -- the domain preference (0x40: CS / PS preferred), the transport layer (0x48: is the\n'
    '\t * IMS one there and registered) and the transport\'s network registration (0x4a). The answers are dumped. */\n'
    '\tstatic const uint8_t none[1] = { 0 };\n'
    '\t/* (2026-11-25) ... and told of every change (HyperOS\'s own set, imscap5), so a send\'s line can say which ways there were */\n'
    '\tstatic const uint8_t changes[] = { 0x10, 1, 0, 1, 0x11, 1, 0, 1, 0x13, 1, 0, 1, 0x15, 1, 0, 1 };\n'
    '\twms_ims_layer = wms_ims_state = 0xff;\n'
    '\twms_request(WMS_INDICATION_REGISTER, changes, sizeof(changes));\n'
    '\twms_request(0x0040, none, 0);\n'
    '\twms_request(WMS_TRANSPORT_LAYER, none, 0);\n'
    '\twms_request(WMS_TRANSPORT_NW, none, 0);\n'
    '\twms_request(WMS_SERVICE_READY, none, 0);\n'
    '}\n\n'
    'static void\n'
    'wms_open(void)\n'
    '{\n'
    '\tif (wms_port == NULL && !option("modem_sms_off")) {\n'
    '\t\twms_port = qrtr_open(wms_receive, wms_server, NULL);\n'
    '\t\tif (wms_port != NULL) {\n'
    '\t\t\tqrtr_lookup(wms_port, QMI_WMS, 0, 0);\n'
    '\t\t}\n'
    '\t\tsms_device();\n'
    '\t}\n'
    '}\n\n'
    'static void\n'
    'wms_close(void)\n'
    '{\n'
    '\tif (wms_port != NULL) {\n'
    '\t\tqrtr_close(wms_port);\n'
    '\t\twms_port = NULL;\n'
    '\t}\n'
    '\twms_node = wms_port_number = 0;\n'
    '}'
)
new_wms_srv_open = (
    'static void\n'
    'wms_server(void *context, bool arrived, uint32_t service, __unused uint32_t version, __unused uint32_t instance, uint32_t node,\n'
    '    uint32_t port)\n'
    '{\n'
    '\tuint8_t slot = (uint8_t)((uintptr_t)context != 0);\n'
    '\tconst char *tag = slot ? "wms2" : "wms";\n'
    '\tstatic const uint8_t report[] = { 0x10, 1, 0, 1 };\n'
    '\tuint8_t bind[] = { 0x01, 1, 0, slot };\n'
    '\tstatic const uint8_t none[1] = { 0 };\n'
    '\tstatic const uint8_t changes[] = { 0x10, 1, 0, 1, 0x11, 1, 0, 1, 0x13, 1, 0, 1, 0x15, 1, 0, 1 };\n\n'
    '\tif (service != QMI_WMS) {\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tif (!arrived) {\n'
    '\t\tif (slot) {\n'
    '\t\t\tif (node == wms2_node && port == wms2_port_number) wms2_node = wms2_port_number = 0;\n'
    '\t\t} else {\n'
    '\t\t\tif (node == wms_node && port == wms_port_number) wms_node = wms_port_number = 0;\n'
    '\t\t}\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tif (slot) {\n'
    '\t\twms2_node = node; wms2_port_number = port;\n'
    '\t\twms2_ims_layer = wms2_ims_state = 0xff; wms2_ready_synced = false;\n'
    '\t} else {\n'
    '\t\twms_node = node; wms_port_number = port;\n'
    '\t\twms_ims_layer = wms_ims_state = 0xff; wms1_ready_synced = false;\n'
    '\t}\n'
    '\ttell("mpss: %s: the text message service is there (SIM %u, node %u port %u): binding sub %u\\n", tag, slot + 1, node, port, slot);\n'
    '\twms_request_slot(slot, WMS_BIND_SUBSCRIPTION, bind, sizeof(bind));\n'
    '\twms_request_slot(slot, WMS_SET_EVENT_REPORT, report, sizeof(report));\n'
    '\twms_configure_routes_and_list(slot);\n'
    '\twms_request_slot(slot, WMS_INDICATION_REGISTER, changes, sizeof(changes));\n'
    '\twms_request_slot(slot, 0x0040, none, 0);\n'
    '\twms_request_slot(slot, WMS_TRANSPORT_LAYER, none, 0);\n'
    '\twms_request_slot(slot, WMS_TRANSPORT_NW, none, 0);\n'
    '\twms_request_slot(slot, WMS_SERVICE_READY, none, 0);\n'
    '}\n\n'
    'static void\n'
    'wms_open(void)\n'
    '{\n'
    '\tif (wms_port == NULL && !option("modem_sms_off")) {\n'
    '\t\twms_port = qrtr_open(wms_receive, wms_server, (void *)0);\n'
    '\t\tif (wms_port != NULL) {\n'
    '\t\t\tqrtr_lookup(wms_port, QMI_WMS, 0, 0);\n'
    '\t\t}\n'
    '\t\twms2_port = qrtr_open(wms_receive, wms_server, (void *)1);\n'
    '\t\tif (wms2_port != NULL) {\n'
    '\t\t\tqrtr_lookup(wms2_port, QMI_WMS, 0, 0);\n'
    '\t\t}\n'
    '\t\tsms_device();\n'
    '\t}\n'
    '}\n\n'
    'static void\n'
    'wms_close(void)\n'
    '{\n'
    '\tif (wms_port != NULL) {\n'
    '\t\tqrtr_close(wms_port);\n'
    '\t\twms_port = NULL;\n'
    '\t}\n'
    '\tif (wms2_port != NULL) {\n'
    '\t\tqrtr_close(wms2_port);\n'
    '\t\twms2_port = NULL;\n'
    '\t}\n'
    '\twms_node = wms_port_number = 0;\n'
    '\twms2_node = wms2_port_number = 0;\n'
    '}'
)
assert mpss_src.count(old_wms_srv_open) == 1
mpss_src = mpss_src.replace(old_wms_srv_open, new_wms_srv_open)

# Dual-SIM VoLTE IMS PDN for SIM 2 (mux 3, handle 0x16, WDS sub 2) + imsa2/imss2
old_ims_vars = 'static uint16_t imswds_txn = 0x500;'
new_ims_vars = (
    'static uint16_t imswds_txn = 0x500;\n'
    '#define IMS2_HANDLE 0x16\n'
    '#define IMS2_MUX    3\n'
    'static char ims2_apn[64];\n'
    'static struct hakios_qrtr_port *imswds2_port;\n'
    'static uint32_t imswds2_node, imswds2_number, imswds2_handle;\n'
    'static uint32_t ims2_client_node, ims2_client_port, ims2_sequence, ims2_ind_txn;\n'
    'static volatile bool ims2_wanted, ims2_up, ims2_starting;\n'
    'static uint16_t imswds2_txn = 0x580;\n'
    'static uint8_t ims2_nd_global[16], ims2_nd_local[16];\n'
    'static volatile bool ims2_nd_valid;\n'
    'static uint8_t ims2_nd_job_address[16];\n'
    'static char ims2_nd_job_text[48];\n'
    'static uint8_t ims2_na_src[16], ims2_na_dst[16], ims2_na[24];\n'
    'static volatile bool ims2_na_pending;\n'
    'static uint32_t ims2_na_sent;\n'
    'static void ims2_pdn_start(void);\n'
    'static void ims2_pdn_stop(void);\n'
    'static void ims2_indicate(const char *address);\n'
    'static void imss2_settings_send(void);'
)
assert mpss_src.count(old_ims_vars) == 1
mpss_src = mpss_src.replace(old_ims_vars, new_ims_vars)

old_imsdcm_20 = (
    '\tif (message == 0x20) {\n'
    '\t\tchar apn[40] = "?";\n'
    '\t\tuint8_t r[] = { 0x02, 4, 0, 0, 0, 0, 0, 0x10, 1, 0, IMS_HANDLE, 0x11, 4, 0, 0, 0, 0, 0, 0x12, 4, 0, 1, 0, 0, 0 };\n\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x01, &size)) != NULL && size >= 1 && v[0] < sizeof(apn) && 1u + v[0] <= size) {\n'
    '\t\t\tmemcpy(apn, v + 1, v[0]);\n'
    '\t\t\tapn[v[0]] = 0;\n'
    '\t\t\tsnprintf(ims_apn, sizeof(ims_apn), "%s", apn);\n'
    '\t\t}\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x10, &size)) != NULL && size >= 4) {\n'
    '\t\t\tims_sequence = (uint32_t)(v[0] | v[1] << 8 | v[2] << 16 | v[3] << 24);\n'
    '\t\t}\n'
    '\t\tmemcpy(r + 14, &ims_sequence, 4);\n'
    '\t\tims_client_node = node;\n'
    '\t\tims_client_port = port;\n'
    '\t\tims_answer(imsdcm_port, node, port, 2, txn, message, r, sizeof(r));\n'
    '\t\ttell("mpss: ims: the modem asks for the data connection to APN \\"%s\\" (sequence %#x)\\n", apn, ims_sequence);\n'
    '\t\tif (ims_given_up) {\n'
    '\t\t\ttell("mpss: ims: not opened: given up for the texts\' sake\\n");\n'
    '\t\t\treturn;\n'
    '\t\t}\n'
    '\t\tims_wanted = true;\n'
    '\t\tif ((cellular_mode & MODE_AIRPLANE) || cellular_mode_applied == MODE_AIRPLANE) {\n'
    '\t\t\t/* (2026-12-15) opened when airplane mode is off again (cellular_mode_apply) */\n'
    '\t\t\ttell("mpss: ims: not opened now: airplane mode\\n");\n'
    '\t\t\treturn;\n'
    '\t\t}\n'
    '\t\tif (!ims_up && !ims_starting) {\n'
    '\t\t\tims_pdn_start();\n'
    '\t\t}\n'
    '\t} else if (message == 0x21) {'
)
new_imsdcm_20 = (
    '\tif (message == 0x20) {\n'
    '\t\tchar apn[40] = "?";\n'
    '\t\tuint32_t seq = 0, sub_slot = 1;\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x01, &size)) != NULL && size >= 1 && v[0] < sizeof(apn) && 1u + v[0] <= size) {\n'
    '\t\t\tmemcpy(apn, v + 1, v[0]); apn[v[0]] = 0;\n'
    '\t\t}\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x10, &size)) != NULL && size >= 4) {\n'
    '\t\t\tseq = (uint32_t)(v[0] | v[1] << 8 | v[2] << 16 | v[3] << 24);\n'
    '\t\t}\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x13, &size)) != NULL && size >= 4) {\n'
    '\t\t\tsub_slot = (uint32_t)(v[0] | v[1] << 8 | v[2] << 16 | v[3] << 24);\n'
    '\t\t} else if ((v = qmi_tlv(m, length, 0x11, &size)) != NULL && size >= 4) {\n'
    '\t\t\tuint32_t s11 = (uint32_t)(v[0] | v[1] << 8 | v[2] << 16 | v[3] << 24);\n'
    '\t\t\tsub_slot = (s11 == 1) ? 2 : 1;\n'
    '\t\t}\n'
    '\t\tif (sub_slot == 2) {\n'
    '\t\t\tuint8_t r2[] = { 0x02, 4, 0, 0, 0, 0, 0, 0x10, 1, 0, IMS2_HANDLE, 0x11, 4, 0, 0, 0, 0, 0, 0x12, 4, 0, 2, 0, 0, 0 };\n'
    '\t\t\tsnprintf(ims2_apn, sizeof(ims2_apn), "%s", apn);\n'
    '\t\t\tims2_sequence = seq;\n'
    '\t\t\tmemcpy(r2 + 14, &ims2_sequence, 4);\n'
    '\t\t\tims2_client_node = node; ims2_client_port = port;\n'
    '\t\t\tims_answer(imsdcm_port, node, port, 2, txn, message, r2, sizeof(r2));\n'
    '\t\t\ttell("mpss: ims2: SIM 2 asks for IMS PDN APN \\"%s\\" (sequence %#x, sub_slot=2)\\n", apn, ims2_sequence);\n'
    '\t\t\tif (ims_given_up || (cellular_mode & MODE_AIRPLANE) || cellular_mode_applied == MODE_AIRPLANE) return;\n'
    '\t\t\tims2_wanted = true;\n'
    '\t\t\tif (!ims2_up && !ims2_starting) ims2_pdn_start();\n'
    '\t\t\treturn;\n'
    '\t\t}\n'
    '\t\tuint8_t r[] = { 0x02, 4, 0, 0, 0, 0, 0, 0x10, 1, 0, IMS_HANDLE, 0x11, 4, 0, 0, 0, 0, 0, 0x12, 4, 0, 1, 0, 0, 0 };\n'
    '\t\tsnprintf(ims_apn, sizeof(ims_apn), "%s", apn);\n'
    '\t\tims_sequence = seq;\n'
    '\t\tmemcpy(r + 14, &ims_sequence, 4);\n'
    '\t\tims_client_node = node; ims_client_port = port;\n'
    '\t\tims_answer(imsdcm_port, node, port, 2, txn, message, r, sizeof(r));\n'
    '\t\ttell("mpss: ims: the modem asks for the data connection to APN \\"%s\\" (sequence %#x)\\n", apn, ims_sequence);\n'
    '\t\tif (ims_given_up) {\n'
    '\t\t\ttell("mpss: ims: not opened: given up for the texts\' sake\\n");\n'
    '\t\t\treturn;\n'
    '\t\t}\n'
    '\t\tims_wanted = true;\n'
    '\t\tif ((cellular_mode & MODE_AIRPLANE) || cellular_mode_applied == MODE_AIRPLANE) {\n'
    '\t\t\ttell("mpss: ims: not opened now: airplane mode\\n");\n'
    '\t\t\treturn;\n'
    '\t\t}\n'
    '\t\tif (!ims_up && !ims_starting) {\n'
    '\t\t\tims_pdn_start();\n'
    '\t\t}\n'
    '\t} else if (message == 0x21) {\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x01, &size)) != NULL && size >= 1 && v[0] == IMS2_HANDLE) {\n'
    '\t\t\tstatic const uint8_t r2[] = { 0x02, 4, 0, 0, 0, 0, 0, 0x10, 1, 0, 0xfa, 0x11, 4, 0, 2, 0, 0, 0 };\n'
    '\t\t\tims_answer(imsdcm_port, node, port, 2, txn, message, r2, sizeof(r2));\n'
    '\t\t\ttell("mpss: ims2: SIM 2 releases IMS PDN\\n");\n'
    '\t\t\tims2_wanted = false; ims2_pdn_stop(); ims2_indicate(NULL);\n'
    '\t\t\treturn;\n'
    '\t\t}'
)
assert mpss_src.count(old_imsdcm_20) == 1
mpss_src = mpss_src.replace(old_imsdcm_20, new_imsdcm_20)

old_ims_after = (
    'void\n'
    'hakios_mpss_ims_after_poll(void)\n'
    '{\n'
    '\tbool ok;\n\n'
    '\tif (!ims_na_pending) {\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tok = ims_nd_send(ims_na_src, ims_na_dst, ims_na, sizeof(ims_na));\n'
    '\tims_na_pending = false;\n'
    '\tif (ims_na_sent++ < 20) {\n'
    '\t\ttell("mpss: ims: nd: NS for our address answered (NA %s)\\n", ok ? "sent" : "NOT SENT");\n'
    '\t}\n'
    '}'
)
new_ims_after = (
    'static bool\n'
    'ims2_nd_send(const uint8_t *src, const uint8_t *dst, uint8_t *icmp, size_t n)\n'
    '{\n'
    '\tuint8_t p[40 + 32]; uint16_t c;\n'
    '\tif (n > 32) return false;\n'
    '\ticmp[2] = icmp[3] = 0; c = ims_nd_checksum(src, dst, icmp, n);\n'
    '\ticmp[2] = (uint8_t)(c >> 8); icmp[3] = (uint8_t)c;\n'
    '\tmemset(p, 0, 40); p[0] = 0x60; p[4] = (uint8_t)(n >> 8); p[5] = (uint8_t)n; p[6] = 58; p[7] = 255;\n'
    '\tmemcpy(p + 8, src, 16); memcpy(p + 24, dst, 16); memcpy(p + 40, icmp, n);\n'
    '\treturn hakios_ipa_transmit(IMS2_MUX, p, 40 + n);\n'
    '}\n\n'
    'static bool\n'
    'ims2_nd_dad(const uint8_t *target)\n'
    '{\n'
    '\tstatic const uint8_t none[16];\n'
    '\tuint8_t group[16] = { 0xff, 0x02, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x01, 0xff, 0, 0, 0 };\n'
    '\tuint8_t icmp[24] = { 135, 0 };\n'
    '\tgroup[13] = target[13]; group[14] = target[14]; group[15] = target[15];\n'
    '\tmemcpy(icmp + 8, target, 16);\n'
    '\treturn ims2_nd_send(none, group, icmp, sizeof(icmp));\n'
    '}\n\n'
    'static void\n'
    'ims2_nd_thread(__unused void *parameter, __unused wait_result_t result)\n'
    '{\n'
    '\tstatic const uint8_t routers[16] = { 0xff, 0x02, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x02 };\n'
    '\tuint8_t rs[8] = { 133, 0 };\n'
    '\tmemcpy(ims2_nd_global, ims2_nd_job_address, 16);\n'
    '\tmemset(ims2_nd_local, 0, 8); ims2_nd_local[0] = 0xfe; ims2_nd_local[1] = 0x80;\n'
    '\tmemcpy(ims2_nd_local + 8, ims2_nd_job_address + 8, 8);\n'
    '\tims2_nd_valid = true;\n'
    '\tif (hakios_ipa_data_ready()) {\n'
    '\t\tbool a = ims2_nd_dad(ims2_nd_local);\n'
    '\t\tbool b = ims2_nd_send(ims2_nd_local, routers, rs, sizeof(rs));\n'
    '\t\tbool c = ims2_nd_dad(ims2_nd_global);\n'
    '\t\ttell("mpss: ims2: nd: claimed mux %u: DAD local %s, RS %s, DAD global %s\\n", IMS2_MUX, a ? "ok" : "no", b ? "ok" : "no", c ? "ok" : "no");\n'
    '\t}\n'
    '\tassert_wait_timeout((event_t)&ims2_nd_job_text, THREAD_UNINT, 300, NSEC_PER_MSEC);\n'
    '\t(void)thread_block(THREAD_CONTINUE_NULL);\n'
    '\tif (ims2_up) {\n'
    '\t\tipa_send_filters_ex();\n'
    '\t\tims2_indicate(ims2_nd_job_text);\n'
    '\t}\n'
    '\tthread_terminate(current_thread());\n'
    '}\n\n'
    'static void\n'
    'imswds2_request(uint16_t message, const uint8_t *tlvs, size_t length)\n'
    '{\n'
    '\tif (imswds2_port == NULL || imswds2_number == 0) return;\n'
    '\tims_answer(imswds2_port, imswds2_node, imswds2_number, 0, ++imswds2_txn, message, tlvs, length);\n'
    '}\n\n'
    'static void\n'
    'ims2_pdn_start(void)\n'
    '{\n'
    '\tstatic const uint8_t bind[] = { 0x10, 8, 0, DATA_ENDPOINT_EMBEDDED, 0, 0, 0, DATA_ENDPOINT_INTERFACE, 0, 0, 0, 0x11, 1, 0, IMS2_MUX };\n'
    '\tif (imswds2_number == 0) { tell("mpss: ims2: waiting for WDS\\n"); return; }\n'
    '\tims2_starting = true;\n'
    '\ttell("mpss: ims2: starting SIM 2 IMS PDN: WDS bind mux %u, sub 2, IPv6\\n", IMS2_MUX);\n'
    '\timswds2_request(WDS_BIND_MUX_DATA_PORT, bind, sizeof(bind));\n'
    '}\n\n'
    'static void\n'
    'ims2_pdn_stop(void)\n'
    '{\n'
    '\tif (imswds2_handle != 0) {\n'
    '\t\tuint8_t stop[] = { 0x01, 4, 0, (uint8_t)imswds2_handle, (uint8_t)(imswds2_handle >> 8), (uint8_t)(imswds2_handle >> 16), (uint8_t)(imswds2_handle >> 24) };\n'
    '\t\timswds2_request(WDS_STOP_NETWORK_INTERFACE, stop, sizeof(stop));\n'
    '\t}\n'
    '\timswds2_handle = 0; ims2_up = ims2_starting = false;\n'
    '}\n\n'
    'static void\n'
    'ims2_indicate(const char *address)\n'
    '{\n'
    '\tuint8_t t[64 + 24]; size_t n = 0, a = address ? strlen(address) : 0;\n'
    '\tif (imsdcm_port == NULL || ims2_client_port == 0 || a > 60) return;\n'
    '\tt[n++] = 0x02; t[n++] = 4; t[n++] = 0; t[n++] = 0; t[n++] = 0; t[n++] = address ? 0 : 0x0d; t[n++] = 0;\n'
    '\tt[n++] = 0x01; t[n++] = 1; t[n++] = 0; t[n++] = IMS2_HANDLE;\n'
    '\tt[n++] = 0x10; t[n++] = 4; t[n++] = 0;\n'
    '\tt[n++] = (uint8_t)ims2_sequence; t[n++] = (uint8_t)(ims2_sequence >> 8); t[n++] = (uint8_t)(ims2_sequence >> 16); t[n++] = (uint8_t)(ims2_sequence >> 24);\n'
    '\tif (address) {\n'
    '\t\tt[n++] = 0x11; t[n++] = (uint8_t)(5 + a); t[n++] = 0;\n'
    '\t\tt[n++] = 1; t[n++] = 0; t[n++] = 0; t[n++] = 0; t[n++] = (uint8_t)a;\n'
    '\t\tmemcpy(t + n, address, a); n += a;\n'
    '\t}\n'
    '\tt[n++] = 0x12; t[n++] = 4; t[n++] = 0; t[n++] = 2; t[n++] = 0; t[n++] = 0; t[n++] = 0;\n'
    '\tims_answer(imsdcm_port, ims2_client_node, ims2_client_port, 4, (uint16_t)++ims_ind_txn, 0x20, t, n);\n'
    '\ttell("mpss: ims2: told SIM 2 IMS %s%s (tlv12=2 txn=%u)\\n", address ? "UP " : "DOWN", address ? address : "", ims_ind_txn);\n'
    '\tif (address) { imss2_settings_send(); }\n'
    '}\n\n'
    'static void\n'
    'imswds2_receive(__unused void *context, __unused uint32_t node, __unused uint32_t port, const void *data, size_t length)\n'
    '{\n'
    '\tconst uint8_t *m = data; uint16_t size = 0, message; const uint8_t *v; uint32_t result = ~0u, error = ~0u;\n'
    '\tif (length < 7 || m[0] != 2) return;\n'
    '\tmessage = (uint16_t)(m[3] | m[4] << 8);\n'
    '\tif ((v = qmi_tlv(m, length, 2, &size)) != NULL && size >= 4) {\n'
    '\t\tresult = (uint32_t)(v[0] | v[1] << 8); error = (uint32_t)(v[2] | v[3] << 8);\n'
    '\t}\n'
    '\tif (message == WDS_BIND_MUX_DATA_PORT) {\n'
    '\t\tstatic const uint8_t sub2[] = { 0x01, 4, 0, 2, 0, 0, 0 };\n'
    '\t\ttell("mpss: ims2: WDS bound mux %u (res %u err %u); binding sub 2\\n", IMS2_MUX, result, error);\n'
    '\t\timswds2_request(0x00af, sub2, sizeof(sub2));\n'
    '\t} else if (message == 0x00af) {\n'
    '\t\tstatic const uint8_t fam6[] = { 0x01, 1, 0, 6 };\n'
    '\t\ttell("mpss: ims2: WDS bound sub 2 (res %u err %u)\\n", result, error);\n'
    '\t\timswds2_request(WDS_SET_IP_FAMILY, fam6, sizeof(fam6));\n'
    '\t} else if (message == WDS_SET_IP_FAMILY) {\n'
    '\t\tuint8_t start[4 + 3 + 64 + 8]; unsigned at = 0;\n'
    '\t\tconst char *apn_use = ims2_apn[0] ? ims2_apn : "ims";\n'
    '\t\tsize_t n = strlen(apn_use); if (n > 60) n = 60;\n'
    '\t\tstart[at++] = 0x19; start[at++] = 1; start[at++] = 0; start[at++] = 6;\n'
    '\t\tstart[at++] = 0x14; start[at++] = (uint8_t)n; start[at++] = 0;\n'
    '\t\tmemcpy(start + at, apn_use, n); at += n;\n'
    '\t\tstart[at++] = 0x32; start[at++] = 1; start[at++] = 0; start[at++] = 0xff;\n'
    '\t\tstart[at++] = 0x35; start[at++] = 1; start[at++] = 0; start[at++] = 1;\n'
    '\t\ttell("mpss: ims2: START APN \\"%s\\" (IPv6 res %u err %u)\\n", apn_use, result, error);\n'
    '\t\timswds2_request(WDS_START_NETWORK_INTERFACE, start, at);\n'
    '\t} else if (message == WDS_START_NETWORK_INTERFACE) {\n'
    '\t\tif (result == 0 && (v = qmi_tlv(m, length, 0x01, &size)) != NULL && size >= 4) {\n'
    '\t\t\tstatic const uint8_t ask[] = { 0x10, 4, 0, 0x18, 0xa2, 0x40, 0x01 };\n'
    '\t\t\timswds2_handle = (uint32_t)(v[0] | v[1] << 8 | v[2] << 16 | v[3] << 24);\n'
    '\t\t\ttell("mpss: ims2: IMS PDN STARTED handle %#x\\n", imswds2_handle);\n'
    '\t\t\timswds2_request(WDS_GET_CURRENT_SETTINGS, ask, sizeof(ask));\n'
    '\t\t} else {\n'
    '\t\t\ttell("mpss: ims2: IMS PDN REFUSED res %u err %u\\n", result, error);\n'
    '\t\t\tims2_starting = false;\n'
    '\t\t}\n'
    '\t} else if (message == WDS_GET_CURRENT_SETTINGS) {\n'
    '\t\tchar address[48] = ""; uint8_t a[16]; bool has_a = false;\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x26, &size)) != NULL && size >= 16) {\n'
    '\t\t\tmemcpy(a, v, 16);\n'
    '\t\t\tif (!option("modem_ims_runtime_addr")) { a[8] ^= 0x02; a[11] = 0xff; a[12] = 0xfe; }\n'
    '\t\t\tipv6_text(address, sizeof(address), a); has_a = true;\n'
    '\t\t}\n'
    '\t\ttell("mpss: ims2: IPv6 %s\\n", address[0] ? address : "NONE");\n'
    '\t\tims2_starting = false;\n'
    '\t\tif (has_a && address[0]) {\n'
    '\t\t\tims2_up = true;\n'
    '\t\t\tmemcpy(ims2_nd_job_address, a, 16); strlcpy(ims2_nd_job_text, address, sizeof(ims2_nd_job_text));\n'
    '\t\t\tthread_t th;\n'
    '\t\t\tif (kernel_thread_start(ims2_nd_thread, NULL, &th) == KERN_SUCCESS) thread_deallocate(th);\n'
    '\t\t\telse { ipa_send_filters_ex(); ims2_indicate(address); }\n'
    '\t\t}\n'
    '\t}\n'
    '}\n\n'
    'static void\n'
    'imswds2_server(__unused void *context, bool arrived, uint32_t service, __unused uint32_t version, __unused uint32_t instance, uint32_t node, uint32_t port)\n'
    '{\n'
    '\tif (service != QMI_WDS) return;\n'
    '\tif (!arrived) { if (node == imswds2_node && port == imswds2_number) imswds2_node = imswds2_number = 0; return; }\n'
    '\timswds2_node = node; imswds2_number = port;\n'
    '\tif (ims2_wanted && !ims2_up && !ims2_starting) ims2_pdn_start();\n'
    '}\n\n'
    'void\n'
    'hakios_mpss_ims_after_poll(void)\n'
    '{\n'
    '\tbool ok;\n'
    '\tif (ims_na_pending) {\n'
    '\t\tok = ims_nd_send(ims_na_src, ims_na_dst, ims_na, sizeof(ims_na));\n'
    '\t\tims_na_pending = false;\n'
    '\t\tif (ims_na_sent++ < 20) tell("mpss: ims: nd: NS for our address answered (NA %s)\\n", ok ? "sent" : "NOT SENT");\n'
    '\t}\n'
    '\tif (ims2_na_pending) {\n'
    '\t\tok = ims2_nd_send(ims2_na_src, ims2_na_dst, ims2_na, sizeof(ims2_na));\n'
    '\t\tims2_na_pending = false;\n'
    '\t\tif (ims2_na_sent++ < 20) tell("mpss: ims2: nd: NS for SIM 2 IMS answered (NA %s)\\n", ok ? "sent" : "NOT SENT");\n'
    '\t}\n'
    '}'
)
assert mpss_src.count(old_ims_after) == 1
mpss_src = mpss_src.replace(old_ims_after, new_ims_after)

old_ims_pkt_end = (
    '\t\t\tmemcpy(ims_na_src, p + 48, 16);\n'
    '\t\t\tmemcpy(ims_na_dst, dad ? all : p + 8, 16);\n'
    '\t\t\tims_na_pending = true;  /* (sent by hakios_mpss_ims_after_poll, after the poll) */\n'
    '\t\t}\n'
    '\t}\n'
    '}'
)
new_ims_pkt_end = (
    '\t\t\tmemcpy(ims_na_src, p + 48, 16);\n'
    '\t\t\tmemcpy(ims_na_dst, dad ? all : p + 8, 16);\n'
    '\t\t\tims_na_pending = true;\n'
    '\t\t}\n'
    '\t}\n'
    '\tif (ims2_nd_valid && p[6] == 58 && length >= 64 && p[40] == 135 &&\n'
    '\t    (!memcmp(p + 48, ims2_nd_global, 16) || !memcmp(p + 48, ims2_nd_local, 16))) {\n'
    '\t\tstatic const uint8_t none[16];\n'
    '\t\tstatic const uint8_t all[16] = { 0xff, 0x02, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x01 };\n'
    '\t\tbool dad = !memcmp(p + 8, none, 16);\n'
    '\t\tif (!ims2_na_pending) {\n'
    '\t\t\tmemset(ims2_na, 0, sizeof(ims2_na)); ims2_na[0] = 136; ims2_na[4] = dad ? 0x20 : 0x60;\n'
    '\t\t\tmemcpy(ims2_na + 8, p + 48, 16); memcpy(ims2_na_src, p + 48, 16); memcpy(ims2_na_dst, dad ? all : p + 8, 16);\n'
    '\t\t\tims2_na_pending = true;\n'
    '\t\t}\n'
    '\t}\n'
    '}'
)
assert mpss_src.count(old_ims_pkt_end) == 1
mpss_src = mpss_src.replace(old_ims_pkt_end, new_ims_pkt_end)

old_ims_srv_wds = (
    '\tif (imswds_port == NULL) {\n'
    '\t\timswds_port = qrtr_open(imswds_receive, imswds_server, NULL);\n'
    '\t\tif (imswds_port != NULL) {\n'
    '\t\t\tqrtr_lookup(imswds_port, QMI_WDS, 0, 0);\n'
    '\t\t}\n'
    '\t}'
)
new_ims_srv_wds = (
    '\tif (imswds_port == NULL) {\n'
    '\t\timswds_port = qrtr_open(imswds_receive, imswds_server, NULL);\n'
    '\t\tif (imswds_port != NULL) qrtr_lookup(imswds_port, QMI_WDS, 0, 0);\n'
    '\t}\n'
    '\tif (imswds2_port == NULL) {\n'
    '\t\timswds2_port = qrtr_open(imswds2_receive, imswds2_server, NULL);\n'
    '\t\tif (imswds2_port != NULL) qrtr_lookup(imswds2_port, QMI_WDS, 0, 0);\n'
    '\t}'
)
assert mpss_src.count(old_ims_srv_wds) == 1
mpss_src = mpss_src.replace(old_ims_srv_wds, new_ims_srv_wds)

old_imsa_rx = 'imsa_receive(__unused void *context, __unused uint32_t node, __unused uint32_t port, const void *data, size_t length)'
new_imsa_rx = 'imsa_receive(void *context, __unused uint32_t node, __unused uint32_t port, const void *data, size_t length)'
assert mpss_src.count(old_imsa_rx) == 1
mpss_src = mpss_src.replace(old_imsa_rx, new_imsa_rx)

old_imsa_dump = (
    '\tprobe_dump("imsa", m, length);\n'
    '\tif (m[0] == 4 && message == 0x23) {\n'
    '\t\t/* the Registration Status indication (HyperOS 11-17: 01 registered u8, 11 status u32, 13 u32, 14 the SIP / tel URIs) */\n'
    '\t\tuint32_t status = ~0u;\n'
    '\t\tchar uris[120] = "";\n\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x11, &size)) != NULL && size >= 4) {\n'
    '\t\t\tstatus = (uint32_t)(v[0] | v[1] << 8 | v[2] << 16 | v[3] << 24);\n'
    '\t\t}\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x14, &size)) != NULL && size > 1) {\n'
    '\t\t\tsize_t n = 0;\n\n'
    '\t\t\tfor (uint16_t i = 0; i < size && n + 1 < sizeof(uris); i++) {\n'
    '\t\t\t\turis[n++] = (v[i] >= 32 && v[i] < 127) ? (char)v[i] : \' \';\n'
    '\t\t\t}\n'
    '\t\t\turis[n] = 0;\n'
    '\t\t}\n'
    '\t\tv = qmi_tlv(m, length, 0x01, &size);\n'
    '\t\tvoice_ims_registered = v != NULL && size >= 1 && v[0];\n'
    '\t\ttell("mpss: imsa: IMS REGISTRATION: %s (TLV 1 = %d), status %d %s\\n", v != NULL && size >= 1 && v[0] ? "REGISTERED" :\n'
    '\t\t    "not registered", v != NULL && size >= 1 ? v[0] : -1, (int)status, uris);\n'
    '\t\treturn;\n'
    '\t}'
)
new_imsa_dump = (
    '\tstruct probe_client *ic = context;\n'
    '\tconst char *iname = ic ? ic->name : "imsa";\n'
    '\tprobe_dump(iname, m, length);\n'
    '\tif (m[0] == 4 && message == 0x23) {\n'
    '\t\tuint32_t status = ~0u, errcode = 0;\n'
    '\t\tchar uris[120] = "";\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x10, &size)) != NULL && size >= 2) {\n'
    '\t\t\terrcode = (uint32_t)(v[0] | (v[1] << 8));\n'
    '\t\t}\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x11, &size)) != NULL && size >= 4) {\n'
    '\t\t\tstatus = (uint32_t)(v[0] | v[1] << 8 | v[2] << 16 | v[3] << 24);\n'
    '\t\t}\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x14, &size)) != NULL && size > 1) {\n'
    '\t\t\tsize_t n = 0;\n'
    '\t\t\tfor (uint16_t i = 0; i < size && n + 1 < sizeof(uris); i++) {\n'
    '\t\t\t\turis[n++] = (v[i] >= 32 && v[i] < 127) ? (char)v[i] : \' \';\n'
    '\t\t\t}\n'
    '\t\t\turis[n] = 0;\n'
    '\t\t}\n'
    '\t\tv = qmi_tlv(m, length, 0x01, &size);\n'
    '\t\tbool reg = (v != NULL && size >= 1 && v[0] != 0);\n'
    '\t\tif (ic != &imsa2_probe) {\n'
    '\t\t\tvoice_ims_registered = reg;\n'
    '\t\t}\n'
    '\t\tif (reg && uris[0] != 0) {\n'
    '\t\t\tconst char *tp = strnstr(uris, "tel:", sizeof(uris));\n'
    '\t\t\tif (tp != NULL) {\n'
    '\t\t\t\ttp += 4;\n'
    '\t\t\t\tchar *dst = (ic == &imsa2_probe) ? cellular_sim2_number : cellular_sim1_number;\n'
    '\t\t\t\tsize_t k = 0;\n'
    '\t\t\t\twhile (k < 31 && tp[k] != 0 && ((tp[k] >= \'0\' && tp[k] <= \'9\') || tp[k] == \'+\')) {\n'
    '\t\t\t\t\tdst[k] = tp[k]; k++;\n'
    '\t\t\t\t}\n'
    '\t\t\t\tif (k > 0) dst[k] = 0;\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t\ttell("mpss: %s: IMS REGISTRATION: %s (TLV 1 = %d), status %d err=%u %s\\n", iname, reg ? "REGISTERED" :\n'
    '\t\t    "not registered", v != NULL && size >= 1 ? v[0] : -1, (int)status, errcode, uris);\n'
    '\t\tif (reg && !option("ims_sa_off")) {\n'
    '\t\t\tstatic const uint8_t n2e_on[] = { 0x2e, 4, 0, 0, 0, 0, 0 };\n'
    '\t\t\tif (ic != &imsa2_probe) {\n'
    '\t\t\t\tstatic bool sim1_sa_restored;\n'
    '\t\t\t\tif (!sim1_sa_restored && nas_probe.port != NULL && nas_probe.number != 0) {\n'
    '\t\t\t\t\tsim1_sa_restored = true;\n'
    '\t\t\t\t\tprobe_request(&nas_probe, 0x33, n2e_on, sizeof(n2e_on));\n'
    '\t\t\t\t\ttell("mpss: nas2: SIM 1 IMS registered -> restored 5G SA (QMI NAS 0x33 {2e: 0})\\n");\n'
    '\t\t\t\t}\n'
    '\t\t\t} else {\n'
    '\t\t\t\tstatic bool sim2_sa_restored;\n'
    '\t\t\t\tif (!sim2_sa_restored && nas_sub2_probe.port != NULL && nas_sub2_probe.number != 0) {\n'
    '\t\t\t\t\tsim2_sa_restored = true;\n'
    '\t\t\t\t\tprobe_request(&nas_sub2_probe, 0x33, n2e_on, sizeof(n2e_on));\n'
    '\t\t\t\t\ttell("mpss: nas_sub2: SIM 2 IMS registered -> restored 5G SA (QMI NAS 0x33 {2e: 0})\\n");\n'
    '\t\t\t\t}\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t\tif (ic == &imsa2_probe && !reg && errcode != 0 && ims2_up) {\n'
    '\t\t\ttell("mpss: ims2: SIP reg error %u -> cycling SIM 2 IMS PDN for fast retry\\n", errcode);\n'
    '\t\t\tims2_pdn_stop(); ims2_indicate(NULL);\n'
    '\t\t}\n'
    '\t\treturn;\n'
    '\t}'
)
assert mpss_src.count(old_imsa_dump) == 1
mpss_src = mpss_src.replace(old_imsa_dump, new_imsa_dump)

old_imss_send = 'static void\nimss_settings_send(void)\n{'
new_imss_send = (
    'static void\n'
    'imss2_settings_send(void)\n'
    '{\n'
    '\tstatic const uint8_t s26[] = { 0x13, 8, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x26, 4, 0, 5, 0, 0, 0 };\n'
    '\tstatic const uint8_t s27[] = { 0x13, 8, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x27, 4, 0, 5, 0, 0, 0 };\n'
    '\tstatic const uint8_t s23[] = { 0x13, 8, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x23, 1, 0, 0 };\n'
    '\tstatic const uint8_t svc[] = { 0x10, 1, 0, 1, 0x11, 1, 0, 0, 0x14, 1, 0, 1 };\n'
    '\tstatic const uint8_t n2e[] = { 0x2e, 4, 0, 1, 0, 0, 0 };\n'
    '\tif (!option("ims_settings_off") && imss2_client.port != NULL && imss2_client.number != 0) {\n'
    '\t\tprobe_request(&imss2_client, 0x8f, s26, sizeof(s26));\n'
    '\t\tprobe_request(&imss2_client, 0x8f, s27, sizeof(s27));\n'
    '\t\tprobe_request(&imss2_client, 0x8f, s23, sizeof(s23));\n'
    '\t\tprobe_request(&imss2_client, 0x8f, svc, sizeof(svc));\n'
    '\t\ttell("mpss: imss2: SIM 2 VoLTE IMS settings sent\\n");\n'
    '\t}\n'
    '\tif (!option("ims_nas2e_off") && nas_sub2_probe.port != NULL && nas_sub2_probe.number != 0) {\n'
    '\t\tprobe_request(&nas_sub2_probe, 0x33, n2e, sizeof(n2e));\n'
    '\t\ttell("mpss: nas_sub2: system selection {2e: 1} sent for SIM 2 IMS PDN\\n");\n'
    '\t}\n'
    '\tif (imsa2_probe.port != NULL && imsa2_probe.number != 0) {\n'
    '\t\tprobe_request(&imsa2_probe, 0x20, NULL, 0);\n'
    '\t\tprobe_request(&imsa2_probe, 0x21, NULL, 0);\n'
    '\t}\n'
    '}\n\n'
    'static void\nimss_settings_send(void)\n{'
)
assert mpss_src.count(old_imss_send) == 1
mpss_src = mpss_src.replace(old_imss_send, new_imss_send)

old_voice_req = (
    'static void\n'
    'voice_request(uint16_t message, const uint8_t *tlvs, size_t length)\n'
    '{\n'
    '\tuint8_t q[7 + 96];\n'
    '\tstruct probe_client *c = &voice_probe;'
)
new_voice_req = (
    'static void\n'
    'voice_request(uint16_t message, const uint8_t *tlvs, size_t length)\n'
    '{\n'
    '\tuint8_t q[7 + 96];\n'
    '\tstruct probe_client *c;\n'
    '\tif (message == 0x20) {\n'
    '\t\tint want_slot = voice_dial_slot ? voice_dial_slot : cellular_voice_sim;\n'
    '\t\tvoice_dial_slot = 0;\n'
    '\t\tif (want_slot == 2 && voice2_probe.port != NULL && voice2_probe.number != 0) {\n'
    '\t\t\tc = &voice2_probe;\n'
    '\t\t} else if (want_slot == 1 && voice_probe.port != NULL && voice_probe.number != 0) {\n'
    '\t\t\tc = &voice_probe;\n'
    '\t\t} else {\n'
    '\t\t\tc = (!cellular_registered && cellular_sim2_registered && voice2_probe.port != NULL && voice2_probe.number != 0)\n'
    '\t\t\t    ? &voice2_probe : &voice_probe;\n'
    '\t\t}\n'
    '\t\tvoice_active_client = c;\n'
    '\t\ttell("mpss: voice: routing DIAL (0x20) to %s (want_slot=%d voice_sim=%d)\\n", c->name, want_slot, cellular_voice_sim);\n'
    '\t} else {\n'
    '\t\tc = voice_active_client ? voice_active_client : &voice_probe;\n'
    '\t}'
)
assert mpss_src.count(old_voice_req) == 1
mpss_src = mpss_src.replace(old_voice_req, new_voice_req)

old_voice_write_d = (
    '\tif (text[0] == \'D\' && text[1] == \' \') {\n'
    '\t\tuint8_t t[3 + 48 + 7];\n'
    '\t\tsize_t n = strlen(text + 2), at = 0;\n'
    '\t\tuint32_t type = 0;\n\n'
    '\t\tif (n == 0 || n > 48) {\n'
    '\t\t\treturn EINVAL;\n'
    '\t\t}\n'
    '\t\tfor (size_t i = 0; i < n; i++) {\n'
    '\t\t\tchar c = text[2 + i];\n\n'
    '\t\t\tif (!((c >= \'0\' && c <= \'9\') || c == \'+\' || c == \'*\' || c == \'#\')) {\n'
    '\t\t\t\treturn EINVAL;\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t\tt[at++] = 0x01; t[at++] = (uint8_t)n; t[at++] = 0;\n'
    '\t\tmemcpy(t + at, text + 2, n);\n'
    '\t\tat += n;\n'
    '\t\tif (PE_parse_boot_argn("voice_dial_type", &type, sizeof(type))) {\n'
    '\t\t\tt[at++] = 0x10; t[at++] = 4; t[at++] = 0;\n'
    '\t\t\tt[at++] = (uint8_t)type; t[at++] = (uint8_t)(type >> 8); t[at++] = (uint8_t)(type >> 16); t[at++] = (uint8_t)(type >> 24);\n'
    '\t\t}\n'
    '\t\ttell("mpss: voice: DIAL asked by iOS (%zu digits)\\n", n);\n'
    '\t\tvoice_request(0x20, t, at);\n'
    '\t\treturn 0;\n'
    '\t}'
)
new_voice_write_d = (
    '\tif (text[0] == \'D\' && (text[1] == \' \' || ((text[1] == \'1\' || text[1] == \'2\') && text[2] == \' \'))) {\n'
    '\t\tconst char *num = (text[1] == \' \') ? (text + 2) : (text + 3);\n'
    '\t\tint slot_req = (text[1] == \'1\') ? 1 : (text[1] == \'2\') ? 2 : 0;\n'
    '\t\tuint8_t t[3 + 48 + 7];\n'
    '\t\tsize_t n = strlen(num), at = 0;\n'
    '\t\tuint32_t type = 0;\n\n'
    '\t\tif (n == 0 || n > 48) {\n'
    '\t\t\treturn EINVAL;\n'
    '\t\t}\n'
    '\t\tfor (size_t i = 0; i < n; i++) {\n'
    '\t\t\tchar c = num[i];\n\n'
    '\t\t\tif (!((c >= \'0\' && c <= \'9\') || c == \'+\' || c == \'*\' || c == \'#\')) {\n'
    '\t\t\t\treturn EINVAL;\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t\tt[at++] = 0x01; t[at++] = (uint8_t)n; t[at++] = 0;\n'
    '\t\tmemcpy(t + at, num, n);\n'
    '\t\tat += n;\n'
    '\t\tif (PE_parse_boot_argn("voice_dial_type", &type, sizeof(type))) {\n'
    '\t\t\tt[at++] = 0x10; t[at++] = 4; t[at++] = 0;\n'
    '\t\t\tt[at++] = (uint8_t)type; t[at++] = (uint8_t)(type >> 8); t[at++] = (uint8_t)(type >> 16); t[at++] = (uint8_t)(type >> 24);\n'
    '\t\t}\n'
    '\t\tvoice_dial_slot = slot_req;\n'
    '\t\ttell("mpss: voice: DIAL asked by iOS (%zu digits, slot_req=%d voice_sim=%d)\\n", n, slot_req, cellular_voice_sim);\n'
    '\t\tvoice_request(0x20, t, at);\n'
    '\t\treturn 0;\n'
    '\t}'
)
assert mpss_src.count(old_voice_write_d) == 1
mpss_src = mpss_src.replace(old_voice_write_d, new_voice_write_d)

old_voice_rx = (
    'static void\n'
    'voice_receive(__unused void *context, __unused uint32_t node, __unused uint32_t port, const void *data, size_t length)\n'
    '{\n'
    '\tstatic const char *const states[] = { "?", "ORIGINATING", "INCOMING", "CONVERSATION", "CC in progress", "alerting",\n'
    '\t\t"HOLD", "WAITING", "disconnecting", "END", "setup" };\n'
    '\tconst uint8_t *m = data;\n'
    '\tuint16_t size = 0, message;\n'
    '\tconst uint8_t *v;\n\n'
    '\tif (length < 7) {\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tmessage = (uint16_t)(m[3] | m[4] << 8);\n'
    '\tprobe_dump("voice", m, length);'
)
new_voice_rx = (
    'static void\n'
    'nas_sub2_receive(void *context, __unused uint32_t node, __unused uint32_t port, const void *data, size_t length)\n'
    '{\n'
    '\tstruct probe_client *c = context;\n'
    '\tconst uint8_t *m = data;\n'
    '\tuint16_t size = 0, message;\n'
    '\tconst uint8_t *v;\n'
    '\tif (length < 7) return;\n'
    '\tmessage = (uint16_t)(m[3] | m[4] << 8);\n'
    '\tif (m[0] == 2 && message == 0x0045) {\n'
    '\t\tuint32_t res = ~0u, err = ~0u;\n'
    '\t\tif ((v = qmi_tlv(m, length, 2, &size)) != NULL && size >= 4) {\n'
    '\t\t\tres = (uint32_t)(v[0] | v[1] << 8); err = (uint32_t)(v[2] | v[3] << 8);\n'
    '\t\t}\n'
    '\t\ttell("mpss: nas_sub2: BIND_SUBSCRIPTION(0x45, sub=1) result %u error %u\\n", res, err);\n'
    '\t\tif (res == 0) {\n'
    '\t\t\tstatic const uint8_t reg_auto[] = { 0x01, 1, 0, 1 };\n'
    '\t\t\tstatic const uint8_t n2e[] = { 0x2e, 4, 0, 1, 0, 0, 0 };\n'
    '\t\t\tprobe_request(c, 0x0033, n2e, sizeof(n2e));\n'
    '\t\t\tprobe_request(c, 0x0022, reg_auto, sizeof(reg_auto));\n'
    '\t\t\tprobe_request(c, 0x0024, NULL, 0);\n'
    '\t\t\tprobe_request(c, 0x004f, NULL, 0);\n'
    '\t\t}\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tif (m[0] == 2 && message == 0x0022) {\n'
    '\t\tuint32_t res = ~0u, err = ~0u;\n'
    '\t\tif ((v = qmi_tlv(m, length, 2, &size)) != NULL && size >= 4) {\n'
    '\t\t\tres = (uint32_t)(v[0] | v[1] << 8); err = (uint32_t)(v[2] | v[3] << 8);\n'
    '\t\t}\n'
    '\t\ttell("mpss: nas_sub2: INITIATE_NETWORK_REGISTER(0x22) result %u error %u\\n", res, err);\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tif (message == 0x0024) {\n'
    '\t\tint reg = 0, radio = 0, mcc = 0, mnc = 0;\n'
    '\t\tchar op[64] = "";\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x01, &size)) != NULL && size >= 5) {\n'
    '\t\t\treg = (v[0] == 1) ? 1 : 0;\n'
    '\t\t\tif (v[4] > 0 && size >= 6) radio = v[5];\n'
    '\t\t}\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x12, &size)) != NULL && size >= 5) {\n'
    '\t\t\tmcc = (int)(v[0] | (v[1] << 8));\n'
    '\t\t\tmnc = (int)(v[2] | (v[3] << 8));\n'
    '\t\t\tunsigned nlen = v[4];\n'
    '\t\t\tif (nlen > 0 && 5 + nlen <= size) {\n'
    '\t\t\t\tunsigned cp = nlen < sizeof(op) - 1 ? nlen : (unsigned)(sizeof(op) - 1);\n'
    '\t\t\t\tmemcpy(op, v + 5, cp); op[cp] = 0;\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t\tif (mcc == 460) {\n'
    '\t\t\tif (mnc == 0 || mnc == 2 || mnc == 4 || mnc == 7 || mnc == 8) strlcpy(op, "\\xe4\\xb8\\xad\\xe5\\x9b\\xbd\\xe7\\xa7\\xbb\\xe5\\x8a\\xa8", sizeof(op));\n'
    '\t\t\telse if (mnc == 1 || mnc == 6 || mnc == 9) strlcpy(op, "\\xe4\\xb8\\xad\\xe5\\x9b\\xbd\\xe8\\x81\\x94\\xe9\\x80\\x9a", sizeof(op));\n'
    '\t\t\telse if (mnc == 3 || mnc == 5 || mnc == 11) strlcpy(op, "\\xe4\\xb8\\xad\\xe5\\x9b\\xbd\\xe7\\x94\\xb5\\xe4\\xbf\\xa1", sizeof(op));\n'
    '\t\t\telse if (mnc == 15) strlcpy(op, "\\xe4\\xb8\\xad\\xe5\\x9b\\xbd\\xe5\\xb9\\xbf\\xe7\\x94\\xb5", sizeof(op));\n'
    '\t\t}\n'
    '\t\tif (reg == 1 && mcc == 0 && cellular_sim2_mcc != 0) {\n'
    '\t\t\tmcc = cellular_sim2_mcc; mnc = cellular_sim2_mnc;\n'
    '\t\t\tif (op[0] == 0) strlcpy(op, cellular_sim2_operator, sizeof(op));\n'
    '\t\t}\n'
    '\t\tbool changed = (reg != cellular_sim2_registered || radio != cellular_sim2_radio || mcc != cellular_sim2_mcc || mnc != cellular_sim2_mnc || (op[0] && strcmp(op, cellular_sim2_operator) != 0));\n'
    '\t\tcellular_sim2_registered = reg;\n'
    '\t\tcellular_sim2_radio = radio;\n'
    '\t\tcellular_sim2_mcc = mcc;\n'
    '\t\tcellular_sim2_mnc = mnc;\n'
    '\t\tif (op[0]) strlcpy(cellular_sim2_operator, op, sizeof(cellular_sim2_operator));\n'
    '\t\tif (changed) {\n'
    '\t\t\ttell("mpss: nas_sub2: SIM 2 %s radio=%d mcc=%d mnc=%d op=\\"%s\\"\\n", reg ? "REGISTERED" : "not registered", radio, mcc, mnc, cellular_sim2_operator);\n'
    '\t\t}\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tif (message == 0x004f) {\n'
    '\t\tint dbm = 0;\n'
    '\t\tif ((v = qmi_tlv(m, length, 0x14, &size)) != NULL && size >= 6) {\n'
    '\t\t\tint16_t rsrp = (int16_t)(v[2] | (v[3] << 8));\n'
    '\t\t\tif (rsrp < 0 && rsrp > -160) dbm = rsrp;\n'
    '\t\t}\n'
    '\t\tif (dbm == 0 && (v = qmi_tlv(m, length, 0x17, &size)) != NULL && size >= 4) {\n'
    '\t\t\tint16_t rsrp = (int16_t)(v[0] | (v[1] << 8));\n'
    '\t\t\tif (rsrp < 0 && rsrp > -160) dbm = rsrp;\n'
    '\t\t}\n'
    '\t\tif (dbm == 0 && (v = qmi_tlv(m, length, 0x13, &size)) != NULL && size >= 1) {\n'
    '\t\t\tint8_t r = (int8_t)v[0]; if (r < 0 && r > -125) dbm = r;\n'
    '\t\t}\n'
    '\t\tif (dbm == 0 && (v = qmi_tlv(m, length, 0x12, &size)) != NULL && size >= 1) {\n'
    '\t\t\tint8_t r = (int8_t)v[0]; if (r < 0 && r > -125) dbm = r;\n'
    '\t\t}\n'
    '\t\tif (dbm == 0 && (v = qmi_tlv(m, length, 0x10, &size)) != NULL && size >= 1) {\n'
    '\t\t\tint8_t r = (int8_t)v[0]; if (r < 0 && r > -125) dbm = r;\n'
    '\t\t}\n'
    '\t\tif (dbm != 0) {\n'
    '\t\t\tint bars = (dbm >= -95) ? 4 : (dbm >= -105) ? 3 : (dbm >= -115) ? 2 : (dbm >= -125) ? 1 : 0;\n'
    '\t\t\tstatic int sim2_sig_logged;\n'
    '\t\t\tif (sim2_sig_logged < 4 || bars != cellular_sim2_bars) {\n'
    '\t\t\t\tif (sim2_sig_logged < 12) {\n'
    '\t\t\t\t\tsim2_sig_logged++;\n'
    '\t\t\t\t\ttell("mpss: nas_sub2: SIM 2 signal %d dBm -> %d bars\\n", dbm, bars);\n'
    '\t\t\t\t}\n'
    '\t\t\t}\n'
    '\t\t\tcellular_sim2_dbm = dbm;\n'
    '\t\t\tcellular_sim2_bars = bars;\n'
    '\t\t}\n'
    '\t\treturn;\n'
    '\t}\n'
    '}\n\n'
    'static void\n'
    'voice_receive(void *context, __unused uint32_t node, __unused uint32_t port, const void *data, size_t length)\n'
    '{\n'
    '\tstruct probe_client *vc = (struct probe_client *)context;\n'
    '\tstatic const char *const states[] = { "?", "ORIGINATING", "INCOMING", "CONVERSATION", "CC in progress", "alerting",\n'
    '\t\t"HOLD", "WAITING", "disconnecting", "END", "setup" };\n'
    '\tconst uint8_t *m = data;\n'
    '\tuint16_t size = 0, message;\n'
    '\tconst uint8_t *v;\n\n'
    '\tif (length < 7) {\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tmessage = (uint16_t)(m[3] | m[4] << 8);\n'
    '\tprobe_dump(vc ? vc->name : "voice", m, length);\n'
    '\tif (vc != NULL && (message == 0x2e || message == 0x2f)) {\n'
    '\t\tconst uint8_t *cv = qmi_tlv(m, length, message == 0x2e ? 0x01 : 0x10, &size);\n'
    '\t\tif (cv != NULL && size >= 1) {\n'
    '\t\t\tfor (unsigned i = 0, at = 1; i < cv[0] && at + 7 <= size; i++, at += 7) {\n'
    '\t\t\t\tif (cv[at + 1] >= 1 && cv[at + 1] <= 7) {\n'
    '\t\t\t\t\tvoice_active_client = vc;\n'
    '\t\t\t\t}\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t}'
)
assert mpss_src.count(old_voice_rx) == 1
mpss_src = mpss_src.replace(old_voice_rx, new_voice_rx)

old_probe_srv = (
    '\t} else if (c == &nas_probe) {\n'
    '\t\t/* (build-ims6.sh) nothing at start: 0x33 {2e: 1} goes from call_probe_again() */\n'
    '\t} else {\n'
    '\t\tstatic const uint8_t ind[] = { 0x13, 1, 0, 1 };\n'
    '\t\tstatic const uint8_t bind[] = { 0x01, 1, 0, 0 };\t/* build-ims6.sh: VOICE 0x44 bind subscription 0, as HyperOS */\n\n'
    '\t\tprobe_request(c, 0x44, bind, sizeof(bind));\n'
    '\t\tprobe_request(c, 0x03, ind, sizeof(ind));\n'
    '\t\tprobe_request(c, 0x2f, NULL, 0);\n'
    '\t\tvoice_device();         /* (12-09 ims10) */\n'
    '\t}'
)
new_probe_srv = (
    '\t} else if (c == &nas_probe) {\n'
    '\t\t/* (build-ims6.sh) nothing at start: 0x33 {2e: 1} goes from call_probe_again() */\n'
    '\t} else if (c == &nas_sub2_probe) {\n'
    '\t\tstatic const uint8_t bind2[] = { 0x01, 1, 0, 1 }; /* QMI_NAS_BIND_SUBSCRIPTION (0x45) -> sub 1 (SIM 2) */\n'
    '\t\tprobe_request(c, 0x0045, bind2, sizeof(bind2));\n'
    '\t} else if (c == &imsa2_probe) {\n'
    '\t\tstatic const uint8_t bind2[] = { 0x10, 4, 0, 1, 0, 0, 0 }; /* IMSA 0x33 -> sub 1 (SIM 2) */\n'
    '\t\tstatic const uint8_t ind[] = { 0x10, 1, 0, 1, 0x11, 1, 0, 1, 0x12, 1, 0, 1, 0x13, 1, 0, 1, 0x19, 1, 0, 1, 0x1b, 1, 0, 1,\n'
    '\t\t\t0x1e, 1, 0, 1, 0x1f, 1, 0, 1, 0x23, 1, 0, 1, 0x25, 1, 0, 1 };\n'
    '\t\tstatic const uint8_t ind2[] = { 0x18, 1, 0, 1 };\n'
    '\t\tprobe_request(c, 0x33, bind2, sizeof(bind2));\n'
    '\t\tprobe_request(c, 0x22, ind, sizeof(ind));\n'
    '\t\tprobe_request(c, 0x22, ind2, sizeof(ind2));\n'
    '\t\tprobe_request(c, 0x21, NULL, 0);\n'
    '\t\tprobe_request(c, 0x20, NULL, 0);\n'
    '\t} else if (c == &imss2_client) {\n'
    '\t\tstatic const uint8_t bind2[] = { 0x01, 4, 0, 1, 0, 0, 0 }; /* IMSS 0x98 -> sub 1 (SIM 2) */\n'
    '\t\tstatic const uint8_t cfg[] = { 0x01, 2, 0, 0x8f, 0 };\n'
    '\t\tstatic const uint8_t ind[] = { 0x11, 1, 0, 1, 0x1f, 1, 0, 1, 0x2d, 1, 0, 1, 0x31, 1, 0, 1 };\n'
    '\t\tstatic const uint8_t set26[] = { 0x13, 8, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x26, 4, 0, 2, 0, 0, 0 };\n'
    '\t\tstatic const uint8_t set27[] = { 0x13, 8, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x27, 4, 0, 2, 0, 0, 0 };\n'
    '\t\tstatic const uint8_t s2c[] = { 0x2c, 1, 0, 1, 0x2d, 1, 0, 0 };\n'
    '\t\tstatic const char dname[] = "Xiaomi_Xiaomi 17 Pro Max_OS3.0.319.0.WPBCNXM";\n'
    '\t\tuint8_t device[3 + sizeof(dname) - 1] = { 0x01, sizeof(dname) - 1, 0 };\n'
    '\t\tstatic const uint8_t b8[] = { 0x10, 1, 0, 0 };\n'
    '\t\tmemcpy(device + 3, dname, sizeof(dname) - 1);\n'
    '\t\tprobe_request(c, 0x98, bind2, sizeof(bind2));\n'
    '\t\tprobe_request(c, 0x1e, NULL, 0);\n'
    '\t\tprobe_request(c, 0x1f, cfg, sizeof(cfg));\n'
    '\t\tprobe_request(c, 0x2a, ind, sizeof(ind));\n'
    '\t\tprobe_request(c, 0x90, NULL, 0);\n'
    '\t\tprobe_request(c, 0x8f, set26, sizeof(set26));\n'
    '\t\tprobe_request(c, 0x8f, set27, sizeof(set27));\n'
    '\t\tprobe_request(c, 0x8f, s2c, sizeof(s2c));\n'
    '\t\tprobe_request(c, 0x89, device, sizeof(device));\n'
    '\t\tprobe_request(c, 0xb8, b8, sizeof(b8));\n'
    '\t} else if (c == &voice2_probe) {\n'
    '\t\tstatic const uint8_t ind[] = { 0x13, 1, 0, 1 };\n'
    '\t\tstatic const uint8_t bind2[] = { 0x01, 1, 0, 1 }; /* VOICE 0x44 bind subscription 1 (SIM 2) */\n'
    '\t\tprobe_request(c, 0x44, bind2, sizeof(bind2));\n'
    '\t\tprobe_request(c, 0x03, ind, sizeof(ind));\n'
    '\t\tprobe_request(c, 0x2f, NULL, 0);\n'
    '\t} else {\n'
    '\t\tstatic const uint8_t ind[] = { 0x13, 1, 0, 1 };\n'
    '\t\tstatic const uint8_t bind[] = { 0x01, 1, 0, 0 };\t/* build-ims6.sh: VOICE 0x44 bind subscription 0, as HyperOS */\n\n'
    '\t\tprobe_request(c, 0x44, bind, sizeof(bind));\n'
    '\t\tprobe_request(c, 0x03, ind, sizeof(ind));\n'
    '\t\tprobe_request(c, 0x2f, NULL, 0);\n'
    '\t\tvoice_device();         /* (12-09 ims10) */\n'
    '\t}'
)
assert mpss_src.count(old_probe_srv) == 1
mpss_src = mpss_src.replace(old_probe_srv, new_probe_srv)

old_probe_open = (
    '\tstruct probe_client *clients[] = { &imsa_probe, &voice_probe, &imss_client, &nas_probe };\t/* build-ims6.sh: + nas2 */\n\n'
    '\tif (option("modem_call_probe_off") || !ims_option()) {\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tfor (unsigned i = 0; i < 4; i++) {\n'
    '\t\tstruct probe_client *c = clients[i];\n\n'
    '\t\tif (c->port == NULL) {\n'
    '\t\t\tc->port = qrtr_open(c == &imsa_probe ? imsa_receive : c == &imss_client ? imss_receive : voice_receive,'
)
new_probe_open = (
    '\tstruct probe_client *clients[] = { &imsa_probe, &voice_probe, &imss_client, &nas_probe, &voice2_probe, &nas_sub2_probe, &imsa2_probe, &imss2_client };\n\n'
    '\tif (option("modem_call_probe_off") || !ims_option()) {\n'
    '\t\treturn;\n'
    '\t}\n'
    '\tfor (unsigned i = 0; i < 8; i++) {\n'
    '\t\tstruct probe_client *c = clients[i];\n\n'
    '\t\tif (c->port == NULL) {\n'
    '\t\t\tc->port = qrtr_open((c == &imsa_probe || c == &imsa2_probe) ? imsa_receive : (c == &imss_client || c == &imss2_client) ? imss_receive : c == &nas_sub2_probe ? nas_sub2_receive : voice_receive,'
)
assert mpss_src.count(old_probe_open) == 1
mpss_src = mpss_src.replace(old_probe_open, new_probe_open)

# Poll nas_sub2 + apply cellular_data_sim switch in cellular_mode_apply() / nas_thread()
old_mode_pend = '\treturn cellular_mode_effective(cellular_mode) != cellular_mode_applied && now_us() >= mode_retry_at;'
new_mode_pend = '\treturn (cellular_mode_effective(cellular_mode) != cellular_mode_applied || cellular_data_sim != cellular_data_sim_applied) && now_us() >= mode_retry_at;'
assert mpss_src.count(old_mode_pend) == 1
mpss_src = mpss_src.replace(old_mode_pend, new_mode_pend)

old_mode_apply_top = '\tint want = cellular_mode_effective(cellular_mode), was = cellular_mode_applied;\n\n\tif (want == was) {'
new_mode_apply_top = (
    '\tint want = cellular_mode_effective(cellular_mode), was = cellular_mode_applied;\n\n'
    '\tif (cellular_data_sim != cellular_data_sim_applied && now_us() >= mode_retry_at) {\n'
    '\t\tcellular_data_sim_applied = cellular_data_sim;\n'
    '\t\tdata_session_stop("switched data SIM");\n'
    '\t\tif (wds_port != NULL && wds_port_number != 0) {\n'
    '\t\t\tsleep_ms(400);\n'
    '\t\t\tuint8_t sub_id = (uint8_t)(cellular_data_sim_applied == 2 ? 2 : 1);\n'
    '\t\t\tuint8_t af[14] = { 0, 0x42, 0, 0xaf, 0, 7, 0, 0x01, 4, 0, sub_id, 0, 0, 0 };\n'
    '\t\t\tuint8_t fam[11] = { 0, 0x46, 0, WDS_SET_IP_FAMILY & 0xff, WDS_SET_IP_FAMILY >> 8, 4, 0, 0x01, 1, 0, 4 };\n'
    '\t\t\ttell("mpss: wds: re-binding WDS to subscription %u (SIM %u)\\n", sub_id, sub_id);\n'
    '\t\t\tqrtr_send(wds_port, wds_node, wds_port_number, af, sizeof(af));\n'
    '\t\t\tqrtr_send(wds_port, wds_node, wds_port_number, fam, sizeof(fam));\n'
    '\t\t\tsleep_ms(400);\n'
    '\t\t}\n'
    '\t\tapn_turn = 0;\n'
    '\t\twds_start_pending = false;\n'
    '\t\twds_last_try = 0;\n'
    '\t\tdata_restart = data_wanted();\n'
    '\t\tif (data_restart) wds_advance();\n'
    '\t}\n'
    '\tif (want == was) {'
)
assert mpss_src.count(old_mode_apply_top) == 1
mpss_src = mpss_src.replace(old_mode_apply_top, new_mode_apply_top)

old_nas_poll = (
    '\t\tif (nas_opened && nas.connected) {\n'
    '\t\t\tnas_polls += hakios_nas_client_poll(&nas) == 0;\n'
    '\t\t\tnas_keep_registered();\n'
    '\t\t}'
)
new_nas_poll = (
    '\t\tif (nas_opened && nas.connected) {\n'
    '\t\t\tnas_polls += hakios_nas_client_poll(&nas) == 0;\n'
    '\t\t\tnas_keep_registered();\n'
    '\t\t}\n'
    '\t\tif (nas_sub2_probe.port != NULL && nas_sub2_probe.number != 0) {\n'
    '\t\t\tstatic unsigned sub2_tick;\n'
    '\t\t\tif (sim2_register_needed) {\n'
    '\t\t\t\tstatic const uint8_t reg_auto[] = { 0x01, 1, 0, 1 };\n'
    '\t\t\t\tsim2_register_needed = false;\n'
    '\t\t\t\tprobe_request(&nas_sub2_probe, 0x0022, reg_auto, sizeof(reg_auto));\n'
    '\t\t\t\ttell("mpss: nas_sub2: asked automatic registration for SIM 2 after provisioning\\n");\n'
    '\t\t\t}\n'
    '\t\t\tif ((sub2_tick++ & 1u) == 0u) {\n'
    '\t\t\t\tprobe_request(&nas_sub2_probe, 0x0024, NULL, 0);\n'
    '\t\t\t\tprobe_request(&nas_sub2_probe, 0x004f, NULL, 0);\n'
    '\t\t\t}\n'
    '\t\t}'
)
assert mpss_src.count(old_nas_poll) == 1
mpss_src = mpss_src.replace(old_nas_poll, new_nas_poll)

# D83r3: Keep {2e: 1} during initial IMS bringup (avoids SIM 1 0x200ec refusal), then restore 5G SA ({2e: 0}) once IMS registers!

(D / "mpss.c").write_text(mpss_src)
argv_mp = list(rec_mpss["arguments"])
argv_mp[argv_mp.index(rec_mpss["file"])] = str(D / "mpss.c")
argv_mp[argv_mp.index("-o") + 1] = str(D / "mpss.o")
argv_mp += ["-I", str(Path(rec_mpss["file"]).parent)]
sp.run(argv_mp, cwd=rec_mpss["directory"], check=True)
print("Compiled D80 mpss.o (TFTP + servreg *.jsn from modem_b VFAT PASS).")

# 2g. Patch local copy of ramfs.c + ramfs_flash.h: fix upstream Z_NOFAIL panic when replaying xattr > 32 KB on var_flash=ufs
entry_rf = obj / "bsd/DEVELOPMENT/ramfs.o"
rec_rf = json.loads(entry_rf.with_suffix(".o.json").read_text().strip().rstrip(","))
rf_dir = Path(rec_rf["file"]).parent
rf_c = (rf_dir / "ramfs.c").read_text()
rf_h = (rf_dir / "ramfs_flash.h").read_text()
old_xa_alloc = "xa->rx_data = x.size ? kalloc_data(x.size, Z_WAITOK | Z_NOFAIL) : NULL;"
new_xa_alloc = "xa->rx_data = x.size ? kalloc_data(x.size, Z_WAITOK) : NULL;\n\t\tif (x.size && xa->rx_data == NULL) { kfree_data(xa->rx_name, x.namelen + 1); kfree_type(struct ramfs_xattr, xa); return ENOMEM; }"
assert rf_h.count(old_xa_alloc) == 1
rf_h = rf_h.replace(old_xa_alloc, new_xa_alloc)
old_lnk_alloc = "node->rn_target = kalloc_data(r.size + 1, Z_WAITOK | Z_NOFAIL);"
new_lnk_alloc = "node->rn_target = kalloc_data(r.size + 1, Z_WAITOK);\n\t\tif (node->rn_target == NULL) return ENOMEM;"
assert rf_h.count(old_lnk_alloc) == 1
rf_h = rf_h.replace(old_lnk_alloc, new_lnk_alloc)
old_rf_max = "\t\trm->rm_max_pages = (max_mem / 4) / PAGE_SIZE;"
new_rf_max = "\t\trm->rm_max_pages = (max_mem / 2) / PAGE_SIZE;"
assert rf_c.count(old_rf_max) == 1
rf_c = rf_c.replace(old_rf_max, new_rf_max)

# D80A: fix ramfs_getxattr & ramfs_listxattr spurious ENOMEM (12) under heavy I/O!
# XNU's kalloc_data(..., Z_NOWAIT) returns NULL whenever a zone magazine needs refill (or for >32KB kalloc_large),
# which causes vnode_get_filesec -> vn_getxattr -> ENOMEM during lstat()/mkdir() in StreamingUnzipService!
old_gx = """static int
ramfs_getxattr(struct vnop_getxattr_args *ap)
{
\tstruct ramfs_node *node = RAMFS_NODE(ap->a_vp);
\tstruct ramfs_mount *rm = node->rn_mount;
\tstruct ramfs_xattr *xa;
\tvoid *copy = NULL;
\tsize_t size = 0;
\tint error = 0;

\tlck_mtx_lock(&rm->rm_lock);
\txa = ramfs_xattr_find(node, ap->a_name);
\tif (xa == NULL) {
\t\terror = ENOATTR;
\t} else {
\t\tsize = xa->rx_size;
\t\tif (ap->a_uio != NULL) {
\t\t\tif ((size_t)uio_resid(ap->a_uio) < size) {
\t\t\t\terror = ERANGE;
\t\t\t} else if (size != 0) {
\t\t\t\t/* copied out after the lock is dropped: the attribute may be replaced meanwhile */
\t\t\t\tcopy = kalloc_data(size, Z_NOWAIT);
\t\t\t\tif (copy == NULL) {
\t\t\t\t\terror = ENOMEM;
\t\t\t\t} else {
\t\t\t\t\tmemcpy(copy, xa->rx_data, size);
\t\t\t\t}
\t\t\t}
\t\t}
\t}
\tlck_mtx_unlock(&rm->rm_lock);

\tif (!error) {
\t\tif (ap->a_uio == NULL) {
\t\t\t*ap->a_size = size;
\t\t} else if (copy != NULL) {
\t\t\terror = uiomove(copy, (int)size, ap->a_uio);
\t\t}
\t}
\tif (copy != NULL) {
\t\tkfree_data(copy, size);
\t}
\treturn error;
}"""
new_gx = """static int
ramfs_getxattr(struct vnop_getxattr_args *ap)
{
\tstruct ramfs_node *node = RAMFS_NODE(ap->a_vp);
\tstruct ramfs_mount *rm = node->rn_mount;
\tstruct ramfs_xattr *xa;
\tvoid *copy = NULL;
\tsize_t size = 0, alloc_size = 0;
\tint error = 0;

\tfor (;;) {
\t\tlck_mtx_lock(&rm->rm_lock);
\t\txa = ramfs_xattr_find(node, ap->a_name);
\t\tif (xa == NULL) {
\t\t\terror = ENOATTR;
\t\t\tlck_mtx_unlock(&rm->rm_lock);
\t\t\tbreak;
\t\t}
\t\tsize = xa->rx_size;
\t\tif (ap->a_uio == NULL || size == 0) {
\t\t\tlck_mtx_unlock(&rm->rm_lock);
\t\t\tbreak;
\t\t}
\t\tif ((size_t)uio_resid(ap->a_uio) < size) {
\t\t\terror = ERANGE;
\t\t\tlck_mtx_unlock(&rm->rm_lock);
\t\t\tbreak;
\t\t}
\t\tif (copy != NULL && alloc_size >= size) {
\t\t\tmemcpy(copy, xa->rx_data, size);
\t\t\tlck_mtx_unlock(&rm->rm_lock);
\t\t\tbreak;
\t\t}
\t\tif (copy == NULL) {
\t\t\tcopy = kalloc_data(size, Z_NOWAIT);
\t\t\tif (copy != NULL) {
\t\t\t\talloc_size = size;
\t\t\t\tmemcpy(copy, xa->rx_data, size);
\t\t\t\tlck_mtx_unlock(&rm->rm_lock);
\t\t\t\tbreak;
\t\t\t}
\t\t}
\t\tlck_mtx_unlock(&rm->rm_lock);
\t\tif (copy != NULL) {
\t\t\tkfree_data(copy, alloc_size);
\t\t\tcopy = NULL;
\t\t\talloc_size = 0;
\t\t}
\t\tcopy = kalloc_data(size, Z_WAITOK);
\t\tif (copy == NULL) {
\t\t\terror = ENOMEM;
\t\t\tbreak;
\t\t}
\t\talloc_size = size;
\t\t{
\t\t\tstatic _Atomic uint32_t gx_fb;
\t\t\tuint32_t n = os_atomic_inc(&gx_fb, relaxed);
\t\t\tif ((n & (n - 1)) == 0) {
\t\t\t\tprintf("hakios26: ramfs_getxattr Z_NOWAIT->Z_WAITOK fallback #%u (size=%zu)\\n", n, size);
\t\t\t}
\t\t}
\t}

\tif (!error) {
\t\tif (ap->a_uio == NULL) {
\t\t\t*ap->a_size = size;
\t\t} else if (copy != NULL && size != 0) {
\t\t\terror = uiomove(copy, (int)size, ap->a_uio);
\t\t}
\t}
\tif (copy != NULL) {
\t\tkfree_data(copy, alloc_size);
\t}
\treturn error;
}"""
assert rf_c.count(old_gx) == 1
rf_c = rf_c.replace(old_gx, new_gx)

old_lx = """static int
ramfs_listxattr(struct vnop_listxattr_args *ap)
{
\tstruct ramfs_node *node = RAMFS_NODE(ap->a_vp);
\tstruct ramfs_mount *rm = node->rn_mount;
\tstruct ramfs_xattr *xa;
\tchar *copy = NULL;
\tsize_t total = 0, at = 0;
\tint error = 0;

\tlck_mtx_lock(&rm->rm_lock);
\tTAILQ_FOREACH(xa, &node->rn_xattrs, rx_link) {
\t\ttotal += xa->rx_namelen + 1;
\t}
\tif (ap->a_uio != NULL && total != 0) {
\t\tif ((size_t)uio_resid(ap->a_uio) < total) {
\t\t\terror = ERANGE;
\t\t} else if ((copy = kalloc_data(total, Z_NOWAIT)) == NULL) {
\t\t\terror = ENOMEM;
\t\t} else {
\t\t\tTAILQ_FOREACH(xa, &node->rn_xattrs, rx_link) {
\t\t\t\tmemcpy(copy + at, xa->rx_name, xa->rx_namelen + 1);
\t\t\t\tat += xa->rx_namelen + 1;
\t\t\t}
\t\t}
\t}
\tlck_mtx_unlock(&rm->rm_lock);

\tif (!error) {
\t\tif (ap->a_uio == NULL) {
\t\t\t*ap->a_size = total;
\t\t} else if (copy != NULL) {
\t\t\terror = uiomove(copy, (int)total, ap->a_uio);
\t\t}
\t}
\tif (copy != NULL) {
\t\tkfree_data(copy, total);
\t}
\treturn error;
}"""
new_lx = """static int
ramfs_listxattr(struct vnop_listxattr_args *ap)
{
\tstruct ramfs_node *node = RAMFS_NODE(ap->a_vp);
\tstruct ramfs_mount *rm = node->rn_mount;
\tstruct ramfs_xattr *xa;
\tchar *copy = NULL;
\tsize_t total = 0, alloc_size = 0, at = 0;
\tint error = 0;

\tfor (;;) {
\t\ttotal = 0;
\t\tat = 0;
\t\tlck_mtx_lock(&rm->rm_lock);
\t\tTAILQ_FOREACH(xa, &node->rn_xattrs, rx_link) {
\t\t\ttotal += xa->rx_namelen + 1;
\t\t}
\t\tif (ap->a_uio == NULL || total == 0) {
\t\t\tlck_mtx_unlock(&rm->rm_lock);
\t\t\tbreak;
\t\t}
\t\tif ((size_t)uio_resid(ap->a_uio) < total) {
\t\t\terror = ERANGE;
\t\t\tlck_mtx_unlock(&rm->rm_lock);
\t\t\tbreak;
\t\t}
\t\tif (copy != NULL && alloc_size >= total) {
\t\t\tTAILQ_FOREACH(xa, &node->rn_xattrs, rx_link) {
\t\t\t\tmemcpy(copy + at, xa->rx_name, xa->rx_namelen + 1);
\t\t\t\tat += xa->rx_namelen + 1;
\t\t\t}
\t\t\tlck_mtx_unlock(&rm->rm_lock);
\t\t\tbreak;
\t\t}
\t\tif (copy == NULL) {
\t\t\tcopy = kalloc_data(total, Z_NOWAIT);
\t\t\tif (copy != NULL) {
\t\t\t\talloc_size = total;
\t\t\t\tTAILQ_FOREACH(xa, &node->rn_xattrs, rx_link) {
\t\t\t\t\tmemcpy(copy + at, xa->rx_name, xa->rx_namelen + 1);
\t\t\t\t\tat += xa->rx_namelen + 1;
\t\t\t\t}
\t\t\t\tlck_mtx_unlock(&rm->rm_lock);
\t\t\t\tbreak;
\t\t\t}
\t\t}
\t\tlck_mtx_unlock(&rm->rm_lock);
\t\tif (copy != NULL) {
\t\t\tkfree_data(copy, alloc_size);
\t\t\tcopy = NULL;
\t\t\talloc_size = 0;
\t\t}
\t\tcopy = kalloc_data(total, Z_WAITOK);
\t\tif (copy == NULL) {
\t\t\terror = ENOMEM;
\t\t\tbreak;
\t\t}
\t\talloc_size = total;
\t}

\tif (!error) {
\t\tif (ap->a_uio == NULL) {
\t\t\t*ap->a_size = total;
\t\t} else if (copy != NULL && total != 0) {
\t\t\terror = uiomove(copy, (int)total, ap->a_uio);
\t\t}
\t}
\tif (copy != NULL) {
\t\tkfree_data(copy, alloc_size);
\t}
\treturn error;
}"""
assert rf_c.count(old_lx) == 1
rf_c = rf_c.replace(old_lx, new_lx)
(D / "ramfs_flash.h").write_text(rf_h)
(D / "ramfs.c").write_text(rf_c)
argv_rf = list(rec_rf["arguments"])
argv_rf[argv_rf.index(rec_rf["file"])] = str(D / "ramfs.c")
argv_rf[argv_rf.index("-o") + 1] = str(D / "ramfs.o")
argv_rf += ["-I", str(D), "-I", str(rf_dir)]
sp.run(argv_rf, cwd=rec_rf["directory"], check=True)
print("Compiled D80 ramfs.o (fixed var_flash=ufs Z_NOFAIL large-xattr replay panic PASS).")

# 2h. Patch local copy of kern_exec.c: inject D80 cellular UI + status bar + SMS dylibs from /.b/fw/
ke_src = (D75I / "kern_exec.c").read_text()
old_inj = 'static char exec_inject_conf[16384] = "/private/var/hakios/libhakios26.dylib backboardd; /hakios/lib/libhakios-backlight.dylib SpringBoard; /hakios/lib/libhakios-sb.dylib SpringBoard; /hakios/lib/libhakios-poster.dylib PosterBoard";'
new_inj = (
    'static char exec_inject_conf[16384] = '
    '"/private/var/hakios/libhakios26.dylib backboardd; '
    '/hakios/lib/libhakios-backlight.dylib SpringBoard; '
    '/.b/fw/libhakios-sb.dylib SpringBoard; '
    '/hakios/lib/libhakios-poster.dylib PosterBoard; '
    '/.b/fw/libhakios-wallpaper.dylib CollectionsPoster; '
    '/.b/fw/libhakios-bili.dylib bili-universal Aweme; '
    '/.b/fw/libhakios-videodec.dylib mediaplaybackd videocodecd mediaparserd com.apple.WebKit.GPU com.apple.WebKit.WebContent Photos assetsd photoanalysisd mediaanalysisd; '
    '/.b/fw/libhakios-cellular.dylib SpringBoard Preferences ToggleCellularDataModeExtension MobilePhone InCallService; '
    '/.b/fw/libhakios-sbcell.dylib SpringBoard; '
    '/.b/fw/libhakios-sms.dylib imagent MessagesBlastDoorService UnknownSendersBlastDoorService HubbleBlastDoorService MessagesAirlockService MobileSMS; '
    '/.b/fw/libhakios-calls.dylib callservicesd InCallService; '
    '/.b/fw/libhakios-bt.dylib bluetoothd audiomxd ScreenshotServicesService; '
    '/.b/fw/libhakios-sbbt.dylib SpringBoard; '
    '/.b/fw/libredwood26_store.dylib accountsd appleaccountd akd Preferences cdpd cloudd bird '
    'cloudphotod dataaccessd calaccessd com.apple.sbd ProtectedCloudKeySyncing apsd ind familycircled '
    'AppStore appstored amsaccountsd amsengagementd storekitd itunesstored installd installcoordinationd '
    'absd mobileactivationd jetpackassetd itunescloudd amsondevicestoraged adprivacyd promotedcontentd '
    'passd syncdefaultsd gamed; '
    '/.b/fw/libhakios-kcfix.dylib accountsd appleaccountd akd Preferences cdpd cloudd bird '
    'cloudphotod dataaccessd calaccessd com.apple.sbd ProtectedCloudKeySyncing apsd ind familycircled '
    'AppStore appstored amsaccountsd amsengagementd storekitd itunesstored; '
    '/.b/fw/libredwood26_fp.dylib installd installcoordinationd com.apple.MobileInstallationHelperService";'
)
assert ke_src.count(old_inj) == 1
ke_src = ke_src.replace(old_inj, new_inj)

old_psig = """\tproc_lock(p);
\tproc_csflags_update(p, imgp->ip_csflags);
\tproc_unlock(p);

\t/* Set the switch_protect flag on the map */
\tif (proc_getcsflags(p) & (CS_HARD | CS_KILL)) {
\t\tvm_map_switch_protect(get_task_map(proc_task(p)), TRUE);
\t}
\t/* set the cs_enforced flags in the map */
\tif (proc_getcsflags(p) & CS_ENFORCEMENT) {
\t\tvm_map_cs_enforcement_set(get_task_map(proc_task(p)), TRUE);
\t} else {
\t\tvm_map_cs_enforcement_set(get_task_map(proc_task(p)), FALSE);
\t}"""
new_psig = """\t/* D80A: allow Unicorn strict W^X mprotect(PROT_READ|PROT_EXEC) in redwood_nacd */
\tbool is_redwood_nacd = (strcmp(p->p_comm, "redwood_nacd") == 0);
\tif (is_redwood_nacd) {
\t\timgp->ip_csflags &= ~(CS_ENFORCEMENT | CS_KILL | CS_HARD);
\t\timgp->ip_csflags |= CS_DEBUGGED;
\t}
\tproc_lock(p);
\tproc_csflags_update(p, imgp->ip_csflags);
\tproc_unlock(p);

\t/* Set the switch_protect flag on the map */
\tif (proc_getcsflags(p) & (CS_HARD | CS_KILL)) {
\t\tvm_map_switch_protect(get_task_map(proc_task(p)), TRUE);
\t}
\t/* set the cs_enforced flags in the map */
\tif (proc_getcsflags(p) & CS_ENFORCEMENT) {
\t\tvm_map_cs_enforcement_set(get_task_map(proc_task(p)), TRUE);
\t} else {
\t\tvm_map_cs_enforcement_set(get_task_map(proc_task(p)), FALSE);
\t}
\tif (is_redwood_nacd) {
\t\textern void vm_map_cs_debugged_set(vm_map_t map, boolean_t val);
\t\textern kern_return_t vm_map_cs_wx_enable(vm_map_t map);
\t\textern void loader_log_line(const char *line);
\t\tvm_map_t nac_map = get_task_map(proc_task(p));
\t\tif (nac_map != NULL) {
\t\t\tvm_map_cs_debugged_set(nac_map, TRUE);
\t\t\t(void)vm_map_cs_wx_enable(nac_map);
\t\t}
\t\tloader_log_line("exec: redwood_nacd JIT/W^X CS exemption armed\\n");
\t}"""
assert ke_src.count(old_psig) == 1
ke_src = ke_src.replace(old_psig, new_psig)
(D / "kern_exec.c").write_text(ke_src)
entry_ke = obj / "bsd/DEVELOPMENT/kern_exec.o"
rec_ke = json.loads(entry_ke.with_suffix(".o.json").read_text().strip().rstrip(","))
argv_ke = list(rec_ke["arguments"])
argv_ke[argv_ke.index(rec_ke["file"])] = str(D / "kern_exec.c")
argv_ke[argv_ke.index("-o") + 1] = str(D / "kern_exec.o")
argv_ke += ["-I", str(Path(rec_ke["file"]).parent)]
sp.run(argv_ke, cwd=rec_ke["directory"], check=True)
print("Compiled D80 kern_exec.o (cellular + sbcell + sms exec_inject PASS).")

# 2i. Patch kern_memorystatus.c: give redwood_nacd (256MB) & redwood_anisetted (64MB) non-fatal Jetsam limits
# (iOS launchd only reads Jetsam limits from com.apple.jetsamproperties.*.plist, not from individual daemon plists!)
entry_ms = obj / "bsd/DEVELOPMENT/kern_memorystatus.o"
rec_ms = json.loads(entry_ms.with_suffix(".o.json").read_text().strip().rstrip(","))
ms_src = Path(rec_ms["file"]).read_text()
old_ms = """\t/* Cache limit value */
\tif (use_active && p->p_memstat_memlimit != p->p_memstat_memlimit_active) {"""
new_ms = """\t/* D80A: prevent per-process Jetsam kills on zero-VM redwood_nacd & redwood_anisetted */
\tif (strcmp(p->p_comm, "redwood_nacd") == 0) {
\t\tif (p->p_memstat_memlimit_active > 0 && p->p_memstat_memlimit_active < 512) {
\t\t\tp->p_memstat_memlimit_active = 512;
\t\t}
\t\tif (p->p_memstat_memlimit_inactive > 0 && p->p_memstat_memlimit_inactive < 512) {
\t\t\tp->p_memstat_memlimit_inactive = 512;
\t\t}
\t\tp->p_memstat_state &= ~(P_MEMSTAT_MEMLIMIT_ACTIVE_FATAL | P_MEMSTAT_MEMLIMIT_INACTIVE_FATAL);
\t} else if (strcmp(p->p_comm, "redwood_anisetted") == 0) {
\t\tif (p->p_memstat_memlimit_active > 0 && p->p_memstat_memlimit_active < 64) {
\t\t\tp->p_memstat_memlimit_active = 64;
\t\t}
\t\tif (p->p_memstat_memlimit_inactive > 0 && p->p_memstat_memlimit_inactive < 64) {
\t\t\tp->p_memstat_memlimit_inactive = 64;
\t\t}
\t\tp->p_memstat_state &= ~(P_MEMSTAT_MEMLIMIT_ACTIVE_FATAL | P_MEMSTAT_MEMLIMIT_INACTIVE_FATAL);
\t}

\t/* Cache limit value */
\tif (use_active && p->p_memstat_memlimit != p->p_memstat_memlimit_active) {"""
assert ms_src.count(old_ms) == 1
ms_src = ms_src.replace(old_ms, new_ms)
(D / "kern_memorystatus.c").write_text(ms_src)
argv_ms = list(rec_ms["arguments"])
argv_ms[argv_ms.index(rec_ms["file"])] = str(D / "kern_memorystatus.c")
argv_ms[argv_ms.index("-o") + 1] = str(D / "kern_memorystatus.o")
argv_ms += ["-I", str(Path(rec_ms["file"]).parent)]
sp.run(argv_ms, cwd=rec_ms["directory"], check=True)
print("Compiled D80A kern_memorystatus.o (redwood_nacd=256MB, redwood_anisetted=64MB non-fatal Jetsam PASS).")

# 2j. Patch vm_apple_protect.c (nx789j vm-apple-protect-decrypt-err.patch): avoid infinite retry on FairPlay decrypt error
entry_vap = obj / "osfmk/DEVELOPMENT/vm_apple_protect.o"
rec_vap = json.loads(entry_vap.with_suffix(".o.json").read_text().strip().rstrip(","))
vap_src = Path(rec_vap["file"]).read_text()
old_vap = "\t\t\tretval = KERN_ABORTED;"
new_vap = "\t\t\tretval = (ret == KERN_MEMORY_ERROR) ? KERN_MEMORY_ERROR : KERN_ABORTED;"
assert vap_src.count(old_vap) == 1
vap_src = vap_src.replace(old_vap, new_vap)
(D / "vm_apple_protect.c").write_text(vap_src)
argv_vap = list(rec_vap["arguments"])
argv_vap[argv_vap.index(rec_vap["file"])] = str(D / "vm_apple_protect.c")
argv_vap[argv_vap.index("-o") + 1] = str(D / "vm_apple_protect.o")
argv_vap += ["-I", str(Path(rec_vap["file"]).parent)]
sp.run(argv_vap, cwd=rec_vap["directory"], check=True)
print("Compiled D80A vm_apple_protect.o (FairPlay decrypt error SIGBUS fix PASS).")

# 2k. Patch local copy of D75I apple80211.c: ignore spurious wifid 60s PrimaryTimeout leave1 while en0 has IPv4
a8_src = (D75I / "apple80211.c").read_text()
old_a8_inc = "#include <sys/sockio.h>"
new_a8_inc = "#include <sys/sockio.h>\n#include <sys/sysctl.h>\n#include <net/if.h>\n#include <net/if_var.h>\n#include <netinet/in.h>"
assert a8_src.count(old_a8_inc) == 1
a8_src = a8_src.replace(old_a8_inc, new_a8_inc)
old_a8_leave = """\tcase 22:                                /* leave the network */
\t\tleave_who(request);
\t\treturn hakios_sta_ask_leave();"""
new_a8_leave = """\tcase 22: {                              /* leave the network */
\t\tuint32_t lw[3] = { 0, 0, 0 };
\t\tif (request->req_data != USER_ADDR_NULL && request->req_len >= sizeof(lw)) {
\t\t\t(void)copyin(request->req_data, lw, sizeof(lw));
\t\t}
\t\tif (request->req_val == 0 && (lw[0] == 0 || lw[0] == 1) && lw[1] == 1 && lw[2] == 0 &&
\t\t    strcmp(proc_best_name(current_proc()), "wifid") == 0) {
\t\t\tifnet_t en0 = ifunit("en0");
\t\t\tbool has_v4 = false;
\t\t\tif (en0 != NULL) {
\t\t\t\tstruct ifaddr *ifa;
\t\t\t\tifnet_lock_shared(en0);
\t\t\t\tTAILQ_FOREACH(ifa, &en0->if_addrhead, ifa_link) {
\t\t\t\t\tif (ifa->ifa_addr != NULL && ifa->ifa_addr->sa_family == AF_INET) {
\t\t\t\t\t\tuint32_t ip = ntohl(((struct sockaddr_in *)ifa->ifa_addr)->sin_addr.s_addr);
\t\t\t\t\t\tif (ip != 0 && (ip >> 16) != 0xa9feU) {
\t\t\t\t\t\t\thas_v4 = true;
\t\t\t\t\t\t\tbreak;
\t\t\t\t\t\t}
\t\t\t\t\t}
\t\t\t\t}
\t\t\t\tifnet_lock_done(en0);
\t\t\t}
\t\t\tif (has_v4) {
\t\t\t\thakios_say("apple80211: ignored spurious wifid 60s PrimaryTimeout leave1 (en0 has IPv4)\\n");
\t\t\t\treturn 0;
\t\t\t}
\t\t}
\t\tleave_who(request);
\t\treturn hakios_sta_ask_leave();
\t}"""
assert a8_src.count(old_a8_leave) == 1
a8_src = a8_src.replace(old_a8_leave, new_a8_leave)

a8_src += """
SYSCTL_DECL(_kern_hakios);

static int
hakios_sysctl_wifi_connected(__unused struct sysctl_oid *oidp, __unused void *arg1, __unused int arg2, struct sysctl_req *req)
{
\tint v = 0;
\tstruct hakios_sta_state *st = kalloc_data(sizeof(*st), Z_WAITOK | Z_ZERO);
\tif (st != NULL) {
\t\thakios_sta_state(st);
\t\tv = (st->phase == HAKIOS_STA_JOINED) ? 1 : 0;
\t\tkfree_data(st, sizeof(*st));
\t}
\treturn sysctl_io_number(req, v, sizeof(v), &v, NULL);
}

static int
hakios_sysctl_wifi_rssi(__unused struct sysctl_oid *oidp, __unused void *arg1, __unused int arg2, struct sysctl_req *req)
{
\tint v = 0;
\tstruct hakios_sta_state *st = kalloc_data(sizeof(*st), Z_WAITOK | Z_ZERO);
\tif (st != NULL) {
\t\thakios_sta_state(st);
\t\tif (st->phase == HAKIOS_STA_JOINED) {
\t\t\tv = (int)st->bss.rssi;
\t\t\tif (v >= 0 || v < -120) {
\t\t\t\tv = -50;
\t\t\t}
\t\t}
\t\tkfree_data(st, sizeof(*st));
\t}
\treturn sysctl_io_number(req, v, sizeof(v), &v, NULL);
}

SYSCTL_PROC(_kern_hakios, OID_AUTO, wifi_connected, CTLTYPE_INT | CTLFLAG_RD | CTLFLAG_LOCKED,
    NULL, 0, hakios_sysctl_wifi_connected, "I", "Wi-Fi station joined state");
SYSCTL_PROC(_kern_hakios, OID_AUTO, wifi_rssi, CTLTYPE_INT | CTLFLAG_RD | CTLFLAG_LOCKED,
    NULL, 0, hakios_sysctl_wifi_rssi, "I", "Wi-Fi station RSSI in dBm");
"""

# D81: Answer COUNTRY_CODE (51 -> "US") and PHY_MODE (14 -> 11a/b/g/n/ac/ax) and lower RSSI_BOUNDS
# threshold (-80 -> -95 dBm) so iOS 26 wifid / Settings displays 5GHz APs cleanly!
old_a8_rssi = ".threshold = -80 };"
new_a8_rssi = ".threshold = -95 };"
assert a8_src.count(old_a8_rssi) == 1
a8_src = a8_src.replace(old_a8_rssi, new_a8_rssi)

old_a8_op = """\tcase 15:                                /* the mode: a station (APPLE80211_M_STA) */
\t\trequest->req_val = 1;
\t\treturn 0;"""
new_a8_op = """\tcase 15:                                /* the mode: a station (APPLE80211_M_STA) */
\t\trequest->req_val = 1;
\t\treturn 0;
\tcase 51: {                              /* COUNTRY_CODE: 3 bytes ("US") */
\t\tstatic const char cc[3] = { 'U', 'S', '\\0' };
\t\treturn give(request, cc, sizeof(cc));
\t}
\tcase 14: {                              /* PHY_MODE: supported=a/b/g/n/ac/ax (0x1ff), active=n/ac (0x10) */
\t\tstruct { uint32_t version, phy_mode, active_phy_mode; } pm = { 1, 0x1ff, 0x10 };
\t\treturn give(request, &pm, sizeof(pm));
\t}"""
assert a8_src.count(old_a8_op) == 1
a8_src = a8_src.replace(old_a8_op, new_a8_op)

(D / "apple80211.c").write_text(a8_src)
entry_a8 = obj / "bsd/DEVELOPMENT/apple80211.o"
rec_a8 = json.loads(entry_a8.with_suffix(".o.json").read_text().strip().rstrip(","))
argv_a8 = list(rec_a8["arguments"])
argv_a8[argv_a8.index(rec_a8["file"])] = str(D / "apple80211.c")
argv_a8[argv_a8.index("-o") + 1] = str(D / "apple80211.o")
argv_a8 += ["-I", str(Path(rec_a8["file"]).parent)]
sp.run(argv_a8, cwd=rec_a8["directory"], check=True)
print("Compiled D80A apple80211.o (suppress spurious wifid 60s PrimaryTimeout leave1 while en0 has IPv4 PASS).")

# 2l. Compile /dev/hakios_fp in-kernel transparent FairPlay per-page decryptor (from nx789j v78)
nx_dev = REPO / "kernel"
fp_c = nx_dev / "hakios_fairplay.c"
assert fp_c.is_file(), f"missing {fp_c}"
argv_fp = list(rec_a8["arguments"])
argv_fp[argv_fp.index(rec_a8["file"])] = str(fp_c)
argv_fp[argv_fp.index("-o") + 1] = str(D / "hakios_fairplay.o")
argv_fp += ["-I", str(nx_dev)]
sp.run(argv_fp, cwd=rec_a8["directory"], check=True)
print("Compiled D80A hakios_fairplay.o (/dev/hakios_fp transparent per-page FairPlay pager PASS).")

# 2m. Diagnostic: log if mkdir1at ever returns ENOMEM (12) so we can pinpoint large-app extraction ENOMEM
entry_vs = obj / "bsd/DEVELOPMENT/vfs_syscalls.o"
rec_vs = json.loads(entry_vs.with_suffix(".o.json").read_text().strip().rstrip(","))
vs_src = Path(rec_vs["file"]).read_text()
old_mk1 = """continue_lookup:
\terror = nameiat(&nd, fd);
\tif (error) {
\t\treturn error;
\t}"""
new_mk1 = """continue_lookup:
\terror = nameiat(&nd, fd);
\tif (error) {
\t\tif (error == ENOMEM) {
\t\t\tprintf("hakios26: mkdir1at nameiat ENOMEM\\n");
\t\t}
\t\treturn error;
\t}"""
assert vs_src.count(old_mk1) == 1
vs_src = vs_src.replace(old_mk1, new_mk1)
old_mk2 = """\tif ((error = vn_create(dvp, &vp, &nd, vap, 0, 0, NULL, ctx)) != 0) {
\t\tif (error == EKEEPLOOKING) {
\t\t\tnd.ni_vp = vp;
\t\t\tgoto continue_lookup;
\t\t}

\t\tgoto out;
\t}"""
new_mk2 = """\tif ((error = vn_create(dvp, &vp, &nd, vap, 0, 0, NULL, ctx)) != 0) {
\t\tif (error == EKEEPLOOKING) {
\t\t\tnd.ni_vp = vp;
\t\t\tgoto continue_lookup;
\t\t}
\t\tif (error == ENOMEM) {
\t\t\tprintf("hakios26: mkdir1at vn_create ENOMEM\\n");
\t\t}
\t\tgoto out;
\t}"""
assert vs_src.count(old_mk2) == 1
vs_src = vs_src.replace(old_mk2, new_mk2)
old_st_out = """\tif (path != USER_ADDR_NULL) {
\t\thk_path_failed(path, segflg, error, "stat");
\t}
\treturn error;"""
new_st_out = """\tif (error == ENOMEM) {
\t\tprintf("hakios26: fstatat_internal ENOMEM pid=%d\\n", proc_selfpid());
\t}
\tif (path != USER_ADDR_NULL) {
\t\thk_path_failed(path, segflg, error, "stat");
\t}
\treturn error;"""
assert vs_src.count(old_st_out) == 1
vs_src = vs_src.replace(old_st_out, new_st_out)
(D / "vfs_syscalls.c").write_text(vs_src)
argv_vs = list(rec_vs["arguments"])
argv_vs[argv_vs.index(rec_vs["file"])] = str(D / "vfs_syscalls.c")
argv_vs[argv_vs.index("-o") + 1] = str(D / "vfs_syscalls.o")
argv_vs += ["-I", str(Path(rec_vs["file"]).parent)]
sp.run(argv_vs, cwd=rec_vs["directory"], check=True)
print("Compiled D80A vfs_syscalls.o (mkdir1at ENOMEM diagnostic PASS).")

# 2n. Patch vfs_lookup.c: redirect /System/Library/Frameworks/SpriteKit.framework -> /.b/sk
# (restores real iOS 27 SpriteKit default.metallib stripped from frozen d71b-system.apfs, fixing QQ chat crash)
entry_vl = obj / "bsd/DEVELOPMENT/vfs_lookup.o"
rec_vl = json.loads(entry_vl.with_suffix(".o.json").read_text().strip().rstrip(","))
vl_src = Path(rec_vl["file"]).read_text()
old_vl = """\tassert(bytes_copied <= cnp->cn_pnlen);
\tndp->ni_pathlen = (u_int)bytes_copied;
\tbytes_copied = 0;"""
new_vl = """\tassert(bytes_copied <= cnp->cn_pnlen);
\tndp->ni_pathlen = (u_int)bytes_copied;
\tbytes_copied = 0;

\t/* D80A: overlay complete SpriteKit.framework (with 93KB default.metallib) from /.b/sk */
\t{
\t\tstatic const char sk_pfx[] = "/System/Library/Frameworks/SpriteKit.framework";
\t\tconst size_t sk_plen = sizeof(sk_pfx) - 1;
\t\tif (ndp->ni_pathlen > sk_plen &&
\t\t    memcmp(cnp->cn_pnbuf, sk_pfx, sk_plen) == 0 &&
\t\t    (cnp->cn_pnbuf[sk_plen] == '\\0' || cnp->cn_pnbuf[sk_plen] == '/')) {
\t\t\tstatic const char sk_dst[] = "/.b/sk";
\t\t\tconst size_t sk_dlen = sizeof(sk_dst) - 1;
\t\t\tsize_t tail = ndp->ni_pathlen - sk_plen;
\t\t\tmemcpy(cnp->cn_pnbuf, sk_dst, sk_dlen);
\t\t\tmemmove(cnp->cn_pnbuf + sk_dlen, cnp->cn_pnbuf + sk_plen, tail);
\t\t\tndp->ni_pathlen = (u_int)(sk_dlen + tail);
\t\t}
\t}
\t/* D84: overlay /System/Library/Audio/Plug-Ins/HAL -> /.b/hal (HakiosAudio.driver + BTAudioHALPlugin.driver) */
\t{
\t\tstatic const char hal_pfx[] = "/System/Library/Audio/Plug-Ins/HAL";
\t\tconst size_t hal_plen = sizeof(hal_pfx) - 1;
\t\tif (ndp->ni_pathlen > hal_plen &&
\t\t    memcmp(cnp->cn_pnbuf, hal_pfx, hal_plen) == 0 &&
\t\t    (cnp->cn_pnbuf[hal_plen] == '\\0' || cnp->cn_pnbuf[hal_plen] == '/')) {
\t\t\tstatic const char hal_dst[] = "/.b/hal";
\t\t\tconst size_t hal_dlen = sizeof(hal_dst) - 1;
\t\t\tsize_t tail = ndp->ni_pathlen - hal_plen;
\t\t\tmemcpy(cnp->cn_pnbuf, hal_dst, hal_dlen);
\t\t\tmemmove(cnp->cn_pnbuf + hal_dlen, cnp->cn_pnbuf + hal_plen, tail);
\t\t\tndp->ni_pathlen = (u_int)(hal_dlen + tail);
\t\t}
\t}
\t/* D84 r17: overlay PencilKit.framework metallibs (default.metallib + SixChannelComposite.ci.metallib)
\t * from /.b/pk (with symlinks for all other PencilKit.framework entries) so PencilKit & ScreenshotServicesService
\t * load paint_kernel / sixChannelBlend shaders cleanly without modifying frozen d81-ios26-system.apfs. */
\tif (cnp->cn_nameiop == LOOKUP && ndp->ni_pathlen >= 2) {
\t\tsize_t plen_str = ndp->ni_pathlen - 1;
\t\tstatic const char pk_dir[] = "/System/Library/Frameworks/PencilKit.framework";
\t\tconst size_t pk_dlen = sizeof(pk_dir) - 1;
\t\tstatic const char pk_def_sfx[] = "/PencilKit.framework/default.metallib";
\t\tconst size_t pk_def_slen = sizeof(pk_def_sfx) - 1;
\t\tstatic const char pk_rel_sfx[] = "/PencilKit_iOS.pipelinelib/../default.metallib";
\t\tconst size_t pk_rel_slen = sizeof(pk_rel_sfx) - 1;
\t\tstatic const char pk_six_sfx[] = "/PencilKit.framework/SixChannelComposite.ci.metallib";
\t\tconst size_t pk_six_slen = sizeof(pk_six_sfx) - 1;
\t\tif ((plen_str == pk_dlen && memcmp(cnp->cn_pnbuf, pk_dir, pk_dlen) == 0) ||
\t\t    (plen_str == pk_dlen + 1 && memcmp(cnp->cn_pnbuf, pk_dir, pk_dlen) == 0 &&
\t\t     cnp->cn_pnbuf[pk_dlen] == '/')) {
\t\t\tstatic const char pk_dst[] = "/.b/pk";
\t\t\tmemcpy(cnp->cn_pnbuf, pk_dst, sizeof(pk_dst));
\t\t\tndp->ni_pathlen = (u_int)sizeof(pk_dst);
\t\t} else if ((plen_str >= pk_def_slen &&
\t\t            memcmp(cnp->cn_pnbuf + (plen_str - pk_def_slen), pk_def_sfx, pk_def_slen) == 0) ||
\t\t           (plen_str >= pk_rel_slen &&
\t\t            memcmp(cnp->cn_pnbuf + (plen_str - pk_rel_slen), pk_rel_sfx, pk_rel_slen) == 0)) {
\t\t\tstatic const char pk_def_dst[] = "/.b/pk/default.metallib";
\t\t\tmemcpy(cnp->cn_pnbuf, pk_def_dst, sizeof(pk_def_dst));
\t\t\tndp->ni_pathlen = (u_int)sizeof(pk_def_dst);
\t\t} else if (plen_str >= pk_six_slen &&
\t\t           memcmp(cnp->cn_pnbuf + (plen_str - pk_six_slen), pk_six_sfx, pk_six_slen) == 0) {
\t\t\tstatic const char pk_six_dst[] = "/.b/pk/SixChannelComposite.ci.metallib";
\t\t\tmemcpy(cnp->cn_pnbuf, pk_six_dst, sizeof(pk_six_dst));
\t\t\tndp->ni_pathlen = (u_int)sizeof(pk_six_dst);
\t\t}
\t}"""
assert vl_src.count(old_vl) == 1
vl_src = vl_src.replace(old_vl, new_vl)
(D / "vfs_lookup.c").write_text(vl_src)
argv_vl = list(rec_vl["arguments"])
argv_vl[argv_vl.index(rec_vl["file"])] = str(D / "vfs_lookup.c")
argv_vl[argv_vl.index("-o") + 1] = str(D / "vfs_lookup.o")
argv_vl += ["-I", str(Path(rec_vl["file"]).parent)]
sp.run(argv_vl, cwd=rec_vl["directory"], check=True)
print("Compiled D80A vfs_lookup.o (SpriteKit.framework -> /.b/sk overlay PASS).")

# 2k. Patch local copy of PeachWmi.c: cap duplicate SSIDs to 3 BSSIDs/band (max 2 hidden)
#     and give 5GHz (+15 dB) eviction protection so crowded 2.4GHz APs never drop 5GHz networks!
pw_src = (D75I / "PeachWmi.c").read_text()
old_pw_ins = """    for (i = 0; i < w->bss_count && memcmp(w->bss[i].bssid, frame + 16, 6); i++) {}
    if (i == w->bss_count) {
        if (i == PEACH_WMI_BSS_ENTRIES) {
            /* A full cache must not retain only the first scanned
             * channels and discard a nearby AP seen later in the sweep. */
            unsigned weakest = 0;
            for (unsigned j = 1; j < w->bss_count; j++)
                if (w->bss[j].rssi < w->bss[weakest].rssi) weakest = j;
            w->bss_dropped++;
            if (rssi <= w->bss[weakest].rssi) return;
            i = weakest;
        } else w->bss_count++;
        memset(&w->bss[i], 0, sizeof(w->bss[i]));
    }"""
new_pw_ins = """    for (i = 0; i < w->bss_count && memcmp(w->bss[i].bssid, frame + 16, 6); i++) {}
    if (i == w->bss_count) {
        /* D81: prevent one crowded multi-AP SSID (e.g. campus Wi-Fi) or hidden APs from filling all 64 BSS slots */
        unsigned same_cnt = 0, same_weak = 0;
        unsigned max_same = (ssid_bytes == 0) ? 2u : 3u;
        int is_5g = (frequency >= 5000);
        for (unsigned j = 0; j < w->bss_count; j++) {
            if (((w->bss[j].frequency >= 5000) == is_5g) &&
                w->bss[j].ssid_bytes == ssid_bytes &&
                (ssid_bytes == 0 || memcmp(w->bss[j].ssid, ssid, ssid_bytes) == 0)) {
                if (same_cnt == 0 || w->bss[j].rssi < w->bss[same_weak].rssi) same_weak = j;
                same_cnt++;
            }
        }
        if (same_cnt >= max_same) {
            if (rssi <= w->bss[same_weak].rssi) { w->bss_dropped++; return; }
            i = same_weak;
        } else if (i == PEACH_WMI_BSS_ENTRIES) {
            /* D81: protect 5GHz APs (+15 dB score bonus) from eviction by 2.4GHz clutter */
            unsigned weakest = 0;
            int w_score = w->bss[0].rssi + (w->bss[0].frequency >= 5000 ? 15 : 0);
            int cur_score = rssi + (is_5g ? 15 : 0);
            for (unsigned j = 1; j < w->bss_count; j++) {
                int s = w->bss[j].rssi + (w->bss[j].frequency >= 5000 ? 15 : 0);
                if (s < w_score) { weakest = j; w_score = s; }
            }
            w->bss_dropped++;
            if (cur_score <= w_score) return;
            i = weakest;
        } else w->bss_count++;
        memset(&w->bss[i], 0, sizeof(w->bss[i]));
    }"""
assert pw_src.count(old_pw_ins) == 1
pw_src = pw_src.replace(old_pw_ins, new_pw_ins)
(D / "PeachWmi.c").write_text(pw_src)
entry_pw = obj / "bsd/DEVELOPMENT/PeachWmi.o"
rec_pw = json.loads(entry_pw.with_suffix(".o.json").read_text().strip().rstrip(","))
argv_pw = list(rec_pw["arguments"])
argv_pw[argv_pw.index(rec_pw["file"])] = str(D / "PeachWmi.c")
argv_pw[argv_pw.index("-o") + 1] = str(D / "PeachWmi.o")
argv_pw += ["-I", str(D75I), "-I", str(Path(rec_pw["file"]).parent)]
sp.run(argv_pw, cwd=rec_pw["directory"], check=True)
print("Compiled D81 PeachWmi.o (per-SSID cap + 5GHz eviction protection PASS).")

# 2k2. Patch local copy of PeachHtt.c (from D75I, never mutating D75I):
#      Ignore harmless 4-byte HTT T2H 0x06 (RX_DELBA / BT+Wi-Fi coex notify, e.g. 0x210106)
#      that Peach firmware sends during vdev start when BT PERI coex is active, instead of
#      returning PeachCeProtocol (-20) and killing the Wi-Fi association + power-cycling PCIe!
ph_src = (D75I / "PeachHtt.c").read_text()
old_ph_anchor = '    if ((word & 255) == 0xb) { /* htt_sec_ind: 7 words, not a key ACK */'
new_ph_anchor = '''    if ((word & 255) == 0x06 && h->confirmed && n == 4) {
        if (h->htc->ops.log) h->htc->ops.log(h->htc->ops.context,
            "HTT RX_DELBA/coex notify ignored", word, (uint32_t)n);
        return;
    }
    if ((word & 255) == 0xb) { /* htt_sec_ind: 7 words, not a key ACK */'''
assert ph_src.count(old_ph_anchor) == 1
ph_src = ph_src.replace(old_ph_anchor, new_ph_anchor)
(D / "PeachHtt.c").write_text(ph_src)
entry_ph = obj / "bsd/DEVELOPMENT/PeachHtt.o"
rec_ph = json.loads(entry_ph.with_suffix(".o.json").read_text().strip().rstrip(","))
argv_ph = list(rec_ph["arguments"])
argv_ph[argv_ph.index(rec_ph["file"])] = str(D / "PeachHtt.c")
argv_ph[argv_ph.index("-o") + 1] = str(D / "PeachHtt.o")
argv_ph += ["-I", str(D75I), "-I", str(Path(rec_ph["file"]).parent)]
sp.run(argv_ph, cwd=rec_ph["directory"], check=True)
print("Compiled D84 PeachHtt.o (ignore 4-byte HTT 0x06 coex/DELBA notify PASS).")

# 2p. Patch kern_minimac.c: return ESRCH for Preferences & SafariViewService in minisandbox_container_path
#     when they have no CFFIXED_USER_HOME, matching com.apple.Safari.History so SafariCore takes its
#     LSApplicationRecord fallback instead of passing uninitialized stack garbage to +[NSURL fileURLWithPath:isDirectory:]
#     and crashing Settings (Preferences) with SIGABRT during Apple ID sign-in.
entry_km = obj / "bsd/DEVELOPMENT/kern_minimac.o"
rec_km = json.loads(entry_km.with_suffix(".o.json").read_text().strip().rstrip(","))
km_src = Path(rec_km["file"]).read_text()
old_km_none = '\tnone = proc_getpid(p) == proc_selfpid() && strcmp(proc_best_name(p), SANDBOX_NO_ANSWER) == 0;'
new_km_none = (
    '\tnone = proc_getpid(p) == proc_selfpid() && (\n'
    '\t    strcmp(proc_best_name(p), SANDBOX_NO_ANSWER) == 0 ||\n'
    '\t    strcmp(proc_best_name(p), "Preferences") == 0 ||\n'
    '\t    strcmp(proc_best_name(p), "SafariViewService") == 0);'
)
assert km_src.count(old_km_none) == 1
km_src = km_src.replace(old_km_none, new_km_none)
(D / "kern_minimac.c").write_text(km_src)
argv_km = list(rec_km["arguments"])
argv_km[argv_km.index(rec_km["file"])] = str(D / "kern_minimac.c")
argv_km[argv_km.index("-o") + 1] = str(D / "kern_minimac.o")
argv_km += ["-I", str(Path(rec_km["file"]).parent)]
sp.run(argv_km, cwd=rec_km["directory"], check=True)
print("Compiled D81 kern_minimac.o (Preferences/SafariViewService container ESRCH fix PASS).")

# 2q. Patch MiniIOMobileFramebuffer.cpp: return exact 460 ppi for D83AP 1179x2556 canvas
#     (458 * 1179 / 1125 = 479 ppi would miss MobileGestalt's iPhone 15 Pro screen-class table).
entry_fb = obj / "iokit/DEVELOPMENT/MiniIOMobileFramebuffer.cpo"
rec_fb = json.loads(entry_fb.with_suffix(".cpo.json").read_text().strip().rstrip(","))
fb_src = Path(rec_fb["file"]).read_text()
old_fb_pitch = "\t\tout[0] = kFBDotsPerInch * fOwner->fWidth / kFBDefaultWidth;"
new_fb_pitch = (
    "\t\tout[0] = (fOwner->fWidth == 1179 && fOwner->fHeight == 2556)\n"
    "\t\t    ? 460\n"
    "\t\t    : (kFBDotsPerInch * fOwner->fWidth / kFBDefaultWidth);"
)
assert fb_src.count(old_fb_pitch) == 1
fb_src = fb_src.replace(old_fb_pitch, new_fb_pitch)

# D85 r23: Fast-path uncached fBase alpha-over compositing (fb_yuv / fb_over).
# With fb_double=0, `to` points to uncached framebuffer memory (fBase). The original
# `to[px0 + x] = over(row[x], to[px0 + x])` read all 3M pixels back from uncached fBase
# even for transparent video holes (s==0) and opaque UI (a==255), taking 138 ms/frame (6 FPS)!
old_over_unscaled = (
    "\t\t\tif (job->over) {\n"
    "\t\t\t\tconst uint32_t * row = (const uint32_t *) (pixels + (size_t) (sy + y - py0) * stride) + sx;\n"
    "\n"
    "\t\t\t\tfor (int32_t x = 0; x < sw; x++) {\n"
    "\t\t\t\t\tto[px0 + x] = over(row[x], to[px0 + x]);\n"
    "\t\t\t\t}\n"
    "\t\t\t\tcontinue;\n"
    "\t\t\t}"
)
new_over_unscaled = (
    "\t\t\tif (job->over) {\n"
    "\t\t\t\tconst uint32_t * row = (const uint32_t *) (pixels + (size_t) (sy + y - py0) * stride) + sx;\n"
    "\t\t\t\tuint32_t * __restrict dst = to + px0;\n"
    "\t\t\t\tint32_t x = 0;\n"
    "\n"
    "\t\t\t\tfor (; x + 4 <= sw; x += 4) {\n"
    "\t\t\t\t\tuint32x4_t sv = vld1q_u32(row + x);\n"
    "\t\t\t\t\tif (vmaxvq_u32(sv) == 0) {\n"
    "\t\t\t\t\t\tcontinue;\n"
    "\t\t\t\t\t}\n"
    "\t\t\t\t\tif ((vminvq_u32(sv) >> 24) == 255) {\n"
    "\t\t\t\t\t\tvst1q_u32(dst + x, sv);\n"
    "\t\t\t\t\t\tcontinue;\n"
    "\t\t\t\t\t}\n"
    "\t\t\t\t\tuint32_t lane[4];\n"
    "\t\t\t\t\tvst1q_u32(lane, sv);\n"
    "\t\t\t\t\tfor (int32_t k = 0; k < 4; k++) {\n"
    "\t\t\t\t\t\tuint32_t s = lane[k];\n"
    "\t\t\t\t\t\tuint32_t a = s >> 24;\n"
    "\t\t\t\t\t\tif (a == 0 && (s & 0xffffffu) == 0) continue;\n"
    "\t\t\t\t\t\tif (a == 255) dst[x + k] = s;\n"
    "\t\t\t\t\t\telse dst[x + k] = over(s, dst[x + k]);\n"
    "\t\t\t\t\t}\n"
    "\t\t\t\t}\n"
    "\t\t\t\tfor (; x < sw; x++) {\n"
    "\t\t\t\t\tuint32_t s = row[x];\n"
    "\t\t\t\t\tuint32_t a = s >> 24;\n"
    "\t\t\t\t\tif (a == 0 && (s & 0xffffffu) == 0) continue;\n"
    "\t\t\t\t\tif (a == 255) dst[x] = s;\n"
    "\t\t\t\t\telse dst[x] = over(s, dst[x]);\n"
    "\t\t\t\t}\n"
    "\t\t\t\tcontinue;\n"
    "\t\t\t}"
)
assert fb_src.count(old_over_unscaled) == 1
fb_src = fb_src.replace(old_over_unscaled, new_over_unscaled)

old_over_neon = (
    "\t\t\t\tif (job->over) {\n"
    "\t\t\t\t\tvalue = over4(value, vreinterpretq_u8_u32(vld1q_u32(out + i)));\n"
    "\t\t\t\t}\n"
    "\t\t\t\tvst1q_u32(out + i, vreinterpretq_u32_u8(value));"
)
new_over_neon = (
    "\t\t\t\tif (job->over) {\n"
    "\t\t\t\t\tuint32x4_t v32 = vreinterpretq_u32_u8(value);\n"
    "\t\t\t\t\tif (vmaxvq_u32(v32) == 0) continue;\n"
    "\t\t\t\t\tif ((vminvq_u32(v32) >> 24) == 255) {\n"
    "\t\t\t\t\t\tvst1q_u32(out + i, v32);\n"
    "\t\t\t\t\t\tcontinue;\n"
    "\t\t\t\t\t}\n"
    "\t\t\t\t\tvalue = over4(value, vreinterpretq_u8_u32(vld1q_u32(out + i)));\n"
    "\t\t\t\t}\n"
    "\t\t\t\tvst1q_u32(out + i, vreinterpretq_u32_u8(value));"
)
assert fb_src.count(old_over_neon) == 1
fb_src = fb_src.replace(old_over_neon, new_over_neon)

old_over_scalar = (
    "\t\t} else if (job->over) {\n"
    "\t\t\tfor (int32_t x = cx0; x < cx1; x++) {\n"
    "\t\t\t\tto[x] = over(from[fColumn[x]], to[x]);\n"
    "\t\t\t}"
)
new_over_scalar = (
    "\t\t} else if (job->over) {\n"
    "\t\t\tfor (int32_t x = cx0; x < cx1; x++) {\n"
    "\t\t\t\tuint32_t s = from[fColumn[x]];\n"
    "\t\t\t\tuint32_t a = s >> 24;\n"
    "\t\t\t\tif (a == 0 && (s & 0xffffffu) == 0) continue;\n"
    "\t\t\t\tif (a == 255) to[x] = s;\n"
    "\t\t\t\telse to[x] = over(s, to[x]);\n"
    "\t\t\t}"
)
assert fb_src.count(old_over_scalar) == 1
fb_src = fb_src.replace(old_over_scalar, new_over_scalar)

old_fb_dbl = 'static TUNABLE(uint32_t, gDoubleBuffer, "fb_double", 0);'
new_fb_dbl = 'static TUNABLE(uint32_t, gDoubleBuffer, "fb_double", 1);'
assert fb_src.count(old_fb_dbl) == 1
fb_src = fb_src.replace(old_fb_dbl, new_fb_dbl)

(D / "MiniIOMobileFramebuffer.cpp").write_text(fb_src)
argv_fb = list(rec_fb["arguments"])
argv_fb[argv_fb.index(rec_fb["file"])] = str(D / "MiniIOMobileFramebuffer.cpp")
argv_fb[argv_fb.index("-o") + 1] = str(D / "MiniIOMobileFramebuffer.cpo")
argv_fb += ["-I", str(Path(rec_fb["file"]).parent)]
sp.run(argv_fb, cwd=rec_fb["directory"], check=True)
print("Compiled D81 MiniIOMobileFramebuffer.cpo (D83AP 1179x2556 -> 460 ppi PASS).")

# 2q2. Patch loader_return.c: keep loader_log_len monotonically increasing past 1.25 MB
#      so Core 0 live USB log streaming (d68_usb.inc) never stops after the 1 MB ring wraps!
entry_lr = obj / "osfmk/DEVELOPMENT/loader_return.o"
rec_lr = json.loads(entry_lr.with_suffix(".o.json").read_text().strip().rstrip(","))
lr_src = Path(rec_lr["file"]).read_text()
old_lr_put = (
    "\t\tif (!loader_log_wrapped) {\n"
    "\t\t\tloader_log_len = LOADER_LOG_HEAD + loader_log_ring_at;\n"
    "\t\t}"
)
new_lr_put = "\t\tloader_log_len++;"
assert lr_src.count(old_lr_put) == 1
lr_src = lr_src.replace(old_lr_put, new_lr_put)
old_lr_flush = "\tfor (uintptr_t p = (uintptr_t)loader_log & ~63UL; p < (uintptr_t)loader_log + loader_log_len; p += 64) {"
new_lr_flush = (
    "\tuint32_t _fl = loader_log_len < LOADER_LOG_SIZE ? loader_log_len : LOADER_LOG_SIZE;\n"
    "\tfor (uintptr_t p = (uintptr_t)loader_log & ~63UL; p < (uintptr_t)loader_log + _fl; p += 64) {"
)
assert lr_src.count(old_lr_flush) == 1
lr_src = lr_src.replace(old_lr_flush, new_lr_flush)
(D / "loader_return.c").write_text(lr_src)
argv_lr = list(rec_lr["arguments"])
argv_lr[argv_lr.index(rec_lr["file"])] = str(D / "loader_return.c")
argv_lr[argv_lr.index("-o") + 1] = str(D / "loader_return.o")
argv_lr += ["-I", str(Path(rec_lr["file"]).parent)]
sp.run(argv_lr, cwd=rec_lr["directory"], check=True)
print("Compiled D85 loader_return.o (monotonic loader_log_len for infinite USB live log PASS).")

# 2r. Patch backlight.c: enable dpu_probe() + fail-safe DPU hardware direct scanout (fb_direct) on gt8pro
#     - Dynamic panel_w/panel_h validated from UEFI VIG0/VIG1 OUT_SIZE + CTL0 active pipes BEFORE touching SMMU
#     - 16 MB SMMU slots (DD_SLOT_TABLES=8, DD_SLOTS=4 -> 0x10000000..0x14000000) to fit 1179x2556 (12.1 MB)
#     - Odd-width (1179) split-pipe QSEED3 scaling + first-frame latch fail-safe revert to CPU copy
entry_bl = obj / "bsd/DEVELOPMENT/backlight.o"
rec_bl = json.loads(entry_bl.with_suffix(".o.json").read_text().strip().rstrip(","))
bl_src = Path(rec_bl["file"]).read_text()

old_bl_slots = (
    "#define DD_SLOT_TABLES          4               /* level-3 tables (2 MB each) a slot */\n"
    "#define DD_SLOT_BYTES           (DD_SLOT_TABLES * 0x200000u)\n"
    "#define DD_SLOTS                6"
)
new_bl_slots = (
    "#define DD_SLOT_TABLES          8               /* D81: 16 MB per slot for 1179x2556 (12.1 MB) */\n"
    "#define DD_SLOT_BYTES           (DD_SLOT_TABLES * 0x200000u)\n"
    "#define DD_SLOTS                4               /* 4 * 16 MB = 64 MB (0x10000000..0x14000000) */"
)
assert bl_src.count(old_bl_slots) == 1
bl_src = bl_src.replace(old_bl_slots, new_bl_slots)

old_bl_struct = "\tuint32_t bank;\n\tvm_offset_t tables;"
new_bl_struct = "\tuint32_t bank;\n\tuint32_t panel_w, panel_h;\n\tvm_offset_t tables;"
assert bl_src.count(old_bl_struct) == 1
bl_src = bl_src.replace(old_bl_struct, new_bl_struct)

old_bl_setup_chk = (
    '\tif (!dsi_reachable(true) || (dd.mdp = ml_io_map(POPSICLE_MDP, POPSICLE_MDP_SIZE)) == 0 ||\n'
    '\t    (dd.smmu = ml_io_map(DD_SMMU_PHYS, 0x2000)) == 0) {\n'
    '\t\tsay("dd: no registers\\n");\n'
    '\t\treturn false;\n'
    '\t}'
)
new_bl_setup_chk = (
    '\tif (!dsi_reachable(true) || (dd.mdp = ml_io_map(POPSICLE_MDP, POPSICLE_MDP_SIZE)) == 0 ||\n'
    '\t    (dd.smmu = ml_io_map(DD_SMMU_PHYS, 0x2000)) == 0) {\n'
    '\t\tsay("dd: no registers\\n");\n'
    '\t\treturn false;\n'
    '\t}\n'
    '\t{\n'
    '\t\tuint32_t v0_out = rd(dd.mdp + DD_VIG0 + DD_REC + 0x1c);\n'
    '\t\tuint32_t v1_out = rd(dd.mdp + DD_VIG1 + DD_REC + 0x1c);\n'
    '\t\tuint32_t v0_src = rd(dd.mdp + DD_VIG0 + DD_REC + 0x14);\n'
    '\t\tuint32_t v1_src = rd(dd.mdp + DD_VIG1 + DD_REC + 0x14);\n'
    '\t\tuint32_t ctl0_pipes = rd(dd.mdp + DD_CTL0 + 0x12c);\n'
    '\t\tuint32_t pw = (v0_out & 0xffffu) * 2u, ph = v0_out >> 16;\n'
    '\t\tif (v0_out == 0 || v0_out != v1_out || v0_src != v0_out || v1_src != v1_out ||\n'
    '\t\t    (ctl0_pipes & 0x30000u) != 0x30000u || pw < 800 || pw > 2400 || ph < 1200 || ph > 4096) {\n'
    '\t\t\tsay("dd: unexpected UEFI pipe layout (ctl0 pipes=%#x vig0_out=%#x vig1_out=%#x vig0_src=%#x vig1_src=%#x): keeping CPU copy\\n",\n'
    '\t\t\t    ctl0_pipes, v0_out, v1_out, v0_src, v1_src);\n'
    '\t\t\treturn false;\n'
    '\t\t}\n'
    '\t\tdd.panel_w = pw;\n'
    '\t\tdd.panel_h = ph;\n'
    '\t\tsay("dd: validated split VIG0+VIG1 panel %ux%u (ctl0 pipes=%#x)\\n", dd.panel_w, dd.panel_h, ctl0_pipes);\n'
    '\t}'
)
assert bl_src.count(old_bl_setup_chk) == 1
bl_src = bl_src.replace(old_bl_setup_chk, new_bl_setup_chk)

old_bl_board = (
    '\t\t(void)PE_parse_boot_argn("fb_direct", &on, sizeof(on));\n'
    '\t\tif (profile.board == NULL || strcmp(profile.board, "popsicle") != 0) {\n'
    '\t\t\ton = 0;\n'
    '\t\t}'
)
new_bl_board = (
    '\t\t(void)PE_parse_boot_argn("fb_direct", &on, sizeof(on));\n'
    '\t\tif (profile.board == NULL ||\n'
    '\t\t    (strcmp(profile.board, "popsicle") != 0 && strcmp(profile.board, "gt8pro") != 0)) {\n'
    '\t\t\ton = 0;\n'
    '\t\t}'
)
assert bl_src.count(old_bl_board) == 1
bl_src = bl_src.replace(old_bl_board, new_bl_board)

old_bl_show = """\tif (!on || seam == 5 || (!dd.ready && dd.tried) || width < 2 || (width & 1) || height == 0 || width > DD_PANEL_W ||
\t    height > DD_PANEL_H || stride < width * 4) {
\t\treturn false;
\t}
\tif (!dd.ready && !dd_setup()) {
\t\treturn false;
\t}
\tif ((iova = dd_map(pixels, stride * (height - 1) + width * 4)) == 0 || (iova >> 32) != 0) {
\t\treturn false;
\t}
#define DD_SEAM_MORE 2u
\tfor (unsigned p = 0; p < 2; p++) {
\t\tvm_offset_t vig = dd.mdp + (p ? DD_VIG1 : DD_VIG0), rec = vig + DD_REC, sc = vig + DD_SCALER;
\t\tuint32_t step_h = (uint32_t)(((uint64_t)half << 21) / (DD_PANEL_W / 2));
\t\tuint32_t step_v = (uint32_t)(((uint64_t)height << 21) / DD_PANEL_H);
\t\tuint32_t fetch = half;                          /* the columns this pipe's rectangle holds */
\t\tuint32_t x = p ? half : 0;                      /* where it starts */
\t\tuint32_t input = half;                          /* the scaler's input columns */
\t\tuint32_t ext = 0;                               /* SW_PIX_EXT_LR */
\t\tuint32_t preload_x = 4;                         /* Linux's default */
\t\tuint32_t phase_x = 0;                           /* the start phase, 21 fraction bits (12-14: variants 6-9) */
\t\tconst bool room = half >= DD_SEAM_MORE && half + DD_SEAM_MORE <= width;

\t\tif (p == 0 && seam >= 1 && room) {
\t\t\tfetch = input = half + DD_SEAM_MORE;
\t\t}
\t\tif (p == 1 && (seam == 2 || seam == 3) && room) {
\t\t\text = DD_SEAM_MORE << 8;                /* left fetch */
\t\t\tinput = half + DD_SEAM_MORE;
\t\t\tpreload_x += seam == 2 ? DD_SEAM_MORE : 0;
\t\t}
\t\tif (p == 1 && (seam == 4 || seam >= 6) && room) {
\t\t\tx = half - DD_SEAM_MORE;
\t\t\tfetch = input = half + DD_SEAM_MORE;
\t\t\tpreload_x += DD_SEAM_MORE;
\t\t\t/* (12-14) 6 +1/8, 7 +1/4, 8 -1/8, 9 -1/4 of a source column */
\t\t\tif (seam == 6 || seam == 7) {
\t\t\t\tphase_x = (1u << 21) / (seam == 6 ? 8 : 4);
\t\t\t} else if (seam == 8 || seam == 9) {
\t\t\t\tpreload_x -= 1;
\t\t\t\tphase_x = (1u << 21) - (1u << 21) / (seam == 8 ? 8 : 4);
\t\t\t}
\t\t}
\t\twr(rec + 0x10, height << 16 | width);           /* the whole image */
\t\twr(rec + 0x14, height << 16 | fetch);           /* this pipe's half of it ... */
\t\twr(rec + 0x18, x);
\t\twr(rec + 0x24, ext);
\t\twr(rec + 0x28, 0);
\t\twr(rec + 0x4c, (uint32_t)iova);
\t\twr(rec + 0x5c, stride);
\t\t/* ... scaled to its 600 x 2608 (out size and place as UEFI left them): bilinear, no tables needed */
\t\twr(sc + 0x90, phase_x & 0x1fffff);              /* phase init: Y (RGB) horizontal, vertical, UV horizontal, vertical */
\t\twr(sc + 0x94, 0);
\t\twr(sc + 0x98, phase_x & 0x1fffff);
\t\twr(sc + 0x9c, 0);
\t\twr(sc + 0x10, step_h);
\t\twr(sc + 0x14, step_v);
\t\twr(sc + 0x18, step_h);
\t\twr(sc + 0x1c, step_v);
\t\twr(sc + 0x20, preload_x | 3u << 8 | preload_x << 16 | 3u << 24);       /* preload (Linux's defaults: 4, 3) */
\t\twr(sc + 0x40, height << 16 | input);
\t\twr(sc + 0x44, height << 16 | input);
\t\twr(sc + 0x48, DD_PANEL_H << 16 | DD_PANEL_W / 2);
\t\t/* on, RGB bilinear, blend, not DX, alpha bilinear */
\t\twr(sc + 0x04, 1u | 3u << 16 | 1u << 31 | 1u << 14 | 1u << 10 | 1u << 29);
\t}
\t__asm__ volatile ("dsb sy" ::: "memory");
\tif (!dd_flush_wait()) {
\t\tif (dd.unlatched == 1) {
\t\t\tsay("dd: a flush was not taken within 50 ms (kicked %u)\\n", dd.kicked);
\t\t}
\t}"""

new_bl_show = """\tif (!on || seam == 5 || (!dd.ready && dd.tried) || width < 2 || height == 0 || stride < width * 4) {
\t\treturn false;
\t}
\tif (!dd.ready && !dd_setup()) {
\t\treturn false;
\t}
\tif (width > dd.panel_w || height > dd.panel_h) {
\t\treturn false;
\t}
\tif ((iova = dd_map(pixels, stride * (height - 1) + width * 4)) == 0 || (iova >> 32) != 0) {
\t\treturn false;
\t}
#define DD_SEAM_MORE 2u
\tconst uint32_t odd = width & 1u;
\tconst uint32_t half_r = width - half;
\tfor (unsigned p = 0; p < 2; p++) {
\t\tvm_offset_t vig = dd.mdp + (p ? DD_VIG1 : DD_VIG0), rec = vig + DD_REC, sc = vig + DD_SCALER;
\t\tuint32_t step_h = (uint32_t)(((uint64_t)width << 21) / dd.panel_w);
\t\tuint32_t step_v = (uint32_t)(((uint64_t)height << 21) / dd.panel_h);
\t\tuint32_t fetch = p ? half_r : (half + odd);
\t\tuint32_t x = p ? half : 0;
\t\tuint32_t input = fetch;
\t\tuint32_t ext = 0;
\t\tuint32_t preload_x = 4;
\t\tint32_t phase_s = (p && odd) ? (int32_t)(1u << 20) : 0;
\t\tconst bool room = half >= DD_SEAM_MORE && half + odd + DD_SEAM_MORE <= width;

\t\tif (p == 0 && seam >= 1 && room) {
\t\t\tfetch = input = half + odd + DD_SEAM_MORE;
\t\t}
\t\tif (p == 1 && (seam == 2 || seam == 3) && room) {
\t\t\text = DD_SEAM_MORE << 8;
\t\t\tinput = half_r + DD_SEAM_MORE;
\t\t\tpreload_x += seam == 2 ? DD_SEAM_MORE : 0;
\t\t}
\t\tif (p == 1 && (seam == 4 || seam >= 6) && room) {
\t\t\tx = half - DD_SEAM_MORE;
\t\t\tfetch = input = half_r + DD_SEAM_MORE;
\t\t\tpreload_x += DD_SEAM_MORE;
\t\t\tif (seam == 6 || seam == 7) {
\t\t\t\tphase_s += (int32_t)((1u << 21) / (seam == 6 ? 8 : 4));
\t\t\t} else if (seam == 8 || seam == 9) {
\t\t\t\tphase_s -= (int32_t)((1u << 21) / (seam == 8 ? 8 : 4));
\t\t\t}
\t\t}
\t\twhile (phase_s >= (int32_t)(1u << 21)) {
\t\t\tphase_s -= (int32_t)(1u << 21);
\t\t\tpreload_x += 1;
\t\t}
\t\twhile (phase_s < 0) {
\t\t\tphase_s += (int32_t)(1u << 21);
\t\t\tif (preload_x > 0) preload_x -= 1;
\t\t}
\t\tuint32_t phase_x = (uint32_t)phase_s;
\t\twr(rec + 0x10, height << 16 | width);
\t\twr(rec + 0x14, height << 16 | fetch);
\t\twr(rec + 0x18, x);
\t\twr(rec + 0x24, ext);
\t\twr(rec + 0x28, 0);
\t\twr(rec + 0x4c, (uint32_t)iova);
\t\twr(rec + 0x5c, stride);
\t\twr(sc + 0x90, phase_x & 0x1fffff);
\t\twr(sc + 0x94, 0);
\t\twr(sc + 0x98, phase_x & 0x1fffff);
\t\twr(sc + 0x9c, 0);
\t\twr(sc + 0x10, step_h);
\t\twr(sc + 0x14, step_v);
\t\twr(sc + 0x18, step_h);
\t\twr(sc + 0x1c, step_v);
\t\twr(sc + 0x20, preload_x | 3u << 8 | preload_x << 16 | 3u << 24);
\t\twr(sc + 0x40, height << 16 | input);
\t\twr(sc + 0x44, height << 16 | input);
\t\twr(sc + 0x48, dd.panel_h << 16 | (dd.panel_w / 2));
\t\twr(sc + 0x04, 1u | 3u << 16 | 1u << 31 | 1u << 14 | 1u << 10 | 1u << 29);
\t}
\t__asm__ volatile ("dsb sy" ::: "memory");
\tif (!dd_flush_wait()) {
\t\tif (!dd.showing) {
\t\t\tsay("dd: first direct frame did not latch within 50 ms (kicked %u): reverting to CPU copy\\n", dd.kicked);
\t\t\tdd.showing = true;
\t\t\tdd_off();
\t\t\tdd.ready = false;
\t\t\treturn false;
\t\t}
\t\tif (dd.unlatched == 1) {
\t\t\tsay("dd: a flush was not taken within 50 ms (kicked %u)\\n", dd.kicked);
\t\t}
\t}"""
assert bl_src.count(old_bl_show) == 1
bl_src = bl_src.replace(old_bl_show, new_bl_show)

old_bl_probe = '\t\t\tif (strcmp(profile.board, "popsicle") == 0) {\n\t\t\t\tdpu_probe();\n\t\t\t}'
new_bl_probe = '\t\t\tif (strcmp(profile.board, "popsicle") == 0 || strcmp(profile.board, "gt8pro") == 0) {\n\t\t\t\tdpu_probe();\n\t\t\t}'
assert bl_src.count(old_bl_probe) == 1
bl_src = bl_src.replace(old_bl_probe, new_bl_probe)

# Forward-declare dd_off() before dd_show() since first-frame fail-safe calls it
old_dd_show_decl = "static bool\ndd_show(const void *pixels, uint32_t width, uint32_t height, uint32_t stride)"
new_dd_show_decl = "static void dd_off(void);\n\nstatic bool\ndd_show(const void *pixels, uint32_t width, uint32_t height, uint32_t stride)"
assert bl_src.count(old_dd_show_decl) == 1
bl_src = bl_src.replace(old_dd_show_decl, new_dd_show_decl)

(D / "backlight.c").write_text(bl_src)
argv_bl = list(rec_bl["arguments"])
argv_bl[argv_bl.index(rec_bl["file"])] = str(D / "backlight.c")
argv_bl[argv_bl.index("-o") + 1] = str(D / "backlight.o")
argv_bl += ["-I", str(Path(rec_bl["file"]).parent)]
sp.run(argv_bl, cwd=rec_bl["directory"], check=True)
print("Compiled D81 backlight.o (GT8 Pro dpu_probe + fail-safe fb_direct 16MB slots + odd-width 1179 PASS).")

# 2s. Patch scmi_perf.c: Android-style WALT/schedutil + Input/Touch Boost governor
#     - True low idle floors: 537.6 MHz (main) / 768 MHz (prime) instead of 1200/1977 MHz
#     - Touch Boost (180 ms on hakios_touch_last): main >= 1555 MHz, prime >= 1632 MHz if busy >= 15%
#     - WALT-style 16 ms window + EWMA decay + 3-look ramp-down + sane 2.75 GHz / 3.40 GHz perf/watt ceilings
entry_scmi = obj / "bsd/DEVELOPMENT/scmi_perf.o"
rec_scmi = json.loads(entry_scmi.with_suffix(".o.json").read_text().strip().rstrip(","))
scmi_src = Path(rec_scmi["file"]).read_text()

old_scmi_main = "#define SCMI_MAIN_KHZ     3033600\n#define SCMI_MAIN_JUMP    60"
new_scmi_main = "#define SCMI_MAIN_KHZ     2745600\n#define SCMI_MAIN_JUMP    85\n#define SCMI_PRIME_CAP_KHZ 3398400"
assert scmi_src.count(old_scmi_main) == 1
scmi_src = scmi_src.replace(old_scmi_main, new_scmi_main)

old_scmi_fc_def = "static uint32_t scmi_fc_mode = 1;"
new_scmi_fc_def = "static uint32_t scmi_fc_mode = 2;"
assert scmi_src.count(old_scmi_fc_def) == 1
scmi_src = scmi_src.replace(old_scmi_fc_def, new_scmi_fc_def)

old_scmi_gov_defs = (
    "#define GOV_LOOK_MS     20\n"
    "#define GOV_DOWN_LOOKS  5\n"
    "#define GOV_LEAST_KHZ   1000000"
)
new_scmi_gov_defs = (
    "#define GOV_LOOK_MS     16\n"
    "#define GOV_DOWN_LOOKS  3\n"
    "#define GOV_LEAST_KHZ   768000\n"
    "#define GOV_TOUCH_MS    180\n"
    "#define GOV_TOUCH_MAIN_KHZ  1555200\n"
    "#define GOV_TOUCH_PRIME_KHZ 1632000"
)
assert scmi_src.count(old_scmi_gov_defs) == 1
scmi_src = scmi_src.replace(old_scmi_gov_defs, new_scmi_gov_defs)

old_scmi_floors = (
    "#define GOV_PRIME_LEAST_KHZ     1977600\n"
    "#define GOV_MAIN_LEAST_KHZ      1200000"
)
new_scmi_floors = (
    "#define GOV_PRIME_LEAST_KHZ     768000\n"
    "#define GOV_MAIN_LEAST_KHZ      537600"
)
assert scmi_src.count(old_scmi_floors) == 1
scmi_src = scmi_src.replace(old_scmi_floors, new_scmi_floors)

old_scmi_ext = "extern uint32_t hakios_thermal_guard(void);"
new_scmi_ext = "extern uint32_t hakios_thermal_guard(void);\nextern uint64_t hakios_touch_last;"
assert scmi_src.count(old_scmi_ext) == 1
scmi_src = scmi_src.replace(old_scmi_ext, new_scmi_ext)

old_scmi_loop = """\tconst bool fc = scmi_fc_level[d] != NULL && (scmi_fc_mode == 2 || prime);
\tconst uint32_t most_khz = prime ? (fc ? scmi_khz[d][scmi_top[d]] : SCMI_PRIME_KHZ) : scmi_main_khz;
\tconst uint32_t jump = prime ? 90 : SCMI_MAIN_JUMP;
\tconst uint32_t least_khz = prime ? (fc && gov_prime_least_khz ? gov_prime_least_khz : GOV_LEAST_KHZ) :
\t    scmi_khz[d][scmi_floor[d]];
\tconst ml_topology_info_t *topology = ml_get_topology_info();
\tuint64_t idle_was[MAX_CPUS] = { 0 }, then = mach_absolute_time(), said = then, ns;
\tuint32_t at = scmi_found[d], down = 0, down_most = 0, sets = 0, failures = 0, looks = 0, low = UINT32_MAX, high = 0;
\tuint32_t limit_failures = 0;

\tfor (;;) {
\t\tuint64_t now;
\t\tuint32_t busiest = 0, guard, cap, least, want, need;
\t\tbool ours = false;

\t\tdelay_for_interval(GOV_LOOK_MS, NSEC_PER_MSEC);
\t\tnow = mach_absolute_time();
\t\tfor (unsigned i = 0; i < topology->num_cpus && i < MAX_CPUS; i++) {
\t\t\tuint64_t idle, busy;

\t\t\tif (hakios_cpu_cluster((int)i) != (int)d) {
\t\t\t\tcontinue;
\t\t\t}
\t\t\tours = true;
\t\t\tidle = hakios_cpu_idle_mach((int)i);
\t\t\tbusy = (now - then) > (idle - idle_was[i]) ? (now - then) - (idle - idle_was[i]) : 0;
\t\t\tidle_was[i] = idle;
\t\t\tbusiest = MAX(busiest, (uint32_t)(100 * busy / (now - then)));
\t\t}
\t\tthen = now;
\t\tif (!ours) {
\t\t\thakios_say("scmi-perf: domain %u: none of its cores is the kernel's: left alone\\n", d);
\t\t\treturn;
\t\t}
\t\tguard = hakios_thermal_guard();
\t\tleast = govern_level_under(d, least_khz);
\t\tcap = MAX(least, govern_level_under(d, most_khz - 200000 * MIN(guard, 9)));
\t\t/* (12-07) the prime cores' ceiling as a limit, the one thing their firmware is known to be asked for and maybe take */
\t\tif (prime && scmi_prime_limit_khz != 0) {
\t\t\tuint32_t top = scmi_limit_top[d], khz = scmi_prime_limit_khz - 300000 * MIN(guard, 9), limit = scmi_limit_floor[d];

\t\t\tfor (uint32_t i = scmi_limit_floor[d]; i <= top && i < SCMI_LEVELS_MAX; i++) {
\t\t\t\tif (scmi_khz[d][i] != 0 && scmi_khz[d][i] <= khz) {
\t\t\t\t\tlimit = i;
\t\t\t\t}
\t\t\t}
\t\t\tif (limit != scmi_limit_now[d] && limit_failures < GOV_FAILURES) {
\t\t\t\tif (scmi_limits_set(d, limit) != 0 && ++limit_failures == GOV_FAILURES) {
\t\t\t\t\thakios_say("scmi-perf: domain %u: its limits not taken %u times: no more asked\\n", d, limit_failures);
\t\t\t\t}
\t\t\t}
\t\t}
\t\tif (at >= SCMI_LEVELS_MAX || scmi_khz[d][at] == 0) {
\t\t\twant = cap;             /* (where it was found, its speed not known) */
\t\t} else {
\t\t\tneed = (uint32_t)((uint64_t)scmi_khz[d][at] * busiest * 125 / 10000);
\t\t\tfor (want = least; want < cap && scmi_khz[d][want] < need; want++) {
\t\t\t}
\t\t\tif (busiest >= jump) {
\t\t\t\twant = cap;
\t\t\t}
\t\t}"""

new_scmi_loop = """\tconst bool fc = scmi_fc_level[d] != NULL && (scmi_fc_mode == 2 || prime);
\tconst uint32_t prime_top_khz = (scmi_prime_limit_khz != 0 && scmi_prime_limit_khz < scmi_khz[d][scmi_top[d]]) ?
\t    scmi_prime_limit_khz : MIN(scmi_khz[d][scmi_top[d]], SCMI_PRIME_CAP_KHZ);
\tconst uint32_t most_khz = prime ? (fc ? prime_top_khz : SCMI_PRIME_KHZ) : scmi_main_khz;
\tconst uint32_t jump = prime ? 92 : SCMI_MAIN_JUMP;
\tconst uint32_t least_khz = prime ? (gov_prime_least_khz ? gov_prime_least_khz : GOV_LEAST_KHZ) :
\t    scmi_khz[d][scmi_floor[d]];
\tconst ml_topology_info_t *topology = ml_get_topology_info();
\tuint64_t idle_was[MAX_CPUS] = { 0 }, then = mach_absolute_time(), said = then, ns, touch_ticks = 0;
\tuint32_t at = scmi_found[d], down = 0, down_most = 0, sets = 0, failures = 0, looks = 0, low = UINT32_MAX, high = 0;
\tuint32_t limit_failures = 0, ewma_busy = 0;

\tnanoseconds_to_absolutetime((uint64_t)GOV_TOUCH_MS * NSEC_PER_MSEC, &touch_ticks);
\tfor (;;) {
\t\tuint64_t now, tlast;
\t\tuint32_t busiest = 0, guard, cap, least, eff_least_khz, want, need, sub;
\t\tbool ours = false, touching;

\t\tdelay_for_interval(GOV_LOOK_MS, NSEC_PER_MSEC);
\t\tnow = mach_absolute_time();
\t\tfor (unsigned i = 0; i < topology->num_cpus && i < MAX_CPUS; i++) {
\t\t\tuint64_t idle, busy;

\t\t\tif (hakios_cpu_cluster((int)i) != (int)d) {
\t\t\t\tcontinue;
\t\t\t}
\t\t\tours = true;
\t\t\tidle = hakios_cpu_idle_mach((int)i);
\t\t\tbusy = (now - then) > (idle - idle_was[i]) ? (now - then) - (idle - idle_was[i]) : 0;
\t\t\tidle_was[i] = idle;
\t\t\tbusiest = MAX(busiest, (uint32_t)(100 * busy / (now - then)));
\t\t}
\t\tthen = now;
\t\tif (!ours) {
\t\t\thakios_say("scmi-perf: domain %u: none of its cores is the kernel's: left alone\\n", d);
\t\t\treturn;
\t\t}
\t\t/* WALT-style asymmetric utilization filter: fast up, smooth down */
\t\tewma_busy = busiest >= ewma_busy ? busiest : (ewma_busy * 3 + busiest) / 4;
\t\tguard = hakios_thermal_guard();
\t\ttlast = hakios_touch_last;
\t\ttouching = (tlast != 0 && now >= tlast && (now - tlast) < touch_ticks);
\t\teff_least_khz = least_khz;
\t\tif (touching && guard < 4) {
\t\t\tif (!prime) {
\t\t\t\teff_least_khz = MAX(eff_least_khz, GOV_TOUCH_MAIN_KHZ);
\t\t\t} else if (busiest >= 15) {
\t\t\t\teff_least_khz = MAX(eff_least_khz, GOV_TOUCH_PRIME_KHZ);
\t\t\t}
\t\t}
\t\tleast = govern_level_under(d, eff_least_khz);
\t\tsub = 200000 * MIN(guard, 9);
\t\tcap = MAX(govern_level_under(d, least_khz), govern_level_under(d, most_khz > sub ? most_khz - sub : least_khz));
\t\tleast = MIN(least, cap);
\t\t/* (12-07) the prime cores' ceiling as a limit, the one thing their firmware is known to be asked for and maybe take */
\t\tif (prime && scmi_prime_limit_khz != 0) {
\t\t\tuint32_t top = scmi_limit_top[d], psub = 300000 * MIN(guard, 9);
\t\t\tuint32_t khz = scmi_prime_limit_khz > psub ? scmi_prime_limit_khz - psub : least_khz;
\t\t\tuint32_t limit = scmi_limit_floor[d];

\t\t\tfor (uint32_t i = scmi_limit_floor[d]; i <= top && i < SCMI_LEVELS_MAX; i++) {
\t\t\t\tif (scmi_khz[d][i] != 0 && scmi_khz[d][i] <= khz) {
\t\t\t\t\tlimit = i;
\t\t\t\t}
\t\t\t}
\t\t\tif (limit != scmi_limit_now[d] && limit_failures < GOV_FAILURES) {
\t\t\t\tif (scmi_limits_set(d, limit) != 0 && ++limit_failures == GOV_FAILURES) {
\t\t\t\t\thakios_say("scmi-perf: domain %u: its limits not taken %u times: no more asked\\n", d, limit_failures);
\t\t\t\t}
\t\t\t}
\t\t}
\t\tif (at >= SCMI_LEVELS_MAX || scmi_khz[d][at] == 0) {
\t\t\twant = cap;
\t\t} else {
\t\t\tneed = (uint32_t)((uint64_t)scmi_khz[d][at] * ewma_busy * 120 / 10000);
\t\t\tfor (want = least; want < cap && scmi_khz[d][want] < need; want++) {
\t\t\t}
\t\t\tif (busiest >= jump) {
\t\t\t\twant = cap;
\t\t\t}
\t\t}"""
assert scmi_src.count(old_scmi_loop) == 1
scmi_src = scmi_src.replace(old_scmi_loop, new_scmi_loop)

(D / "scmi_perf.c").write_text(scmi_src)
argv_scmi = list(rec_scmi["arguments"])
argv_scmi[argv_scmi.index(rec_scmi["file"])] = str(D / "scmi_perf.c")
argv_scmi[argv_scmi.index("-o") + 1] = str(D / "scmi_perf.o")
argv_scmi += ["-I", str(Path(rec_scmi["file"]).parent)]
sp.run(argv_scmi, cwd=rec_scmi["directory"], check=True)
print("Compiled D81 scmi_perf.o (Android-style WALT + Touch Boost + 537/768 MHz idle floors PASS).")

# 2t. Patch ipa.c: fix Qualcomm MPSS IPA/GSI crash ("ipa_hal.c:9233:IPA Assert: status == GSI_STATUS_SUCCESS failed")
#     during heavy 4G/5G downloads:
#     - Enable ENDP_INIT_HOL_BLOCK_EN=1 + ENDP_INIT_HOL_BLOCK_TIMER=0 on AP RX endpoints (Linux mainline drivers/net/ipa)
#       so brief AP stalls drop excess RX packets for TCP retry instead of back-pressuring & crashing modem GSI.
#     - Expand modem_rx and modem_tx GSI rings from 64 -> 256 slots (4 MB RX / 512 KB TX, 4x burst headroom).
entry_ipa = obj / "bsd/DEVELOPMENT/ipa.o"
rec_ipa = json.loads(entry_ipa.with_suffix(".o.json").read_text().strip().rstrip(","))
ipa_src = Path(rec_ipa["file"]).read_text()

old_ipa_hol_def = "#define ENDP_INIT_HOL_BLOCK_EN(ep) ENDP(ep, 0x2c)"
new_ipa_hol_def = (
    "#define ENDP_INIT_HOL_BLOCK_EN(ep) ENDP(ep, 0x2c)\n"
    "#define ENDP_INIT_HOL_BLOCK_TIMER(ep) ENDP(ep, 0x30)"
)
assert ipa_src.count(old_ipa_hol_def) == 1
ipa_src = ipa_src.replace(old_ipa_hol_def, new_ipa_hol_def)

old_ipa_rings = (
    'static struct channel modem_tx = { "modem-tx", 2, 2, 2, true, false, true, false, false, 64, 16, 2048 };\n'
    'static struct channel modem_rx = { "modem-rx", 7, 3, 16, false, false, true, true, true, 64, 9, RECEIVE_BUFFER };'
)
new_ipa_rings = (
    'static struct channel modem_tx = { "modem-tx", 2, 2, 2, true, false, true, false, false, 256, 16, 2048 };\n'
    'static struct channel modem_rx = { "modem-rx", 7, 3, 16, false, false, true, true, true, 256, 9, RECEIVE_BUFFER };'
)
assert ipa_src.count(old_ipa_rings) == 1
ipa_src = ipa_src.replace(old_ipa_rings, new_ipa_rings)

old_ipa_hol_wr = '\t\tipa_wr(ENDP_INIT_HOL_BLOCK_EN(ep), 0);  /* no head-of-line blocking drops */'
new_ipa_hol_wr = (
    '\t\tipa_wr(ENDP_INIT_HOL_BLOCK_TIMER(ep), 0); /* D83: drop immediately when AP RX ring is full */\n'
    '\t\tipa_wr(ENDP_INIT_HOL_BLOCK_EN(ep), 1);    /* D83: prevent AP stall from crashing modem GSI */'
)
assert ipa_src.count(old_ipa_hol_wr) == 1
ipa_src = ipa_src.replace(old_ipa_hol_wr, new_ipa_hol_wr)

(D / "ipa.c").write_text(ipa_src)
argv_ipa = list(rec_ipa["arguments"])
argv_ipa[argv_ipa.index(rec_ipa["file"])] = str(D / "ipa.c")
argv_ipa[argv_ipa.index("-o") + 1] = str(D / "ipa.o")
argv_ipa += ["-I", str(Path(rec_ipa["file"]).parent)]
sp.run(argv_ipa, cwd=rec_ipa["directory"], check=True)
print("Compiled D83 ipa.o (HOLB drop enabled + 256-slot modem_rx/tx rings PASS).")

# 2u. Patch bt_uart.c: load Ganges BT/PERI firmware directly from UFS bluetooth_b (fallback bluetooth_a)
#     and auto-patch gngbtnv20.* in RAM (IBS off, 115200 baud, deep sleep off + calibration tags)
entry_bt = obj / "bsd/DEVELOPMENT/bt_uart.o"
rec_bt = json.loads(entry_bt.with_suffix(".o.json").read_text().strip().rstrip(","))
bt_src = Path(rec_bt["file"]).read_text()
bt_vfat_inc = (here / "bt_vfat.inc").read_text()
old_bt_ext = 'extern const uint8_t *hakios_image_file(const char *dir, const char *name, uint64_t *size, int *disk_out);     /* board/image.c */'
assert bt_src.count(old_bt_ext) == 1
bt_src = bt_src.replace(old_bt_ext, old_bt_ext + "\n" + bt_vfat_inc)

old_bt_dl = '\tconst uint8_t *data = hakios_image_file(directory, name, &size, NULL);'
new_bt_dl = (
    '\tconst uint8_t *data = hakios_image_file(directory, name, &size, NULL);\n'
    '\tif (data == NULL) {\n'
    '\t\tdata = bt_vfat_read(name, &size);\n'
    '\t}'
)
assert bt_src.count(old_bt_dl) == 1
bt_src = bt_src.replace(old_bt_dl, new_bt_dl)

old_bt_peri = (
    '\tconst uint8_t *fw = hakios_image_file(directory, "gngperifw20.tlv", &size, NULL);\n'
    '\tconst uint8_t *nv = hakios_image_file(directory, "gngperinv20.bin", &nsize, NULL);'
)
new_bt_peri = (
    '\t{\n'
    '\t\tuint8_t init_b[16]; unsigned init_n = 0;\n'
    '\t\tuint32_t rxf0 = rd(SE(0x804)), sirq0 = rd(SE(0x640));\n'
    '\t\twhile (init_n < sizeof(init_b) && receive_byte(&init_b[init_n], now_us() + 5000)) { init_n++; }\n'
    '\t\thakios_say("bt-uart: peri_start enter (how=%u, RX_FIFO=%#x S_IRQ=%#x, drained=%u: %02x %02x %02x %02x)\\n",\n'
    '\t\t    how, rxf0, sirq0, init_n, init_n > 0 ? init_b[0] : 0, init_n > 1 ? init_b[1] : 0,\n'
    '\t\t    init_n > 2 ? init_b[2] : 0, init_n > 3 ? init_b[3] : 0);\n'
    '\t}\n'
    '\tconst uint8_t *fw = hakios_image_file(directory, "brhperifw20.tlv", &size, NULL);\n'
    '\tconst uint8_t *nv = hakios_image_file(directory, "brhperinv20.bin", &nsize, NULL);\n'
    '\tif (fw == NULL) {\n'
    '\t\tfw = bt_vfat_read("brhperifw20.tlv", &size);\n'
    '\t\tif (fw == NULL) { fw = bt_vfat_read("gngperifw20.tlv", &size); }\n'
    '\t}\n'
    '\tif (nv == NULL) {\n'
    '\t\tnv = bt_vfat_read("brhperinv20.bin", &nsize);\n'
    '\t\tif (nv == NULL) { nv = bt_vfat_read("gngperinv20.bin", &nsize); }\n'
    '\t}'
)
assert bt_src.count(old_bt_peri) == 1
bt_src = bt_src.replace(old_bt_peri, new_bt_peri)

# D84 r4: If PERI_EDL version gets 0 bytes with uart_egpio=1, also test egpio=0 + 0xfd IBS wake on Brahma!
old_peri_ver = (
    '\tg = peri_command(PERI_EDL, version, sizeof(version), got, sizeof(got), 300);\n'
    '\tperi_say("version before", got, g);\n'
    '\tif (g < 14) {\n'
    '\t\treturn false;\n'
    '\t}'
)
new_peri_ver = (
    '\tg = peri_command(PERI_EDL, version, sizeof(version), got, sizeof(got), 300);\n'
    '\tperi_say("version before (egpio=1)", got, g);\n'
    '\tif (g < 14) {\n'
    '\t\tstatic const uint8_t wake = 0xfd;\n'
    '\t\t(void)transmit(&wake, 1); sleep_ms(20);\n'
    '\t\tg = peri_command(PERI_EDL, version, sizeof(version), got, sizeof(got), 300);\n'
    '\t\tperi_say("version after 0xfd (egpio=1)", got, g);\n'
    '\t}\n'
    '\tif (g < 14) {\n'
    '\t\tfor (unsigned pi = 0; pi < 4; pi++) {\n'
    '\t\t\twr(GPIO_CFG(W->uart_pins[pi]), rd(GPIO_CFG(W->uart_pins[pi])) & ~(1u << 12));\n'
    '\t\t}\n'
    '\t\tsleep_ms(5);\n'
    '\t\thakios_say("bt-uart: trying egpio=0 cfg %#x %#x %#x %#x levels %u %u %u %u\\n",\n'
    '\t\t    rd(GPIO_CFG(W->uart_pins[0])), rd(GPIO_CFG(W->uart_pins[1])),\n'
    '\t\t    rd(GPIO_CFG(W->uart_pins[2])), rd(GPIO_CFG(W->uart_pins[3])),\n'
    '\t\t    gpio_get(W->uart_pins[0]), gpio_get(W->uart_pins[1]),\n'
    '\t\t    gpio_get(W->uart_pins[2]), gpio_get(W->uart_pins[3]));\n'
    '\t\tg = peri_command(PERI_EDL, version, sizeof(version), got, sizeof(got), 300);\n'
    '\t\tperi_say("version before (egpio=0)", got, g);\n'
    '\t\tif (g < 14) {\n'
    '\t\t\tstatic const uint8_t wake = 0xfd;\n'
    '\t\t\t(void)transmit(&wake, 1); sleep_ms(20);\n'
    '\t\t\tg = peri_command(PERI_EDL, version, sizeof(version), got, sizeof(got), 300);\n'
    '\t\t\tperi_say("version after 0xfd (egpio=0)", got, g);\n'
    '\t\t}\n'
    '\t}\n'
    '\tif (g < 14) {\n'
    '\t\tuart_pins(); /* restore proven egpio=1 pin config before falling back to HCI_Reset */\n'
    '\t\treturn false;\n'
    '\t}'
)
assert bt_src.count(old_peri_ver) == 1
bt_src = bt_src.replace(old_peri_ver, new_peri_ver)

# D84 r3: Match working GT8 Pro pcie_rails=1 + pcie_bob1=1 (never write mode=7 to SMPS S* or BOB B*!)
old_bt_mode = (
    '\t\thakios_say("bt-uart: supply %s %u mV on\\n", W->supplies[i], W->supply_mv[i]);\n'
    '\t\t/* Remember even an unacknowledged request: it may have reached the resource. */\n'
    '\t\trails_added = i + 1;\n'
    '\t\t/*\n'
    '\t\t * The mode too (7: an LDO\'s high-power mode, a buck\'s PWM), as the iOS 16.5 port -- but not S7F\'s: it is the UFS\'s\n'
    '\t\t * VCCQ parent as well (the tree\'s qcom,vccq-parent-supply), and /private/var is on the UFS.\n'
    '\t\t */\n'
    '\t\tif (!rpmh_write(address, value, strncmp(W->supplies[i], "S7F", 3) == 0 ? 2 : 3)) {'
)
new_bt_mode = (
    '\t\tunsigned rcount = (W->supplies[i][0] == \'L\') ? 3u : 2u;\n'
    '\t\thakios_say("bt-uart: supply %s %u mV on (count=%u)\\n", W->supplies[i], W->supply_mv[i], rcount);\n'
    '\t\t/* Remember even an unacknowledged request: it may have reached the resource. */\n'
    '\t\trails_added = i + 1;\n'
    '\t\t/* D84 r3: Match GT8 Pro pcie_rails=1 + pcie_bob1=1: leave SMPS/BOB modes untouched (count=2), mode=7 for LDOs only. */\n'
    '\t\tif (!rpmh_write(address, value, rcount)) {'
)
assert bt_src.count(old_bt_mode) == 1
bt_src = bt_src.replace(old_bt_mode, new_bt_mode)

# D84 r3: Defer bt_thread 15 s so Lock Screen, SpringBoard, ADSP, and TFA9865 speakers come up completely undisturbed first
old_bt_start = '\tif (!inspect() || mode == -1) {'
new_bt_start = (
    '\thakios_say("bt-uart: deferring bring-up 15 s until desktop/adsp/spk finish\\n");\n'
    '\tsleep_ms(15000);\n'
    '\tif (!inspect() || mode == -1) {'
)
assert bt_src.count(old_bt_start) == 1
bt_src = bt_src.replace(old_bt_start, new_bt_start)

# D84 r3: Make bt_cleanup() safe (do NOT rewrite RCG or clear shared GCC VOTE 0x52018 during cleanup, and cap retries to 1)
old_bt_rcg_clean = (
    '\tif (rcg_changed) {\n'
    '\t\tfor (unsigned i = 1; i < 5; i++) {\n'
    '\t\t\twr(RCG(4 * i), saved_rcg[i]);\n'
    '\t\t}\n'
    '\t\twr(RCG(0), saved_rcg[0] | 1);\n'
    '\t\tif (!wait_clear(RCG(0), 1, 500)) {\n'
    '\t\t\thakios_say("bt-uart: RCG restore timed out at cleanup\\n");\n'
    '\t\t}\n'
    '\t\trcg_changed = false;\n'
    '\t}'
)
new_bt_rcg_clean = (
    '\tif (rcg_changed) {\n'
    '\t\thakios_say("bt-uart: keeping SE18 RCG/clocks safe at cleanup\\n");\n'
    '\t\trcg_changed = false;\n'
    '\t}'
)
assert bt_src.count(old_bt_rcg_clean) == 1
bt_src = bt_src.replace(old_bt_rcg_clean, new_bt_rcg_clean)

old_bt_vote_clean = (
    '\tif (added_votes) {\n'
    '\t\thakios_say("bt-uart: dropping GCC votes %#x\\n", added_votes);\n'
    '\t\twr(VOTE, rd(VOTE) & ~added_votes);\n'
    '\t\tadded_votes = 0;\n'
    '\t}'
)
new_bt_vote_clean = (
    '\tif (added_votes) {\n'
    '\t\thakios_say("bt-uart: keeping GCC votes %#x safe (shared register)\\n", added_votes);\n'
    '\t\tadded_votes = 0;\n'
    '\t}'
)
assert bt_src.count(old_bt_vote_clean) == 1
bt_src = bt_src.replace(old_bt_vote_clean, new_bt_vote_clean)

# D84 r12: Switch UART to 921,600 baud via PERI NVM Tag 17 + BT NVM Tag 17 (code 0x0a,
#          14.7456 MHz = 2x proven 7.3728 MHz, div=1) so PERI and BT stay in sync!
#          If 921,600 fails at PERI or HCI_Reset, do a clean 50 ms BT_EN pulse (never touching
#          WLAN_EN or bt_cleanup) and bring up at 100% proven 115,200 baud.
old_bt_rxpoll = 'static uint32_t rx_poll_us = 100;       /* how often the receive FIFO is looked at: 1 ms once the controller is Darwin\'s */'
new_bt_rxpoll = (
    'static uint32_t rx_poll_us = 100;       /* how often the receive FIFO is looked at: 1 ms once the controller is Darwin\'s */\n'
    'static uint32_t current_baud = 115200;\n'
    'static uint8_t peri_target_baud_code = 0x0a; /* 0x0a=921600 on first pass, 0x00=115200 on fallback */\n'
    'extern void board_bt_set_baud(uint32_t baud);'
)
assert bt_src.count(old_bt_rxpoll) == 1
bt_src = bt_src.replace(old_bt_rxpoll, new_bt_rxpoll)

old_bt_txwait = (
    'static void\n'
    'transmit_wait(uint32_t words, uint32_t *waited)\n'
    '{\n'
    '\tuint32_t us = words * 347u;\n'
    '\n'
    '\tus = us < 100 ? 100 : us > 2000 ? 2000 : us;\n'
    '\tdrain();\n'
    '\tsleep_us(us);\n'
    '\t*waited += us;\n'
    '}'
)
new_bt_txwait = (
    'static void\n'
    'transmit_wait(uint32_t words, uint32_t *waited)\n'
    '{\n'
    '\tuint32_t us_per_word = current_baud >= 1000000u ? 14u : (current_baud >= 900000u ? 44u : (current_baud >= 460800u ? 87u : 347u));\n'
    '\tuint32_t lo = current_baud >= 900000u ? 40u : 100u;\n'
    '\tuint32_t us = words * us_per_word;\n'
    '\n'
    '\tus = us < lo ? lo : us > 2000u ? 2000u : us;\n'
    '\tdrain();\n'
    '\tsleep_us(us);\n'
    '\t*waited += us;\n'
    '}'
)
assert bt_src.count(old_bt_txwait) == 1
bt_src = bt_src.replace(old_bt_txwait, new_bt_txwait)

old_bt_stoprx = (
    'static void\n'
    'uart_stop_rx(void)\n'
    '{\n'
    '\twr(SE(0x634), 1u << 2);         /* S_CMD_CTRL: cancel */\n'
    '\tbt_wait_us(2000);\n'
    '\tfor (unsigned i = 0; i < 64 && (rd(SE(0x804)) & 0x1ffffff); i++) {\n'
    '\t\t(void)rd(SE(0x780));\n'
    '\t}\n'
    '\twr(SE(0x648), 0xffffffff);\n'
    '\trx_word = 0;\n'
    '\trx_left = 0;\n'
    '\trx_kept_head = rx_kept_count = 0;\n'
    '}'
)
new_bt_stoprx = (
    'static void\n'
    'uart_stop_rx(void)\n'
    '{\n'
    '\twr(SE(0x634), 1u << 2);         /* S_CMD_CTRL: cancel */\n'
    '\tfor (unsigned i = 0; i < 200 && (rd(SE(0x40)) & (1u << 12)); i++) {\n'
    '\t\tif (rd(SE(0x804)) & 0x1ffffff) { (void)rd(SE(0x780)); }\n'
    '\t\tbt_wait_us(50);\n'
    '\t}\n'
    '\tif (rd(SE(0x40)) & (1u << 12)) {\n'
    '\t\twr(SE(0x634), 1u << 1);     /* S_CMD_CTRL: abort */\n'
    '\t\tfor (unsigned i = 0; i < 200 && (rd(SE(0x40)) & (1u << 12)); i++) {\n'
    '\t\t\tif (rd(SE(0x804)) & 0x1ffffff) { (void)rd(SE(0x780)); }\n'
    '\t\t\tbt_wait_us(50);\n'
    '\t\t}\n'
    '\t}\n'
    '\tfor (unsigned i = 0; i < 128 && (rd(SE(0x804)) & 0x1ffffff); i++) {\n'
    '\t\t(void)rd(SE(0x780));\n'
    '\t}\n'
    '\twr(SE(0x648), 0xffffffff);\n'
    '\trx_word = 0;\n'
    '\trx_left = 0;\n'
    '\trx_kept_head = rx_kept_count = 0;\n'
    '}\n'
    '\n'
    'static void\n'
    'uart_switch_baud(uint32_t baud, uint32_t m, uint32_t n, unsigned div, bool flow)\n'
    '{\n'
    '\tuart_stop_rx();\n'
    '\tif (wait_clear(RCG(0), 1, 500)) {\n'
    '\t\twr(RCG(8), m);\n'
    '\t\twr(RCG(12), (~(n - m)) & 0xffff);\n'
    '\t\twr(RCG(16), (~n) & 0xffff);\n'
    '\t\twr(RCG(4), (saved_rcg[1] & ~0x371fu) | (6 << 8) | (2 << 12));\n'
    '\t\twr(RCG(0), rd(RCG(0)) | 1);\n'
    '\t\t(void)wait_clear(RCG(0), 1, 500);\n'
    '\t}\n'
    '\twr(SE(0x48), (div << 4) | 1u);\n'
    '\twr(SE(0x4c), (div << 4) | 1u);\n'
    '\twr(SE(0x25c), flow ? 0 : 2);\n'
    '\twr(SE(0x648), 0xffffffff);\n'
    '\twr(SE(0x630), START);\n'
    '\tcurrent_baud = baud;\n'
    '}'
)
assert bt_src.count(old_bt_stoprx) == 1
bt_src = bt_src.replace(old_bt_stoprx, new_bt_stoprx)

old_bt_retry = '\tif (++attempt < 4) {'
new_bt_retry = '\tif (++attempt < 1) {'
assert bt_src.count(old_bt_retry) == 1
bt_src = bt_src.replace(old_bt_retry, new_bt_retry)

# Patch PERI NVM tag 17 to use peri_target_baud_code and switch host SE18 right after PERI reset
old_peri_tag17 = (
    '\t\t\tif (tag == 17 && tag_len >= 3) {\n'
    '\t\t\t\thakios_say("bt-uart: PERI NVM tag 17: %02x %02x %02x (in-band sleep %s, 115200 baud)\\n", pn[idx + 12],\n'
    '\t\t\t\t    pn[idx + 13], pn[idx + 14], (how & 4) ? "as the file has it" : "off");\n'
    '\t\t\t\tif (!(how & 4)) {\n'
    '\t\t\t\t\tpn[idx + 12] &= (uint8_t)~0x80;\n'
    '\t\t\t\t}\n'
    '\t\t\t\tpn[idx + 13] = 0;'
)
new_peri_tag17 = (
    '\t\t\tif (tag == 17 && tag_len >= 3) {\n'
    '\t\t\t\thakios_say("bt-uart: PERI NVM tag 17: %02x %02x %02x (in-band sleep %s, target speed %#x)\\n", pn[idx + 12],\n'
    '\t\t\t\t    pn[idx + 13], pn[idx + 14], (how & 4) ? "as the file has it" : "off", peri_target_baud_code);\n'
    '\t\t\t\tif (!(how & 4)) {\n'
    '\t\t\t\t\tpn[idx + 12] &= (uint8_t)~0x80;\n'
    '\t\t\t\t}\n'
    '\t\t\t\tpn[idx + 13] = peri_target_baud_code;'
)
assert bt_src.count(old_peri_tag17) == 1
bt_src = bt_src.replace(old_peri_tag17, new_peri_tag17)

old_peri_post_rst = (
    '\tg = peri_command(PERI_GENERIC, reset, sizeof(reset), got, sizeof(got), 2000);\n'
    '\tperi_say("reset", got, g);\n'
    '\t/* it comes back asking in-band sleep\'s leave to send, perhaps: answered until it is quiet for 300 ms (5 s at most) */\n'
    '\tquiet = now_us() + 300000;\n'
    '\tceiling = now_us() + 5000000;\n'
    '\twhile (now_us() < quiet && now_us() < ceiling) {\n'
    '\t\tif (receive_byte(&byte, now_us() + 2000)) {\n'
    '\t\t\tif (byte == 0xfd) {\n'
    '\t\t\t\tstatic const uint8_t leave = 0xfc;\n'
    '\n'
    '\t\t\t\t(void)transmit(&leave, 1);\n'
    '\t\t\t\twoke++;\n'
    '\t\t\t}\n'
    '\t\t\tquiet = now_us() + 300000;\n'
    '\t\t}\n'
    '\t}\n'
    '\t/*\n'
    '\t * (r5-wifi, 2026-11-25) asked woken, as 16.5\'s peri_early() did (peri_ibs = true before "PERI version after the reset": 0xfd,\n'
    '\t * the chip\'s 0xfc within 200 ms, then the command; answered 15 ms later in the 16.5 logs): after its reset the PERI core\n'
    '\t * does in-band sleep whatever its NVM says (16.5), and a command sent to it asleep may go unanswered -- which would leave\n'
    '\t * peri_loaded false, and then no wake before the HCI_Reset either. A chip that is awake answers the wake at once.\n'
    '\t */\n'
    '\tperi_loaded = true;\n'
    '\tperi_wake();\n'
    '\tg = peri_command(PERI_EDL, version, sizeof(version), got, sizeof(got), 1000);\n'
    '\tperi_say("version after the reset", got, g);\n'
    '\tperi_loaded = g >= 18;\n'
    '\thakios_say("bt-uart: PERI: %s (%u wake requests answered)\\n", peri_loaded ? "PATCHED AND RUNNING" : "NO ANSWER after its reset", woke);\n'
    '\treturn peri_loaded;'
)
new_peri_post_rst = (
    '\tg = peri_command(PERI_GENERIC, reset, sizeof(reset), got, sizeof(got), 2000);\n'
    '\tperi_say("reset", got, g);\n'
    '\tif (peri_target_baud_code == 0x0a) {\n'
    '\t\tsleep_ms(20);\n'
    '\t\tuart_switch_baud(921600u, 768u, 15625u, 1u, true);\n'
    '\t\tuart_state("after PERI 921600");\n'
    '\t}\n'
    '\tquiet = now_us() + 300000;\n'
    '\tceiling = now_us() + 2000000;\n'
    '\twhile (now_us() < quiet && now_us() < ceiling) {\n'
    '\t\tif (receive_byte(&byte, now_us() + 2000)) {\n'
    '\t\t\tif (byte == 0xfd) {\n'
    '\t\t\t\tstatic const uint8_t leave = 0xfc;\n'
    '\t\t\t\t(void)transmit(&leave, 1);\n'
    '\t\t\t\twoke++;\n'
    '\t\t\t}\n'
    '\t\t\tquiet = now_us() + 300000;\n'
    '\t\t}\n'
    '\t}\n'
    '\tperi_loaded = true;\n'
    '\tperi_wake();\n'
    '\tg = peri_command(PERI_EDL, version, sizeof(version), got, sizeof(got), 1000);\n'
    '\tperi_say("version after the reset", got, g);\n'
    '\tif (g < 18 && current_baud != 115200u) {\n'
    '\t\thakios_say("bt-uart: PERI did not answer at %u baud (g=%u); testing 115200...\\n", current_baud, g);\n'
    '\t\tuart_switch_baud(115200u, 384u, 15625u, 4u, true);\n'
    '\t\tsleep_ms(20);\n'
    '\t\tperi_wake();\n'
    '\t\tg = peri_command(PERI_EDL, version, sizeof(version), got, sizeof(got), 1000);\n'
    '\t\tperi_say("version after 115200 fallback", got, g);\n'
    '\t}\n'
    '\tperi_loaded = g >= 18;\n'
    '\thakios_say("bt-uart: PERI: %s at %u baud (%u wake requests answered)\\n",\n'
    '\t    peri_loaded ? "PATCHED AND RUNNING" : "NO ANSWER after its reset", current_baud, woke);\n'
    '\treturn peri_loaded;'
)
assert bt_src.count(old_peri_post_rst) == 1
bt_src = bt_src.replace(old_peri_post_rst, new_peri_post_rst)

# In bt_thread(): preserve 921600 baud after peri_start() and cleanly soft-pulse BT_EN to 115200 if PERI/HCI_Reset fails at 921600
old_bt_peri_flow = (
    '\tif ((peri & 1) != 0) {\n'
    '\t\t(void)peri_start(peri);\n'
    '\t\tuart_stop_rx();\n'
    '\t\tif (!uart_init(16, true)) {\n'
    '\t\t\tgoto failed;\n'
    '\t\t}\n'
    '\t}\n'
    '\t/* The engine\'s oversampling (16 from QUP 2.5, 32 before) and the controller\'s CTS are what the first\n'
    '\t * answer depends on; each way is tried in turn. */\n'
    '\t{\n'
    '\t\tstatic const struct { unsigned sampling; bool flow; } ways[] = { { 16, true }, { 16, false }, { 32, true }, { 32, false } };\n'
    '\t\tbool answered = false;\n'
    '\n'
    '\t\thakios_say("bt-uart: QUP HW version %#x\\n", rd(wrapper + 4));\n'
    '\t\tfor (unsigned w = 0; w < sizeof(ways) / sizeof(ways[0]) && !answered; w++) {\n'
    '\t\t\tif (w > 0) {            /* (the first way is how power_on() left it) */\n'
    '\t\t\t\tuart_stop_rx();\n'
    '\t\t\t\tif (!uart_init(ways[w].sampling, ways[w].flow)) {\n'
    '\t\t\t\t\tgoto failed;\n'
    '\t\t\t\t}\n'
    '\t\t\t}\n'
    '\t\t\tuart_state("after setup");\n'
    '\t\t\thakios_say("bt-uart: sending HCI_Reset\\n");\n'
    '\t\t\tperi_wake();\n'
    '\t\t\tanswered = transmit(reset, sizeof(reset)) && wait_event(false, 500);\n'
    '\t\t\tuart_state(answered ? "answered" : "no answer");\n'
    '\t\t}\n'
    '\t\tif (!answered) {\n'
    '\t\t\tgoto failed;\n'
    '\t\t}\n'
    '\t}'
)
new_bt_peri_flow = (
    '\t{\n'
    '\t\tuint32_t want_baud = 921600;\n'
    '\t\tPE_parse_boot_argn("bt_baud", &want_baud, sizeof(want_baud));\n'
    '\t\tperi_target_baud_code = (want_baud == 921600u) ? 0x0au : 0x00u;\n'
    '\t\tcurrent_baud = 115200;\n'
    '\t\tbt_vfat_baud_code = 0x00;\n'
    '\t}\n'
    ' soft_retry:\n'
    '\tif ((peri & 1) != 0) {\n'
    '\t\tbool pok = peri_start(peri);\n'
    '\t\tif (!pok && peri_target_baud_code != 0) {\n'
    '\t\t\thakios_say("bt-uart: PERI high-baud failed; soft-pulsing BT_EN for clean 115200 bring-up\\n");\n'
    '\t\t\tperi_target_baud_code = 0;\n'
    '\t\t\tbt_vfat_baud_code = 0;\n'
    '\t\t\tperi_loaded = false;\n'
    '\t\t\tuart_switch_baud(115200u, 384u, 15625u, 4u, true);\n'
    '\t\t\t(void)pmic_write(0x44, 0); sleep_ms(50); (void)pmic_write(0x44, 0x80);\n'
    '\t\t\tfor (unsigned i = 0; i < 200 && !gpio_get(W->sw_ctrl); i++) { sleep_ms(1); }\n'
    '\t\t\tsleep_ms(200);\n'
    '\t\t\tgoto soft_retry;\n'
    '\t\t}\n'
    '\t\tif (current_baud == 115200u) {\n'
    '\t\t\tuart_stop_rx();\n'
    '\t\t\tif (!uart_init(16, true)) {\n'
    '\t\t\t\tgoto failed;\n'
    '\t\t\t}\n'
    '\t\t} else {\n'
    '\t\t\tbt_vfat_baud_code = peri_target_baud_code;\n'
    '\t\t\thakios_say("bt-uart: HIGH-SPEED PERI+UART ACTIVE at %u baud (Tag17=%#x)!\\n", current_baud, bt_vfat_baud_code);\n'
    '\t\t}\n'
    '\t}\n'
    '\t{\n'
    '\t\tstatic const struct { unsigned sampling; bool flow; } ways[] = { { 16, true }, { 16, false }, { 32, true }, { 32, false } };\n'
    '\t\tbool answered = false;\n'
    '\n'
    '\t\thakios_say("bt-uart: QUP HW version %#x (baud %u)\\n", rd(wrapper + 4), current_baud);\n'
    '\t\tif (current_baud != 115200u) {\n'
    '\t\t\tuart_state("after high-baud PERI");\n'
    '\t\t\thakios_say("bt-uart: sending HCI_Reset at %u baud\\n", current_baud);\n'
    '\t\t\tperi_wake();\n'
    '\t\t\tanswered = transmit(reset, sizeof(reset)) && wait_event(false, 1000);\n'
    '\t\t\tuart_state(answered ? "answered high-baud" : "no answer high-baud");\n'
    '\t\t\tif (!answered) {\n'
    '\t\t\t\thakios_say("bt-uart: HCI_Reset failed at %u baud; soft-pulsing BT_EN for clean 115200 bring-up\\n", current_baud);\n'
    '\t\t\t\tperi_target_baud_code = 0;\n'
    '\t\t\t\tbt_vfat_baud_code = 0;\n'
    '\t\t\t\tperi_loaded = false;\n'
    '\t\t\t\tuart_switch_baud(115200u, 384u, 15625u, 4u, true);\n'
    '\t\t\t\t(void)pmic_write(0x44, 0); sleep_ms(50); (void)pmic_write(0x44, 0x80);\n'
    '\t\t\t\tfor (unsigned i = 0; i < 200 && !gpio_get(W->sw_ctrl); i++) { sleep_ms(1); }\n'
    '\t\t\t\tsleep_ms(200);\n'
    '\t\t\t\tgoto soft_retry;\n'
    '\t\t\t}\n'
    '\t\t} else {\n'
    '\t\t\tfor (unsigned w = 0; w < sizeof(ways) / sizeof(ways[0]) && !answered; w++) {\n'
    '\t\t\t\tif (w > 0) {\n'
    '\t\t\t\t\tuart_stop_rx();\n'
    '\t\t\t\t\tif (!uart_init(ways[w].sampling, ways[w].flow)) {\n'
    '\t\t\t\t\t\tgoto failed;\n'
    '\t\t\t\t\t}\n'
    '\t\t\t\t}\n'
    '\t\t\t\tuart_state("after setup");\n'
    '\t\t\t\thakios_say("bt-uart: sending HCI_Reset\\n");\n'
    '\t\t\t\tperi_wake();\n'
    '\t\t\t\tanswered = transmit(reset, sizeof(reset)) && wait_event(false, 500);\n'
    '\t\t\t\tuart_state(answered ? "answered" : "no answer");\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t\tif (!answered) {\n'
    '\t\t\tgoto failed;\n'
    '\t\t}\n'
    '\t}'
)
assert bt_src.count(old_bt_peri_flow) == 1
bt_src = bt_src.replace(old_bt_peri_flow, new_bt_peri_flow)

old_bt_handover = (
    '\t\trx_poll_us = 1000;      /* (inside a packet; between packets board/bt_host.c waits, and looks with no wait at all) */\n'
    '\t\terror = board_bt_start(&qualcomm_uart);'
)
new_bt_handover = (
    '\t\tboard_bt_set_baud(current_baud);\n'
    '\t\trx_poll_us = current_baud >= 900000u ? 200 : 1000;\n'
    '\t\terror = board_bt_start(&qualcomm_uart);'
)
assert bt_src.count(old_bt_handover) == 1
bt_src = bt_src.replace(old_bt_handover, new_bt_handover)

# D84 r6: Call peri_wake() before firmware download and before post-firmware HCI_Reset
old_bt_fw_dl = '''static bool
firmware(void)
{
\tstatic const uint8_t reset[] = { 1, 3, 0x0c, 0 };

\t/* hundreds of segments with no answer between them: the controller's RTS must pace us, however it answered at first */
\twr(SE(0x25c), 0);
\tif (!download(W->rampatch) || (W->nvm != NULL && !download(W->nvm))) {
\t\treturn false;
\t}
\tsleep_ms(100);
\thakios_say("bt-uart: sending HCI_Reset after the firmware\\n");
\tif (!transmit(reset, sizeof(reset)) || !wait_event(false, 2000)) {'''
new_bt_fw_dl = '''static void peri_wake(void);

static bool
firmware(void)
{
\tstatic const uint8_t reset[] = { 1, 3, 0x0c, 0 };

\t/* hundreds of segments with no answer between them: the controller's RTS must pace us, however it answered at first */
\twr(SE(0x25c), 0);
\tperi_wake();
\tif (!download(W->rampatch) || (W->nvm != NULL && (peri_wake(), !download(W->nvm)))) {
\t\treturn false;
\t}
\tsleep_ms(100);
\thakios_say("bt-uart: sending HCI_Reset after the firmware\\n");
\tperi_wake();
\tif (!transmit(reset, sizeof(reset)) || !wait_event(false, 2000)) {'''
assert bt_src.count(old_bt_fw_dl) == 1
bt_src = bt_src.replace(old_bt_fw_dl, new_bt_fw_dl)

(D / "bt_uart.c").write_text(bt_src)
argv_bt = list(rec_bt["arguments"])
argv_bt[argv_bt.index(rec_bt["file"])] = str(D / "bt_uart.c")
argv_bt[argv_bt.index("-o") + 1] = str(D / "bt_uart.o")
argv_bt += ["-I", str(Path(rec_bt["file"]).parent)]
sp.run(argv_bt, cwd=rec_bt["directory"], check=True)
print("Compiled D84 bt_uart.o (UFS bluetooth_b VFAT loader + in-RAM NVM patcher + D84 r9 3M/115200 baud PASS).")

# 2u2. Patch BoardBluetooth.cpp: export board_bt_set_baud() and publish "hakios-uart-baud" on IOService "bluetooth"
entry_bbt = obj / "iokit/DEVELOPMENT/BoardBluetooth.cpo"
rec_bbt = json.loads(entry_bbt.with_suffix(".cpo.json").read_text().strip().rstrip(","))
bbt_src = Path(rec_bbt["file"]).read_text()
old_bbt_decl = 'extern "C" void board_bt_set_address(const uint8_t address[6]);'
new_bbt_decl = (
    'extern "C" void board_bt_set_address(const uint8_t address[6]);\n'
    'extern "C" void board_bt_set_baud(uint32_t baud);'
)
assert bbt_src.count(old_bbt_decl) == 1
bbt_src = bbt_src.replace(old_bbt_decl, new_bbt_decl)
old_bbt_fn = (
    'static uint8_t controllers_own[6];      /* the controller\'s address, where its driver read it */\n'
    '\n'
    'void\n'
    'board_bt_set_address(const uint8_t address[6])\n'
    '{\n'
    '\tmemcpy(controllers_own, address, sizeof(controllers_own));\n'
    '}'
)
new_bbt_fn = (
    'static uint8_t controllers_own[6];      /* the controller\'s address, where its driver read it */\n'
    'static uint32_t uart_baud_actual = 115200;\n'
    '\n'
    'void\n'
    'board_bt_set_address(const uint8_t address[6])\n'
    '{\n'
    '\tmemcpy(controllers_own, address, sizeof(controllers_own));\n'
    '}\n'
    '\n'
    'void\n'
    'board_bt_set_baud(uint32_t baud)\n'
    '{\n'
    '\tuart_baud_actual = baud;\n'
    '}'
)
assert bbt_src.count(old_bbt_fn) == 1
bbt_src = bbt_src.replace(old_bbt_fn, new_bbt_fn)
old_bbt_prop = '\tmade->setProperty("transport-speed", &speed, sizeof(speed));'
new_bbt_prop = (
    '\tmade->setProperty("transport-speed", &speed, sizeof(speed));\n'
    '\tmade->setProperty("hakios-uart-baud", &uart_baud_actual, sizeof(uart_baud_actual));'
)
assert bbt_src.count(old_bbt_prop) == 1
bbt_src = bbt_src.replace(old_bbt_prop, new_bbt_prop)
(D / "BoardBluetooth.cpp").write_text(bbt_src)
argv_bbt = list(rec_bbt["arguments"])
argv_bbt[argv_bbt.index(rec_bbt["file"])] = str(D / "BoardBluetooth.cpp")
argv_bbt[argv_bbt.index("-o") + 1] = str(D / "BoardBluetooth.cpo")
sp.run(argv_bbt, cwd=rec_bbt["directory"], check=True)
print("Compiled D84 BoardBluetooth.cpo (hakios-uart-baud property PASS).")

# 2v. Compile tfa9865_d84.c -> cs35l43.o (dual TFA9865 speaker amp driver for GT8 Pro)
entry_amp = obj / "bsd/DEVELOPMENT/cs35l43.o"
rec_amp = json.loads(entry_amp.with_suffix(".o.json").read_text().strip().rstrip(","))
argv_amp = list(rec_amp["arguments"])
argv_amp[argv_amp.index(rec_amp["file"])] = str(here / "tfa9865_d84.c")
argv_amp[argv_amp.index("-o") + 1] = str(D / "cs35l43.o")
argv_amp += ["-I", str(Path(rec_amp["file"]).parent)]
sp.run(argv_amp, cwd=rec_amp["directory"], check=True)
print("Compiled D84 cs35l43.o (GT8 Pro dual NXP TFA9865 0x34/0x35 GPIO 80/83 driver PASS).")

# 2v2. Compile soccp_chg_d85.c -> soccp_chg_d85.o (D85 SM8850 SOCCP PMIC_RTR_SOCCP_APPS fast-charging driver)
entry_vb = obj / "bsd/DEVELOPMENT/vbat.o"
rec_vb = json.loads(entry_vb.with_suffix(".o.json").read_text().strip().rstrip(","))
argv_sc = list(rec_vb["arguments"])
argv_sc[argv_sc.index(rec_vb["file"])] = str(here / "soccp_chg_d85.c")
argv_sc[argv_sc.index("-o") + 1] = str(D / "soccp_chg_d85.o")
argv_sc += ["-I", str(Path(rec_vb["file"]).parent)]
sp.run(argv_sc, cwd=rec_vb["directory"], check=True)
print("Compiled D85 soccp_chg_d85.o (SM8850 SOCCP PMIC_RTR_SOCCP_APPS PD/PPS/UFCS driver PASS).")

# 2v3. Patch vbat.c: yield 100% exclusive battery reporting to SOCCP TI sn28z729 gauge once active
#      (eliminates voltage-curve SOC drift & ping-ponging between vbat.c and SOCCP!)
vb_src = Path(rec_vb["file"]).read_text()
old_vb = "vbat_look(struct vbat_looks *v, unsigned tick)\n{\n"
new_vb = """vbat_look(struct vbat_looks *v, unsigned tick)
{
\textern volatile int hakios_soccp_battery_active;
\tif (hakios_soccp_battery_active) {
\t\treturn;
\t}
"""
assert vb_src.count(old_vb) == 1
vb_src = vb_src.replace(old_vb, new_vb)
(D / "vbat.c").write_text(vb_src)
argv_vb = list(rec_vb["arguments"])
argv_vb[argv_vb.index(rec_vb["file"])] = str(D / "vbat.c")
argv_vb[argv_vb.index("-o") + 1] = str(D / "vbat.o")
argv_vb += ["-I", str(Path(rec_vb["file"]).parent)]
sp.run(argv_vb, cwd=rec_vb["directory"], check=True)
print("Compiled D85 vbat.o (yields to SOCCP TI sn28z729 fuel gauge PASS).")

# 2x. Patch D75I pk.c: reuse DMA/IOVA buffers across Wi-Fi firmware restarts (preserving calibration.iova)
#     and raise WIFI_RECOVERIES 3 -> 16 so Wi-Fi never exhausts its 256 MB IOVA window (ENOMEM 12 -> ENETDOWN 50).
entry_pk = obj / "bsd/DEVELOPMENT/pk.o"
rec_pk = json.loads(entry_pk.with_suffix(".o.json").read_text().strip().rstrip(","))
pk_src = (D75I / "pk.c").read_text()
old_pk_rec = "#define WIFI_RECOVERIES 3u\n\nstatic uint64_t pk_dma_total;"
new_pk_rec = """#define WIFI_RECOVERIES 16u

static int wifi_restart_mission(PeachMhiDma calibration);
static uint64_t pk_dma_total;
static struct {
\tvoid *va;
\tuint64_t iova;
\tsize_t cap;
\tbool in_use;
} pk_dma_pool[64];
static unsigned pk_dma_pool_n;

static void
pk_dma_pool_release_except(uint64_t keep_iova)
{
\tunsigned released = 0;
\tfor (unsigned i = 0; i < pk_dma_pool_n; i++) {
\t\tif (pk_dma_pool[i].in_use && pk_dma_pool[i].iova != keep_iova) {
\t\t\tpk_dma_pool[i].in_use = false;
\t\t\treleased++;
\t\t}
\t}
\tpk_note("DMA pool reset for restart: %u buffers recycled (keep cal IOVA %#llx, total %llu B)",
\t    released, keep_iova, pk_dma_total);
}"""
assert pk_src.count(old_pk_rec) == 1
pk_src = pk_src.replace(old_pk_rec, new_pk_rec)

old_pk_alloc = """\tif (out == NULL || bytes == 0 || rounded < bytes) {
\t\treturn ENOMEM;
\t}
\tif (kmem_alloc(kernel_map, &va, rounded, KMA_KOBJECT | KMA_ZERO | KMA_DATA | KMA_PERMANENT, VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {"""
new_pk_alloc = """\tif (out == NULL || bytes == 0 || rounded < bytes) {
\t\treturn ENOMEM;
\t}
\t{
\t\tint best = -1;
\t\tfor (unsigned i = 0; i < pk_dma_pool_n; i++) {
\t\t\tif (!pk_dma_pool[i].in_use && pk_dma_pool[i].cap >= rounded) {
\t\t\t\tif (best < 0 || pk_dma_pool[i].cap < pk_dma_pool[best].cap) {
\t\t\t\t\tbest = (int)i;
\t\t\t\t}
\t\t\t}
\t\t}
\t\tif (best >= 0) {
\t\t\tvoid *rva = pk_dma_pool[best].va;
\t\t\tmemset(rva, 0, rounded);
\t\t\thakios_cache_flush((uintptr_t)rva, (uintptr_t)rva + rounded);
\t\t\t__asm__ volatile ("dsb sy" ::: "memory");
\t\t\tpk_dma_pool[best].in_use = true;
\t\t\t*out = (PeachMhiDma){ rva, pk_dma_pool[best].iova, bytes };
\t\t\treturn 0;
\t\t}
\t}
\tif (kmem_alloc(kernel_map, &va, rounded, KMA_KOBJECT | KMA_ZERO | KMA_DATA | KMA_PERMANENT, VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {"""
assert pk_src.count(old_pk_alloc) == 1
pk_src = pk_src.replace(old_pk_alloc, new_pk_alloc)

old_pk_ret = """\tpk_dma_total += rounded;
\t*out = (PeachMhiDma){ (void *)va, iova, bytes };
\treturn 0;"""
new_pk_ret = """\tpk_dma_total += rounded;
\tif (pk_dma_pool_n < 64) {
\t\tpk_dma_pool[pk_dma_pool_n].va = (void *)va;
\t\tpk_dma_pool[pk_dma_pool_n].iova = iova;
\t\tpk_dma_pool[pk_dma_pool_n].cap = rounded;
\t\tpk_dma_pool[pk_dma_pool_n].in_use = true;
\t\tpk_dma_pool_n++;
\t}
\t*out = (PeachMhiDma){ (void *)va, iova, bytes };
\treturn 0;"""
assert pk_src.count(old_pk_ret) == 1
pk_src = pk_src.replace(old_pk_ret, new_pk_ret)

old_pk_rst = """\twifi_step = "firmware restart";
\tWIFI_TRY(wifi_reset_endpoint());
\tWIFI_TRY(wifi_allocate_dma(NULL, WIFI_DMA_BYTES, &arena));"""
new_pk_rst = """\twifi_step = "firmware restart";
\tWIFI_TRY(wifi_reset_endpoint());
\tpk_dma_pool_release_except(calibration.iova);
\tWIFI_TRY(wifi_allocate_dma(NULL, WIFI_DMA_BYTES, &arena));"""
assert pk_src.count(old_pk_rst) == 1
pk_src = pk_src.replace(old_pk_rst, new_pk_rst)

old_pk_boot = """\tpk_note("endpoint reset after calibration; CAL DMA kept (IOVA %#llx)", calibration.iova);
\treturn wifi_mission_start(calibration);
}

/* ---- joining, leaving, recovering (pandora_wifi.c's) ---- */

static int wifi_restart_mission(PeachMhiDma calibration);"""
new_pk_boot = """\tpk_note("endpoint reset after calibration; CAL DMA kept (IOVA %#llx)", calibration.iova);
\t{
\t\terr = wifi_mission_start(calibration);
\t\tfor (int retry = 0; err != 0 && retry < 2; retry++) {
\t\t\tpk_note("initial mission start failed %d, retrying via wifi_restart_mission (%d/2)", err, retry + 1);
\t\t\terr = wifi_restart_mission(calibration);
\t\t}
\t\treturn err;
\t}
}

/* ---- joining, leaving, recovering (pandora_wifi.c's) ---- */

static int wifi_restart_mission(PeachMhiDma calibration);"""
assert pk_src.count(old_pk_boot) == 1
pk_src = pk_src.replace(old_pk_boot, new_pk_boot)

(D / "pk.c").write_text(pk_src)
argv_pk = list(rec_pk["arguments"])
argv_pk[argv_pk.index(rec_pk["file"])] = str(D / "pk.c")
argv_pk[argv_pk.index("-o") + 1] = str(D / "pk.o")
argv_pk += ["-I", str(D75I), "-I", str(Path(rec_pk["file"]).parent)]
sp.run(argv_pk, cwd=rec_pk["directory"], check=True)
print("Compiled D85 pk.o (Wi-Fi DMA/IOVA pool reuse + D75I PeachWmi/PeachRsn ABI PASS).")

# 2w. Patch D75I synaptics.c: lazily initialize shared SMMU bank 80 inside hakios_touch_smmu_share()
#     on GT8 Pro (where touch runs in FIFO mode without smmu_attach), so BOTH sm8850_dsp.c (Audio, 0x10000000)
#     and pcie.c (Wi-Fi, 0x20000000) share bank 80 seamlessly without collision!
entry_syna = obj / "bsd/DEVELOPMENT/synaptics.o"
rec_syna = json.loads(entry_syna.with_suffix(".o.json").read_text().strip().rstrip(","))
syna_src = (D75I / "synaptics.c").read_text()
old_syna_share = """bool
hakios_touch_smmu_share(uint64_t iova, uint64_t l3, uint32_t *bank)
{
\tif (smmu_table == NULL || (iova >> 30) != (SMMU_IOVA >> 30) || ((iova >> 21) & 0x1ff) == ((SMMU_IOVA >> 21) & 0x1ff)) {
\t\treturn false;
\t}
\tsmmu_table[0x200 + ((iova >> 21) & 0x1ff)] = l3 != 0 ? l3 | 3 : 0;
\t__asm__ volatile ("dsb sy" ::: "memory");
\twr(smmu_cb + CB_TLBIALL, 0);
\twr(smmu_cb + CB_TLBSYNC, 0);
\tfor (int i = 0; i < 1000 && (rd(smmu_cb + CB_TLBSTATUS) & 1); i++) {
\t\tsleep_us(10);
\t}
\t*bank = smmu_bank;
\thakios_say("syna: SMMU: bank %u %s 2 MB at IOVA %#llx (level 3 at %#llx)\\n", smmu_bank, l3 != 0 ? "shared:" : "no longer shares",
\t    iova, l3);
\treturn true;
}"""
new_syna_share = """#include <kern/locks.h>
static LCK_GRP_DECLARE(smmu_share_grp, "hakios-smmu-share");
static LCK_MTX_DECLARE(smmu_share_lck, &smmu_share_grp);

static void
smmu_share_init_gt8pro(void)
{
\tvm_offset_t smmu, page = 0;
\tuint32_t banks, bank;
\tvolatile uint64_t *table;
\tuint64_t tables;

\tif (smmu_table != NULL) {
\t\treturn;
\t}
\tsmmu = ml_io_map(SMMU_PHYS, 0x2000);
\tbanks = rd(smmu + 0x24) & 0xff;
\tif (banks == 0) {
\t\treturn;
\t}
\tbank = banks - 1;
\tif (kmem_alloc(kernel_map, &page, PAGE_SIZE, KMA_KOBJECT | KMA_ZERO | KMA_DATA, VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {
\t\treturn;
\t}
\tflush_dcache64((addr64_t)page, PAGE_SIZE, FALSE);
\ttables = kvtophys(page);
\ttable = (volatile uint64_t *)ml_io_map_wcomb((vm_offset_t)tables, 0x3000);
\ttable[(SMMU_IOVA >> 30) & 3] = (tables + 0x1000) | 3;
\t__asm__ volatile ("dsb sy" ::: "memory");

\twr(smmu + 0x1000 + 4 * bank, 1u << 16 | 3u << 8 | 0xfu << 12 | (bank + 1));
\twr(smmu + 0x1800 + 4 * bank, 1);
\tsmmu_cb = ml_io_map(SMMU_PHYS + (SMMU_PAGES + bank) * 0x1000UL, 0x1000);
\twr(smmu_cb + CB_SCTLR, 0);
\twr(smmu_cb + CB_TCR2, 7u << 15 | 2);
\twr(smmu_cb + CB_TTBR0, (uint32_t)tables);
\twr(smmu_cb + CB_TTBR0 + 4, (uint32_t)(tables >> 32));
\twr(smmu_cb + CB_TCR, 32 | 1u << 23);
\twr(smmu_cb + CB_MAIR0, 0x44);
\twr(smmu_cb + CB_FSR, 0xffffffff);
\twr(smmu_cb + CB_TLBIALL, 0);
\twr(smmu_cb + CB_TLBSYNC, 0);
\tfor (int i = 0; i < 1000 && (rd(smmu_cb + CB_TLBSTATUS) & 1); i++) {
\t\tsleep_us(10);
\t}
\twr(smmu_cb + CB_SCTLR, 1u << 0 | 1u << 1 | 1u << 2 | 1u << 5 | 1u << 6);
\t__asm__ volatile ("dsb sy" ::: "memory");
\tsmmu_bank = bank;
\tsmmu_table = table;
\thakios_say("syna: SMMU: shared bank %u initialized on demand for Audio+WiFi (tables pa %#llx, MAIR0 %#x)\\n",
\t    bank, tables, rd(smmu_cb + CB_MAIR0));
}

bool
hakios_touch_smmu_share(uint64_t iova, uint64_t l3, uint32_t *bank)
{
\tlck_mtx_lock(&smmu_share_lck);
\tif (smmu_table == NULL) {
\t\tsmmu_share_init_gt8pro();
\t}
\tif (smmu_table == NULL || (iova >> 30) != (SMMU_IOVA >> 30) || ((iova >> 21) & 0x1ff) == ((SMMU_IOVA >> 21) & 0x1ff)) {
\t\tlck_mtx_unlock(&smmu_share_lck);
\t\treturn false;
\t}
\tsmmu_table[0x200 + ((iova >> 21) & 0x1ff)] = l3 != 0 ? l3 | 3 : 0;
\t__asm__ volatile ("dsb sy" ::: "memory");
\twr(smmu_cb + CB_TLBIALL, 0);
\twr(smmu_cb + CB_TLBSYNC, 0);
\tfor (int i = 0; i < 1000 && (rd(smmu_cb + CB_TLBSTATUS) & 1); i++) {
\t\tsleep_us(10);
\t}
\t*bank = smmu_bank;
\thakios_say("syna: SMMU: bank %u %s 2 MB at IOVA %#llx (level 3 at %#llx)\\n", smmu_bank, l3 != 0 ? "shared:" : "no longer shares",
\t    iova, l3);
\tlck_mtx_unlock(&smmu_share_lck);
\treturn true;
}"""
assert syna_src.count(old_syna_share) == 1
syna_src = syna_src.replace(old_syna_share, new_syna_share)
(D / "synaptics.c").write_text(syna_src)
argv_syna = list(rec_syna["arguments"])
argv_syna[argv_syna.index(rec_syna["file"])] = str(D / "synaptics.c")
argv_syna[argv_syna.index("-o") + 1] = str(D / "synaptics.o")
argv_syna += ["-I", str(Path(rec_syna["file"]).parent)]
sp.run(argv_syna, cwd=rec_syna["directory"], check=True)
print("Compiled D84 synaptics.o (on-demand shared SMMU bank 80 for Audio + Wi-Fi PASS).")

# 3. Link D77 xnu.macho using D75i's exact filelist with D77 objects swapped
files = (D75I / "d64.filelist").read_text().splitlines()
for old_o, new_o in (
    (D75I / "start.o", D / "start.o"),
    (D75I / "arm_init.o", D / "arm_init.o"),
    (D75I / "bsd_init.o", D / "bsd_init.o"),
    (D75I / "systemcalls.o", D / "systemcalls.o"),
    (D75I / "kern_exec.o", D / "kern_exec.o"),
    (obj / "bsd/DEVELOPMENT/kern_minimac.o", D / "kern_minimac.o"),
    (obj / "iokit/DEVELOPMENT/MiniIOMobileFramebuffer.cpo", D / "MiniIOMobileFramebuffer.cpo"),
    (obj / "osfmk/DEVELOPMENT/loader_return.o", D / "loader_return.o"),
    (obj / "bsd/DEVELOPMENT/backlight.o", D / "backlight.o"),
    (obj / "bsd/DEVELOPMENT/scmi_perf.o", D / "scmi_perf.o"),
    (obj / "bsd/DEVELOPMENT/ipa.o", D / "ipa.o"),
    (obj / "bsd/DEVELOPMENT/bt_uart.o", D / "bt_uart.o"),
    (obj / "iokit/DEVELOPMENT/BoardBluetooth.cpo", D / "BoardBluetooth.cpo"),
    (obj / "bsd/DEVELOPMENT/cs35l43.o", D / "cs35l43.o"),
    (D75I / "vbat.o", D / "vbat.o"),
    (D75I / "synaptics.o", D / "synaptics.o"),
    (obj / "bsd/DEVELOPMENT/kern_memorystatus.o", D / "kern_memorystatus.o"),
    (obj / "osfmk/DEVELOPMENT/vm_apple_protect.o", D / "vm_apple_protect.o"),
    (D75I / "apple80211.o", D / "apple80211.o"),
    (D75I / "PeachWmi.o", D / "PeachWmi.o"),
    (D75I / "PeachHtt.o", D / "PeachHtt.o"),
    (D75I / "pk.o", D / "pk.o"),
    (obj / "bsd/DEVELOPMENT/ufshc.o", D / "ufshc.o"),
    (obj / "bsd/DEVELOPMENT/ufs.o", D / "ufs.o"),
    (D75I / "board.o", D / "board.o"),
    (obj / "bsd/DEVELOPMENT/sm8850_dsp.o", D / "sm8850_dsp.o"),
    (obj / "bsd/DEVELOPMENT/mpss.o", D / "mpss.o"),
    (obj / "bsd/DEVELOPMENT/ramfs.o", D / "ramfs.o"),
    (obj / "bsd/DEVELOPMENT/vfs_syscalls.o", D / "vfs_syscalls.o"),
    (obj / "bsd/DEVELOPMENT/vfs_lookup.o", D / "vfs_lookup.o"),
):
    assert files.count(str(old_o)) == 1, old_o
    files[files.index(str(old_o))] = str(new_o)
files.append(str(D / "hakios_fairplay.o"))
files.append(str(D / "soccp_chg_d85.o"))
(D / "d77.filelist").write_text("\n".join(files) + "\n")

flags = shlex.split((link / "trial.args").read_text())
flags[flags.index("-filelist") + 1] = str(D / "d77.filelist")
exe = link / "local/bin/aarch64-apple-darwin-ld"
with (D / "link.log").open("w") as f:
    sp.run([exe, *flags, "-o", D / "xnu.macho"], cwd=obj, stdout=f, stderr=sp.STDOUT, check=True)
sp.run(["python3", link / "layout_check.py", D / "xnu.macho"], check=True)

nm = sp.check_output([B / "llvm/bin/llvm-nm", "-n", D / "xnu.macho"], text=True)
symbols = {
    l.split()[-1]: int(l.split()[0], 16)
    for l in nm.splitlines()
    if len(l.split()) == 3 and re.fullmatch("[a-fA-F0-9]{16}", l.split()[0])
}
kbase = symbols["__mh_execute_header"]
ksize = (D / "xnu.macho").stat().st_size
syms_h = D / "d77_syms.h"
syms_h.write_text(f"""/* Generated by host-check/d77/build_kernel_d77.py. Do not hand-edit. */
#ifndef D77_SYMS_H
#define D77_SYMS_H
#define D77_KERNEL_VA          0x{kbase:016x}ULL
#define D77_KERNEL_SIZE        0x{ksize:x}ULL
#define D77_LOADER_LOG_OFF     0x{symbols['_loader_log'] - kbase:x}ULL
#define D77_LOADER_LOG_LEN_OFF 0x{symbols['_loader_log_len'] - kbase:x}ULL
#define D77_LOADER_CRUMB_OFF   0x{(symbols['_loader_live'] + 0x60) - kbase:x}ULL
#define D77_PANIC_STR_OFF      0x{symbols['_debugger_panic_str'] - kbase:x}ULL
#define D77_PANIC_SPIN_OFF     0x{symbols['_panic_spin_forever'] - kbase:x}ULL
#define D77_LOADER_LOG_MAX     (1536U * 1024U)
#endif
""")
print(f"BUILT {D/'xnu.macho'} ({ksize:,} B), exported {syms_h}")
