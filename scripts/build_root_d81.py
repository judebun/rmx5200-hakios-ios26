"""Build D77 md0 APFS image (root.img): identical to D75i firmware + xpc_launchd.plist, plus /dev and /mnt mount points."""
from pathlib import Path
import hashlib
import os
import plistlib
import shutil
import subprocess as sp
import sys

REPO = Path(__file__).resolve().parents[1]
root = Path(os.environ.get("XUN_ROOT", str(REPO)))
B = root / "build"
D = B / "host/lafa-d81"
D.mkdir(parents=True, exist_ok=True)
apfs_py = B / "ios-hyper/tools/apfs/apfs.py"
mkapfs_py = B / "ios-hyper/tools/apfs/mkapfs.py"
sys_apfs = B / "host/ios26-sizing/d81-ios26-system.apfs"
peach_vendor = root / "gt8-wifi-fw/gt8-wifi-fw/peach"
peach_odm = root / "gt8-wifi-odm/peach"

stage = D / "fw-stage"
if stage.exists():
    shutil.rmtree(stage)
fw_dir = stage / "fw"
fw_dir.mkdir(parents=True)
(stage / "dev").mkdir()
(stage / "mnt").mkdir()

fw_copies = [
    (peach_vendor / "amss20.bin", "amss20.bin"),
    (peach_odm / "bdwlan.elf", "bdwlan.elf"),
    (peach_odm / "bdwlan.elf", "bd_p2.elf"),
    (peach_odm / "regdb.bin", "regdb_xiaomi.bin"),
    (peach_odm / "regdb.bin", "regdb.bin"),
    (peach_vendor / "phy_ucode20.elf", "phy_ucode20.elf"),
    (peach_vendor / "aux_ucode20.elf", "aux_ucode20.elf"),
    (peach_vendor / "qdss_trace_config_v2.cfg", "qdss_trace_config_v2.cfg"),
    (peach_vendor / "qdss_trace_config_v2.cfg", "qdss_trace_config_perf_v2.cfg"),
]
for src_p, dst_name in fw_copies:
    assert src_p.is_file(), f"missing {src_p}"
    shutil.copyfile(src_p, fw_dir / dst_name)
(fw_dir / "wlan_mac.bin").write_text("wlan0=c04327eb894d\n")

# D80: Read-only EFS copies for mpss.c rmtfs_load() (kept strictly in RAM; physical LUN 5 sdf is NEVER touched)
efs_src = root / "gt8-modem-fw/efs"
for efs_name in ("modemst1.img", "modemst2.img", "fsc.img", "fsg.img"):
    p = efs_src / efs_name
    assert p.is_file(), f"missing {p}"
    shutil.copyfile(p, fw_dir / efs_name)

# D80: Cellular userland dylibs + en1 DHCP daemon + mg_cell (arm64e, pacstrip + ldid -S, world-executable at /.b/fw/)
ul_src = D / "userland"
for ul_name in (
    "libhakios-cellular.dylib",
    "libhakios-sbcell.dylib",
    "libhakios-sms.dylib",
    "libhakios-calls.dylib",
    "libhakios-wallpaper.dylib",
    "libhakios-bili.dylib",
    "libhakios-videodec.dylib",
    "bluetool",
    "libhakios-bt.dylib",
    "libhakios-sbbt.dylib",
    "net_test",
    "mg_cell",
):
    p = ul_src / ul_name
    assert p.is_file(), f"missing {p} (run host-check/d80/build_userland_d80.sh first)"
    dst = fw_dir / ul_name
    shutil.copyfile(p, dst)
    dst.chmod(0o755)
stage.chmod(0o755)
fw_dir.chmod(0o755)

def apfs_cat(path: str) -> bytes:
    return sp.check_output([sys.executable, str(apfs_py), "cat", str(sys_apfs), path])

for fn in (
    "extensions.plist",
    "extensions.plist.sig",
    "foreground_user_endpoints.plist",
    "launchd.plist.sig",
):
    (fw_dir / f"xpc_{fn}").write_bytes(apfs_cat(f"/System/Library/xpc/{fn}"))

launchd_cache = plistlib.loads(apfs_cat("/System/Library/xpc/launchd.plist"))
wifid_job = plistlib.loads(apfs_cat("/System/Library/LaunchDaemons/com.apple.wifid.plist"))
assert wifid_job.get("Label") == "com.apple.wifid"
wifid_job.pop("_LimitLoadToDeviceTree", None)
wifid_job.pop("_Conclave", None)
wifid_job["StandardOutPath"] = "/dev/console"
wifid_job["StandardErrorPath"] = "/dev/console"

ld = launchd_cache["LaunchDaemons"]
ld["/System/Library/LaunchDaemons/com.apple.wifid.plist"] = wifid_job

# D80: Keep configd alive (prevent jetsam idle-exit from dropping en1 DHCP/routes/DNS)
cfgd = ld.get("/System/Library/LaunchDaemons/com.apple.configd.plist")
assert cfgd is not None, "missing com.apple.configd.plist"
cfgd["KeepAlive"] = True
cfgd["EnablePressuredExit"] = False

# D80: Run net_test cell daemon to configure en1 via configd IPConfiguration DHCP and rank Wi-Fi first
ld["/System/Library/LaunchDaemons/com.ioshyper.cell.plist"] = {
    "Label": "com.ioshyper.cell",
    "ProgramArguments": ["/.b/fw/net_test", "cell"],
    "RunAtLoad": True,
    "KeepAlive": {"SuccessfulExit": False},
    "UserName": "root",
    "ProcessType": "Interactive",
    "EnablePressuredExit": False,
    "ExitTimeOut": 5,
    "ThrottleInterval": 5,
    "StandardOutPath": "/dev/console",
    "StandardErrorPath": "/dev/console",
}

# D80: Set cellular-data & personal-hotspot in MobileGestalt CacheExtra so iOS 27 Settings shows Cellular/Hotspot
ld["/System/Library/LaunchDaemons/com.ioshyper.mgcell.plist"] = {
    "Label": "com.ioshyper.mgcell",
    "ProgramArguments": ["/.b/fw/mg_cell"],
    "RunAtLoad": True,
    "KeepAlive": False,
    "UserName": "root",
    "ProcessType": "Background",
    "EnablePressuredExit": False,
    "ExitTimeOut": 5,
    "StandardOutPath": "/dev/console",
    "StandardErrorPath": "/dev/console",
}

# D81 (iOS 26.6.2 23G90): use native v78 iOS 26.6.2 libredwood26_store.dylib + redwood_* + 23G90 libhakios-sb.dylib
apple_out = root / "apple_id_extracted/out"
for bin_name in ("libredwood26_store.dylib", "redwood_anisetted", "redwood_nacd", "redwood_fpdec", "libhakios-kcfix.dylib", "libredwood26_fp.dylib"):
    src_b = apple_out / bin_name
    dst_b = fw_dir / bin_name
    assert src_b.is_file(), f"missing {src_b}"
    shutil.copyfile(src_b, dst_b)
    dst_b.chmod(0o755)
sb26 = root / "host-check/d81/libhakios-sb.dylib"
assert sb26.is_file(), f"missing {sb26}"
shutil.copyfile(sb26, fw_dir / "libhakios-sb.dylib")
(fw_dir / "libhakios-sb.dylib").chmod(0o755)

ld["/System/Library/LaunchDaemons/com.redwood.anisetted.plist"] = {
    "Label": "com.redwood.anisetted",
    "ProgramArguments": ["/.b/fw/redwood_anisetted"],
    "RunAtLoad": True,
    "KeepAlive": True,
    "UserName": "root",
    "ProcessType": "Adaptive",
    "EnablePressuredExit": False,
    "ExitTimeOut": 3,
    "ThrottleInterval": 1,
    "StandardOutPath": "/dev/console",
    "StandardErrorPath": "/dev/console",
    "JetsamProperties": {
        "ActiveSoftMemoryLimit": 48,
        "InactiveHardMemoryLimit": 32,
        "JetsamMemoryLimit": 48,
        "JetsamPriority": 100,
    },
}
ld["/System/Library/LaunchDaemons/com.redwood.nacd.plist"] = {
    "Label": "com.redwood.nacd",
    "ProgramArguments": ["/.b/fw/redwood_nacd", "--state-dir", "/private/var/hakios_sapd/nac", "--port", "19836"],
    "RunAtLoad": True,
    "KeepAlive": True,
    "UserName": "root",
    "EnablePressuredExit": False,
    "ThrottleInterval": 5,
    "StandardOutPath": "/dev/console",
    "StandardErrorPath": "/dev/console",
    "JetsamProperties": {
        "ActiveSoftMemoryLimit": 2048,
        "InactiveHardMemoryLimit": 2048,
        "JetsamMemoryLimit": 2048,
        "JetsamPriority": 100,
    },
}
# D84: Enable Bluetooth (BlueTool XPC responder + btkick + bluetoothd KeepAlive) and Speaker Audio (audiomxd)
bt_job = ld.get("/System/Library/LaunchDaemons/com.apple.BlueTool.plist")
if bt_job is None:
    bt_job = plistlib.loads(apfs_cat("/System/Library/LaunchDaemons/com.apple.BlueTool.plist"))
bt_job["ProgramArguments"] = ["/.b/fw/bluetool"]
bt_job["UserName"] = "root"
bt_job["EnablePressuredExit"] = False
bt_job["StandardOutPath"] = "/dev/console"
bt_job["StandardErrorPath"] = "/dev/console"
ld["/System/Library/LaunchDaemons/com.apple.BlueTool.plist"] = bt_job

btd_job = ld.get("/System/Library/LaunchDaemons/com.apple.bluetoothd.plist")
if btd_job is None:
    btd_job = plistlib.loads(apfs_cat("/System/Library/LaunchDaemons/com.apple.bluetoothd.plist"))
btd_job["KeepAlive"] = {"SuccessfulExit": False}
btd_job["ThrottleInterval"] = 10
btd_job["StandardOutPath"] = "/dev/console"
btd_job["StandardErrorPath"] = "/dev/console"
ld["/System/Library/LaunchDaemons/com.apple.bluetoothd.plist"] = btd_job

ld["/System/Library/LaunchDaemons/com.ioshyper.btkick.plist"] = {
    "Label": "com.ioshyper.btkick",
    "ProgramArguments": ["/.b/fw/bluetool", "kick"],
    "RunAtLoad": True,
    "UserName": "root",
    "ProcessType": "Background",
    "StandardOutPath": "/dev/console",
    "StandardErrorPath": "/dev/console",
}

amx_job = ld.get("/System/Library/LaunchDaemons/com.apple.audiomxd.plist")
if amx_job is None:
    amx_job = plistlib.loads(apfs_cat("/System/Library/LaunchDaemons/com.apple.audiomxd.plist"))
amx_job["StandardOutPath"] = "/dev/console"
amx_job["StandardErrorPath"] = "/dev/console"
ld["/System/Library/LaunchDaemons/com.apple.audiomxd.plist"] = amx_job

for bad in (
    "/System/Library/LaunchDaemons/com.apple.cameracaptured.plist",
    "/System/Library/LaunchDaemons/com.apple.locationd.plist",
    "/System/Library/LaunchDaemons/com.apple.perfpowermetricd.plist",
):
    ld.pop(bad, None)
(fw_dir / "xpc_launchd.plist").write_bytes(plistlib.dumps(launchd_cache, fmt=plistlib.FMT_BINARY))

# D84: stage /System/Library/Audio/Plug-Ins/HAL overlay at /.b/hal
#      containing BOTH HakiosAudio.driver (Speaker/Hawking/Actuator/Codec -> /dev/hakios-audio)
#      AND native 23G90 BTAudioHALPlugin.driver (Bluetooth A2DP)
hal_dir = stage / "hal"
hk_drv = hal_dir / "HakiosAudio.driver"
hk_drv.mkdir(parents=True)
hk_bin = ul_src / "HakiosAudio"
hk_plist = B / "ios-hyper/components/audio/audio_plugin.plist"
assert hk_bin.is_file(), f"missing {hk_bin}"
assert hk_plist.is_file(), f"missing {hk_plist}"
shutil.copyfile(hk_bin, hk_drv / "HakiosAudio")
(hk_drv / "HakiosAudio").chmod(0o755)
shutil.copyfile(hk_plist, hk_drv / "Info.plist")
(hk_drv / "Info.plist").chmod(0o644)

bt_drv = hal_dir / "BTAudioHALPlugin.driver"
(bt_drv / "_CodeSignature").mkdir(parents=True)
for rel_bt, mode in (
    ("BTAudioHALPlugin", 0o755),
    ("Info.plist", 0o644),
    ("SpatialAudio.loctable", 0o644),
    ("_CodeSignature/CodeResources", 0o644),
):
    dst_f = bt_drv / rel_bt
    dst_f.write_bytes(apfs_cat(f"/System/Library/Audio/Plug-Ins/HAL/BTAudioHALPlugin.driver/{rel_bt}"))
    dst_f.chmod(mode)
hal_dir.chmod(0o755)
hk_drv.chmod(0o755)
bt_drv.chmod(0o755)

# D80A: stage complete SpriteKit.framework (11 KB tree + 93 KB real iOS 27 default.metallib) at /.b/sk
# so vfs_lookup.c overlays /System/Library/Frameworks/SpriteKit.framework without modifying frozen d71b-system.apfs
sk_src = B / "host/ios27-sizing/d71b-work/tree/System/Library/Frameworks/SpriteKit.framework"
sk_ml = root / "host-check/d80a/SpriteKit_default.metallib"
assert sk_src.is_dir(), f"missing {sk_src}"
assert sk_ml.is_file(), f"missing {sk_ml}"
sk_dst = stage / "sk"
shutil.copytree(sk_src, sk_dst)
shutil.copyfile(sk_ml, sk_dst / "default.metallib")

# D84 r17: stage PencilKit metallibs at /.b/pk (with symlinks to all real PencilKit.framework entries)
# so vfs_lookup.c overlays /System/Library/Frameworks/PencilKit.framework + default.metallib + SixChannelComposite.ci.metallib
# without modifying frozen d81-ios26-system.apfs (fixes ScreenshotServicesService PencilKit computeFunction nil crash!)
pk_def_ml = root / "host-check/d81/PencilKit_default.metallib"
pk_six_ml = root / "host-check/d81/PencilKit_SixChannelComposite.ci.metallib"
assert pk_def_ml.is_file(), f"missing {pk_def_ml}"
assert pk_six_ml.is_file(), f"missing {pk_six_ml}"
pk_dst = stage / "pk"
pk_dst.mkdir(parents=True)
shutil.copyfile(pk_def_ml, pk_dst / "default.metallib")
(pk_dst / "default.metallib").chmod(0o644)
shutil.copyfile(pk_six_ml, pk_dst / "SixChannelComposite.ci.metallib")
(pk_dst / "SixChannelComposite.ci.metallib").chmod(0o644)
pk_ls = sp.check_output([sys.executable, str(apfs_py), "ls", str(sys_apfs), "/System/Library/Frameworks/PencilKit.framework"], text=True)
for line in pk_ls.splitlines():
    parts = line.split()
    if len(parts) < 5:
        continue
    # apfs.py ls format: mode uid:gid size ino name [decmpfs ...]
    name = parts[4]
    if name in ("default.metallib", "SixChannelComposite.ci.metallib"):
        continue
    os.symlink(f"/System/Library/Frameworks/PencilKit.framework/{name}", pk_dst / name)
pk_dst.chmod(0o755)

out_img = D / "root.img"
if out_img.exists():
    out_img.unlink()
sp.run([sys.executable, str(mkapfs_py), "--plain", "fw", "-o", str(out_img), f"D81FW={stage}"], check=True)
sz = out_img.stat().st_size
assert sz >= 4 * 1024 * 1024, sz
print(f"Built {out_img}: {sz:,} bytes ({sz / (1024 * 1024):.2f} MiB)")

ls_root = sp.check_output([sys.executable, str(apfs_py), "ls", str(out_img), "/"], text=True)
assert " dev" in ls_root and " mnt" in ls_root and " fw" in ls_root and " sk" in ls_root and " hal" in ls_root and " pk" in ls_root, ls_root
for f in sorted(fw_dir.iterdir()):
    expected = f.read_bytes()
    got = sp.check_output([sys.executable, str(apfs_py), "cat", str(out_img), f"/fw/{f.name}"])
    assert got == expected, f"readback mismatch on /fw/{f.name}"
got_sk = sp.check_output([sys.executable, str(apfs_py), "cat", str(out_img), "/sk/default.metallib"])
assert got_sk == sk_ml.read_bytes(), "readback mismatch on /sk/default.metallib"
got_pk_def = sp.check_output([sys.executable, str(apfs_py), "cat", str(out_img), "/pk/default.metallib"])
assert got_pk_def == pk_def_ml.read_bytes(), "readback mismatch on /pk/default.metallib"
got_pk_six = sp.check_output([sys.executable, str(apfs_py), "cat", str(out_img), "/pk/SixChannelComposite.ci.metallib"])
assert got_pk_six == pk_six_ml.read_bytes(), "readback mismatch on /pk/SixChannelComposite.ci.metallib"
got_hk = sp.check_output([sys.executable, str(apfs_py), "cat", str(out_img), "/hal/HakiosAudio.driver/HakiosAudio"])
assert got_hk == hk_bin.read_bytes(), "readback mismatch on /hal/HakiosAudio.driver/HakiosAudio"
got_bthal = sp.check_output([sys.executable, str(apfs_py), "cat", str(out_img), "/hal/BTAudioHALPlugin.driver/BTAudioHALPlugin"])
assert got_bthal == (bt_drv / "BTAudioHALPlugin").read_bytes(), "readback mismatch on BTAudioHALPlugin"
print("D84 root.img ALL FILES + /dev + /mnt + /sk + /hal + /pk BIT-FOR-BIT VERIFIED PASS")
