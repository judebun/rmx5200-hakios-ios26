#!/usr/bin/env python3
"""Build isolated D81 APFS system image for iPhone 15 Pro (iPhone16,1 / D83AP) iOS 26.6.2 (23G90).

- US region identity is set via ADT (region-info=LL/A) and Wi-Fi regulatory domain (US).
- Includes Turnip A8XX Vulkan driver + HakiosMetal.bundle + core shader .metallib libraries
  (including SpriteKit.framework/default.metallib so QQ chat works out of the box).
- Never touches frozen baselines (d71b-system.apfs, d67e-system.apfs, lafa-d80a.img).
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import importlib.util
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
root_dir = Path(os.environ.get("XUN_ROOT", str(REPO)))
b = root_dir / "build"
seven_z = b / "ios27-system/7zip-26.06/usr/lib/7zip/7z"
os_dmg = b / "ios26-system/094-95789-090.dmg"
cryptex_os_src = b / "ios26-system/cryptex-unpacked/os"
cryptex_app_src = b / "ios26-system/cryptex-unpacked/app"
dylibs_src = root_dir / "host-check/d67/dylibs"
ext_obj = b / "d71b-ext/obj"
plist_src = b / "ios-hyper/components/metal/plugin/plugin/HakiosMetal.plist"
mkapfs_py = b / "ios-hyper/tools/apfs/mkapfs.py"
font_trim_py = b / "ios-hyper/userland/tools/font_trim.py"

work_base = b / "host/ios26-sizing/d81-work"
tree = work_base / "tree"
out_img = b / "host/ios26-sizing/d81-ios26-system.apfs"

os.environ.setdefault("LANGUAGES", "en zh")
spec = importlib.util.spec_from_file_location("sel", str(b / "ios-hyper/darwin/tools/select-system.py"))
sel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sel)

PRUNED_APPS = ("Setup", "SOSBuddy", "Diagnostics", "DiagnosticsService", "ContinuityCaptureShieldUI")
PRUNED_PATHS = (
    "System/Library/CoreServices/RawCamera.bundle/RawSFD/",
    "System/Library/CoreServices/RawCameraSupport.bundle/PlugIns.assets",
    "System/Library/Isp/",
    "System/Library/DriverExtensions/",
    "System/Library/Messages/iMessageBalloons/ASMessagesProvider.bundle/",
)
PRUNED_METALLIB_DIRS = ("System/Library/CoreImage/PortraitFilters.cifilter/",)
PRUNED_FRAMEWORK_RESOURCES = (
    "System/Library/PrivateFrameworks/iWorkImport.framework/",
    "System/Library/PrivateFrameworks/IntelligenceFlowPlannerSupport.framework/",
    "System/Library/PrivateFrameworks/CameraEffectsKit.framework/",
)

# Metallibs explicitly required by QuartzCore, CoreImage, MPS, RenderBox, and SpriteKit (QQ chat)
EXTRA_METALLIB_FILES = {
    "System/Library/Frameworks/QuartzCore.framework/default.metallib",
    "System/Library/Frameworks/CoreImage.framework/default.metallib",
    "System/Library/Frameworks/SpriteKit.framework/default.metallib",
    "System/Library/Frameworks/MetalPerformanceShaders.framework/Frameworks/MPSCore.framework/default.metallib",
    "System/Library/Frameworks/MetalPerformanceShaders.framework/Frameworks/MPSImage.framework/default.metallib",
    "System/Library/Frameworks/MetalPerformanceShaders.framework/Frameworks/MPSFunctions.framework/default.metallib",
    "System/Library/PrivateFrameworks/RenderBox.framework/default.metallib",
    "System/Library/PrivateFrameworks/RenderBox.framework/archive.metallib",
}

CORE_LABELS = {
    "com.apple.notifyd",
    "com.apple.cfprefsd.xpc.daemon",
    "com.apple.cfprefsd.xpc.daemon.system",
    "com.apple.logd",
    "com.apple.syslogd",
    "com.apple.distnoted.xpc.daemon",
    "com.apple.diagnosticd",
    "com.apple.fseventsd",
    "com.apple.containermanagerd",
    "com.apple.containermanagerd.system",
    "com.apple.runningboardd",
    "com.apple.backboardd",
    "com.apple.mobile.usermanagerd",
    "com.apple.mobilegestalt.xpc",
    "com.apple.lsd",
    "com.apple.powerd",
    "com.apple.analyticsd",
    "com.apple.logd_helper",
    "com.apple.iconservices.iconservicesagent",
    "com.apple.pluginkit.pkd",
    "com.apple.SpringBoard",
}

DENY_SUBSTRINGS = (
    "watchdog",
    "driverkitd",
    "CommCenter",
    "wifi",
    "WiFi",
    "BTServer",
    "softwareupdate",
    "backupd",
    "nfcd",
    "biometrickitd",
    "pearld",
    "obliterat",
    "storage_mounter",
    "com.apple.fud",
    "sepd",
    "seputil",
    "camerad",
    "cameraispd",
    "restore",
    "jetsamproperties",
    "usb",
    "syncdefaultsd",
    "osanalytics",
    "PerfPowerServices",
    "ScreenTimeAgent",
    "airplayd",
    "fileindexerd",
    "SafariBookmarksSyncAgent",
    "safetyalertsd",
    "security.cryptexd",
    "thermalmonitord",
    "DumpPanic",
)

ONDEMAND_STRIP_KEYS = (
    "RunAtLoad",
    "KeepAlive",
    "StartInterval",
    "StartCalendarInterval",
    "WatchPaths",
    "QueueDirectories",
    "StartOnMount",
    "LaunchEvents",
    "_Conclave",
    "_LimitLoadToDeviceTree",
)

STRIPE_COLLECTION = "2939274C-F444-4AA8-806E-6E3FAFBA79B1"
STRIPE_YELLOW = 7370


def is_pruned(rel: str) -> bool:
    if rel in EXTRA_METALLIB_FILES:
        return False
    if rel.startswith("Applications/"):
        app = rel.split("/")[1]
        return app.endswith("PosterApp.app") or app[: -len(".app")] in PRUNED_APPS
    if rel.startswith(PRUNED_PATHS):
        return True
    if rel.startswith(PRUNED_METALLIB_DIRS) and rel.endswith(".metallib"):
        return True
    if rel.startswith(PRUNED_FRAMEWORK_RESOURCES) and not rel.endswith("/Info.plist"):
        return True
    return rel.startswith("System/Library/Fonts/AppFonts/") and rel not in (
        "System/Library/Fonts/AppFonts/HiraginoMincho.ttc",
        "System/Library/Fonts/AppFonts/AppleGothic.otf",
    )


def trim_loctable(path: Path) -> int:
    try:
        table = plistlib.loads(path.read_bytes())
    except Exception:
        return 0
    if not isinstance(table, dict):
        return 0
    kept = {k: v for k, v in table.items() if k.startswith("Loc") or sel.language_kept(k)}
    if len(kept) == len(table):
        return 0
    st = path.stat()
    path.write_bytes(plistlib.dumps(kept, fmt=plistlib.FMT_BINARY))
    os.chmod(path, st.st_mode & 0o777)
    return 1


def copy_tree_hardlink(src: Path, dst: Path) -> int:
    count = 0
    for cur, dirs, files in os.walk(src):
        rel = os.path.relpath(cur, src)
        d_cur = dst if rel == "." else dst / rel
        d_cur.mkdir(parents=True, exist_ok=True)
        for dname in dirs:
            sp = Path(cur) / dname
            dp = d_cur / dname
            if sp.is_symlink():
                if dp.is_symlink() or dp.exists():
                    dp.unlink()
                os.symlink(os.readlink(sp), dp)
                count += 1
        for fname in files:
            sp = Path(cur) / fname
            dp = d_cur / fname
            if dp.is_symlink() or dp.exists():
                dp.unlink()
            if sp.is_symlink():
                os.symlink(os.readlink(sp), dp)
            else:
                try:
                    os.link(sp, dp)
                except OSError:
                    shutil.copy2(sp, dp)
            count += 1
    return count


def filter_launchd_cache(cache: dict) -> tuple[dict, set[str]]:
    daemons = cache.get("LaunchDaemons", {})
    kept_execs = {
        "System/Library/PrivateFrameworks/AppIntentSchemas.framework/AppIntentSchemas.sqlite",
        "System/Library/xpc/launchd.plist",
        "System/Library/xpc/launchd.plist.sig",
        "Library/Wallpaper/DefaultWallpapers~iphone.plist",
        *EXTRA_METALLIB_FILES,
    }
    new_daemons = {}
    n_core = n_ondemand = n_dropped = 0
    edr_removed = False
    for k, orig_job in daemons.items():
        base = os.path.basename(k)
        label = base[:-len(".plist")] if base.endswith(".plist") else base
        job = dict(orig_job)
        if label in CORE_LABELS:
            job.pop("_LimitLoadToDeviceTree", None)
            job.pop("_Conclave", None)
            job["StandardErrorPath"] = "/dev/console"
            job["StandardOutPath"] = "/dev/console"
            if label in ("com.apple.backboardd", "com.apple.SpringBoard"):
                env = dict(job.get("EnvironmentVariables") or {})
                env["CA_DISABLE_SECURE_INDICATOR"] = "1"
                job["EnvironmentVariables"] = env
            if label == "com.apple.backboardd":
                ms = dict(job.get("MachServices") or {})
                if ms.pop("com.apple.libEDR.Notification", None) is not None:
                    edr_removed = True
                job["MachServices"] = ms
            new_daemons[k] = job
            n_core += 1
        else:
            if any(w in label for w in DENY_SUBSTRINGS):
                n_dropped += 1
                continue
            if not job.get("MachServices"):
                n_dropped += 1
                continue
            for strip_k in ONDEMAND_STRIP_KEYS:
                job.pop(strip_k, None)
            if label.startswith("com.apple.fairplayd."):
                job["KeepAlive"] = False
                job["ThrottleInterval"] = 600
            if label in ("com.apple.PosterBoard", "com.apple.chronod", "com.apple.paperboard"):
                job["StandardErrorPath"] = "/dev/console"
                job["StandardOutPath"] = "/dev/console"
            new_daemons[k] = job
            n_ondemand += 1
        prog = job.get("Program") or (job.get("ProgramArguments") or [None])[0]
        if isinstance(prog, str) and prog.startswith("/"):
            kept_execs.add(prog[1:])
    cache["LaunchDaemons"] = new_daemons
    print(
        f"launchd.plist: {n_core} core + {n_ondemand} on-demand = {len(new_daemons)} kept "
        f"({n_dropped} dropped), backboardd libEDR removed={edr_removed}",
        flush=True,
    )
    return cache, kept_execs


def main() -> None:
    assert os_dmg.is_file(), f"missing {os_dmg}"
    assert cryptex_os_src.is_dir() and (cryptex_os_src / "usr/lib/libobjc-trampolines.dylib").is_file()
    assert cryptex_app_src.is_dir()
    assert (ext_obj / "libvulkan_freedreno.dylib").is_file()
    assert (ext_obj / "HakiosMetal").is_file()
    assert plist_src.is_file()
    for name in ("libhakios-backlight.dylib", "libhakios-sb.dylib", "libhakios-poster.dylib"):
        assert (dylibs_src / name).is_file(), f"Missing compiled {name}"

    work_base.mkdir(parents=True, exist_ok=True)
    tree.mkdir(parents=True, exist_ok=True)

    # 1. List 094-95789-090.dmg with 7z
    slt = b / "host/ios26-sizing/os-23g90.slt"
    if not slt.is_file() or slt.stat().st_size < 100_000_000:
        print("Listing iOS 26.6.2 OS DMG with 7z ...", flush=True)
        with slt.open("w") as f:
            subprocess.run([str(seven_z), "l", "-slt", str(os_dmg)], stdout=f, check=True)
    else:
        print(f"Reusing cached {slt} ({slt.stat().st_size} bytes)", flush=True)

    # 2. Extract and filter launchd.plist
    tmp_lp = work_base / "lp"
    tmp_lp.mkdir(exist_ok=True)
    lp_path = tmp_lp / "System/Library/xpc/launchd.plist"
    if not lp_path.is_file():
        subprocess.run(
            [str(seven_z), "x", "-y", f"-o{tmp_lp}", str(os_dmg), "System/Library/xpc/launchd.plist"],
            stdout=subprocess.DEVNULL,
            check=True,
        )
    cache, kept_execs = filter_launchd_cache(plistlib.loads(lp_path.read_bytes()))

    # 3. Select & extract OS files
    manifest_path = work_base / "system.manifest"
    extracted_marker = work_base / ".extracted"
    if not extracted_marker.is_file() or not manifest_path.is_file():
        meta = {}
        source = {}
        for e in sel.entries(str(slt)):
            mode = sel.mode_bits(e["Mode"])
            path = e["Path"]
            if mode is None:
                continue
            if path.startswith(sel.STAGED_APPS):
                dest_rel = "Applications/" + path[len(sel.STAGED_APPS) :]
                source[dest_rel] = path
                path = dest_rel
            elif path.startswith("private/var/"):
                continue
            meta[path] = (
                mode,
                int(e.get("User ID") or 0),
                int(e.get("Group ID") or 0),
                e.get("Symbolic Link", ""),
                int(e.get("Size") or 0),
            )

        chosen = set()
        symlink_count = 0
        for path, (mode, uid, gid, target, size) in meta.items():
            if stat.S_ISREG(mode):
                keep = (
                    (not is_pruned(path))
                    and (
                        sel.wanted_file(path, size)
                        or path in kept_execs
                        or (path.startswith(("System/Library/Frameworks/CoreImage.framework/",
                                             "System/Library/Frameworks/MetalPerformanceShaders.framework/",
                                             "System/Library/PrivateFrameworks/RenderBox.framework/",
                                             "System/Library/Frameworks/QuartzCore.framework/",
                                             "System/Library/Frameworks/SpriteKit.framework/"))
                            and path.endswith(".metallib"))
                    )
                )
            elif stat.S_ISLNK(mode):
                keep = not is_pruned(path)
                if keep:
                    symlink_count += 1
            else:
                lproj = re.search(r"/([^/]+)\.lproj$", path)
                keep = (
                    "/" not in path
                    or path in ("private/var", "private/tmp", "private/etc", "private/preboot", "private/xarts", "private")
                    or (
                        bool(lproj)
                        and sel.language_kept(lproj.group(1))
                        and not is_pruned(path)
                        and (
                            (path.startswith(sel.WHOLE) and not path.startswith(sel.SKIP_PREFIX))
                            or (path.startswith(sel.AUDIO) and not path.startswith(sel.SKIP_AUDIO))
                        )
                    )
                )
            if keep:
                chosen.add(path)

        for path in list(chosen):
            while "/" in path:
                path = path.rsplit("/", 1)[0]
                chosen.add(path)

        files_list = work_base / "extract.files"
        total_raw = 0
        file_count = 0
        with files_list.open("w") as fl, manifest_path.open("w") as mf:
            for path in sorted(chosen):
                if path not in meta:
                    continue
                mode, uid, gid, target, size = meta[path]
                if stat.S_ISDIR(mode) and (mode & 0o777) == 0o700:
                    mode = (mode & ~0o777) | 0o755
                mf.write(f"{mode:o}\t{uid}\t{gid}\t{path}\t{target if stat.S_ISLNK(mode) else ''}\n")
                if stat.S_ISREG(mode):
                    fl.write(source.get(path, path) + "\n")
                    total_raw += size
                    file_count += 1
            for extra in (
                "40755\t0\t0\tdev\t",
                "40755\t0\t0\thakios\t",
                "40755\t0\t0\thakios/lib\t",
                "40755\t0\t0\thakios/lib/HakiosMetal.bundle\t",
                "100755\t0\t0\thakios/lib/libvulkan_freedreno.dylib\t",
                "100755\t0\t0\thakios/lib/HakiosMetal.bundle/HakiosMetal\t",
                "100644\t0\t0\thakios/lib/HakiosMetal.bundle/Info.plist\t",
                "40755\t0\t0\tSystem/Library/Extensions\t",
                "120755\t0\t0\tSystem/Library/Extensions/HakiosMetal.bundle\t/hakios/lib/HakiosMetal.bundle",
                "40755\t0\t0\tprivate/var\t",
                "41777\t0\t0\tprivate/tmp\t",
                "40755\t0\t0\tprivate/preboot/Cryptexes\t",
                "40755\t0\t0\tprivate/preboot/Cryptexes/OS\t",
                "40755\t0\t0\tprivate/preboot/Cryptexes/App\t",
                "40755\t0\t0\tprivate/preboot/Cryptexes/Supplemental\t",
                "40755\t0\t0\tSystem/Library/Caches\t",
                "120755\t0\t0\tSystem/Library/Caches/com.apple.dyld\t/System/Cryptexes/OS/System/Library/Caches/com.apple.dyld",
            ):
                mf.write(extra + "\n")
        print(
            f"Selected {file_count} OS files ({total_raw / (1 << 30):.2f} GiB), "
            f"{symlink_count} symlinks, {len(chosen)} manifest entries.",
            flush=True,
        )

        print("Extracting selected iOS 26.6.2 OS files with 7z ...", flush=True)
        res7z = subprocess.run(
            [str(seven_z), "x", "-aos", "-snl", "-bb0", "-bsp0", f"-o{tree}", str(os_dmg), f"@{files_list}"],
            capture_output=True,
            text=True,
        )
        if res7z.returncode not in (0, 1):
            print("7z stderr:", res7z.stderr[-2000:], flush=True)
            raise SystemExit(f"7z extract failed rc={res7z.returncode}")
        print(f"7z extract finished rc={res7z.returncode}", flush=True)

        staged = tree / "private/var/staged_system_apps"
        if staged.exists():
            apps_dst = tree / "Applications"
            apps_dst.mkdir(parents=True, exist_ok=True)
            for item in staged.iterdir():
                dst_item = apps_dst / item.name
                if dst_item.exists():
                    shutil.rmtree(dst_item) if dst_item.is_dir() else dst_item.unlink()
                shutil.move(str(item), str(dst_item))
            shutil.rmtree(tree / "private/var", ignore_errors=True)

        loctables = list(tree.rglob("*.loctable"))
        with ThreadPoolExecutor(os.cpu_count()) as pool:
            trimmed_loc = sum(pool.map(trim_loctable, loctables))
        print(f"Trimmed {trimmed_loc}/{len(loctables)} .loctable files to EN+ZH.", flush=True)

        emoji = tree / "System/Library/Fonts/CoreAddition/AppleColorEmoji-160px.ttc"
        if emoji.is_file():
            tmp_emoji = emoji.with_suffix(".ttc.trim")
            subprocess.run([sys.executable, str(font_trim_py), "emoji", str(emoji), str(tmp_emoji)], check=True)
            os.replace(tmp_emoji, emoji)
            print(f"Trimmed AppleColorEmoji -> {emoji.stat().st_size / (1 << 20):.1f} MiB", flush=True)

        preboot_cx = tree / "private/preboot/Cryptexes"
        if preboot_cx.exists():
            shutil.rmtree(preboot_cx)
        cx_os_dst = preboot_cx / "OS"
        cx_app_dst = preboot_cx / "App"
        (preboot_cx / "Supplemental").mkdir(parents=True, exist_ok=True)
        n_os = copy_tree_hardlink(cryptex_os_src, cx_os_dst)
        n_app = copy_tree_hardlink(cryptex_app_src, cx_app_dst)
        # Drop .symbols / .atlas from dyld cache inside the system image to save space
        cache_dst = cx_os_dst / "System/Library/Caches/com.apple.dyld"
        if cache_dst.is_dir():
            for f in list(cache_dst.iterdir()):
                if f.name.endswith((".symbols", ".atlas")):
                    f.unlink()
        print(f"Populated Cryptex OS ({n_os} entries) and Cryptex App ({n_app} entries).", flush=True)
        extracted_marker.write_text("ok\n")
    else:
        print("Reusing already-extracted d81-work/tree!", flush=True)

    # 4. Install patched launchd.plist, wallpaper, HakiOS dylibs, Turnip + HakiosMetal.bundle, /lafa-proof
    dst_lp = tree / "System/Library/xpc/launchd.plist"
    dst_lp.write_bytes(plistlib.dumps(cache, fmt=plistlib.FMT_BINARY))
    os.chmod(dst_lp, 0o644)

    wp_path = tree / "Library/Wallpaper/DefaultWallpapers~iphone.plist"
    if wp_path.is_file():
        wp = plistlib.loads(wp_path.read_bytes())
        wp["default"] = {"wallpaperIdentifier": STRIPE_YELLOW, "collectionIdentifier": STRIPE_COLLECTION}
        wp_path.write_bytes(plistlib.dumps(wp, fmt=plistlib.FMT_BINARY))
        os.chmod(wp_path, 0o644)

    hlib = tree / "hakios/lib"
    hlib.mkdir(parents=True, exist_ok=True)
    for name in ("libhakios-backlight.dylib", "libhakios-sb.dylib", "libhakios-poster.dylib"):
        dst_d = hlib / name
        shutil.copy2(dylibs_src / name, dst_d)
        os.chmod(dst_d, 0o755)

    # GPU Metal stack: Turnip A8XX + HakiosMetal.bundle
    turnip_dst = hlib / "libvulkan_freedreno.dylib"
    shutil.copy2(ext_obj / "libvulkan_freedreno.dylib", turnip_dst)
    os.chmod(turnip_dst, 0o755)

    bundle_dir = hlib / "HakiosMetal.bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(bundle_dir, 0o755)
    shutil.copy2(ext_obj / "HakiosMetal", bundle_dir / "HakiosMetal")
    os.chmod(bundle_dir / "HakiosMetal", 0o755)
    shutil.copy2(plist_src, bundle_dir / "Info.plist")
    os.chmod(bundle_dir / "Info.plist", 0o644)

    ext_dir = tree / "System/Library/Extensions"
    ext_dir.mkdir(parents=True, exist_ok=True)
    ext_link = ext_dir / "HakiosMetal.bundle"
    if ext_link.exists() or ext_link.is_symlink():
        ext_link.unlink()
    os.symlink("/hakios/lib/HakiosMetal.bundle", ext_link)

    proof = tree / "lafa-proof"
    proof.write_bytes(b"GT8PRO-D50-APFS")
    os.chmod(proof, 0o644)
    for d_rel in ("dev", "hakios", "private/var", "private/tmp"):
        (tree / d_rel).mkdir(parents=True, exist_ok=True)
    for cur, _dirs, _files in os.walk(tree):
        p = Path(cur)
        if not p.is_symlink() and (p.stat().st_mode & 0o777) == 0o700:
            p.chmod(0o755)

    # 5. Pack compressed APFS image
    tmp_out = work_base / "d81-ios26-system.apfs.tmp"
    print(f"Packing compressed APFS image -> {out_img} ...", flush=True)
    subprocess.run(
        [sys.executable, str(mkapfs_py), "-z", "-o", str(tmp_out), f"System={tree},manifest={manifest_path}"],
        check=True,
    )
    tmp_out.replace(out_img)

    # 6. Read-back verify with apfs.py
    sys.path.insert(0, str(b / "ios-hyper/tools/apfs"))
    import apfs

    c = apfs.Container(str(out_img))
    v = apfs.pick_volume(c, None)
    for check_p in (
        "/sbin/launchd",
        "/usr/libexec/backboardd",
        "/System/Library/CoreServices/SpringBoard.app/SpringBoard",
        "/System/Library/Frameworks/QuartzCore.framework/default.metallib",
        "/System/Library/Frameworks/SpriteKit.framework/default.metallib",
        "/hakios/lib/libvulkan_freedreno.dylib",
        "/hakios/lib/HakiosMetal.bundle/HakiosMetal",
        "/hakios/lib/HakiosMetal.bundle/Info.plist",
        "/System/Library/Extensions/HakiosMetal.bundle",
        "/lafa-proof",
    ):
        assert v.lookup(check_p) is not None, f"MISSING in d81-ios26-system.apfs: {check_p}"
    c.close()
    print(f"DONE {out_img} ({out_img.stat().st_size:,} bytes) READBACK VERIFIED PASS!", flush=True)


if __name__ == "__main__":
    main()
