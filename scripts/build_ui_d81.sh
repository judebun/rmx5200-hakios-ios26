#!/usr/bin/env bash
set -euo pipefail

ROOT=/home/jdbn/xun
B="$ROOT/build"
OUT="$B/host/lafa-d81/userland"
mkdir -p "$OUT"

CLANG="$B/xnu-12377-hakios-deps/host/bin/xnu-clang"
LLD="$B/llvm/bin/ld64.lld"
export LD_LIBRARY_PATH="$B/host-tools/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
SDK="$B/sdks/iPhoneOS16.5.sdk"
LDID="$B/d71b-ext/bin/ldid"
PACSTRIP="$B/host/lafa-d80/pacstrip"

DYN=("$CLANG" -arch arm64 -Xclang -target-feature -Xclang +pauth -isysroot "$SDK" -O1 -mios-version-min=16.0 "--ld-path=$LLD" -Wl,-platform_version,ios,16.0,16.5 -Wl,-fixup_chains)

finalize_macho() {
    local f="$1"
    python3 - "$f" <<'PY'
import struct, sys
with open(sys.argv[1], "r+b") as fp:
    h = fp.read(12)
    assert struct.unpack("<III", h) == (0xfeedfacf, 0x0100000c, 0), f"unexpected header {h.hex()}"
    fp.seek(8)
    fp.write(struct.pack("<I", 0x80000002))
PY
    "$PACSTRIP" macho "$f" "$f.strip" > /dev/null
    mv "$f.strip" "$f"
    "$LDID" -S "$f"
    chmod 0755 "$f"
    ls -lh "$f"
}

echo "=== 1. libhakios-cellular.dylib (23G90 Settings sim_fields + MobileGestalt_get_* + CCUI + Dual-SIM) ==="
"${DYN[@]}" -dynamiclib -install_name /.b/fw/libhakios-cellular.dylib \
    -framework Foundation -framework UIKit -lobjc \
    -Wl,-U,__CTServerConnectionGetCellularDataSettings \
    -Wl,-U,__CTServerConnectionGetCellularDataIsEnabled \
    -Wl,-U,__CTServerConnectionSetCellularDataIsEnabled \
    -Wl,-U,__CTServerConnectionGetRadioModuleIsDead \
    -Wl,-U,__CTServerConnectionIsUserIdentityModuleRequired \
    -Wl,-U,__NETRBClientGetGlobalServiceState \
    -Wl,-U,_MGCopyAnswer \
    -Wl,-U,_MGCopyAnswerWithError \
    -Wl,-U,__CTServerConnectionCopyFirmwareVersion \
    -Wl,-U,_MGGetBoolAnswer \
    -Wl,-U,_MGCopyMultipleAnswers \
    -Wl,-U,_MobileGestalt_get_cellularDataCapability \
    -Wl,-U,_MobileGestalt_get_personalHotspotCapability \
    -Wl,-U,_MobileGestalt_get_telephonyCapability \
    -Wl,-U,_sandbox_container_path_for_pid \
    -o "$OUT/libhakios-cellular.dylib" \
    "$ROOT/host-check/d81/cellular_d81.m"
finalize_macho "$OUT/libhakios-cellular.dylib"

echo "=== 2. libhakios-sbcell.dylib (23G90 Dual-SIM status bar) ==="
"${DYN[@]}" -dynamiclib -install_name /.b/fw/libhakios-sbcell.dylib \
    -framework CoreFoundation -lobjc \
    -o "$OUT/libhakios-sbcell.dylib" \
    "$ROOT/host-check/d81/sb_cellular_d81.c"
finalize_macho "$OUT/libhakios-sbcell.dylib"

echo "=== 2b. mg_cell (D83AP + telephony + dual-SIM MobileGestalt CacheExtra) ==="
"${DYN[@]}" -framework CoreFoundation \
    -Wl,-U,_MGCopyAnswer \
    -Wl,-U,_MGGetBoolAnswer \
    -o "$OUT/mg_cell" \
    "$ROOT/host-check/d81/mg_cell_d81.c"
finalize_macho "$OUT/mg_cell"

echo "=== 2c. net_test (en1 DHCP daemon with IPConfiguration retry) ==="
"${DYN[@]}" -fobjc-arc -framework Foundation -framework SystemConfiguration -framework Network \
    -o "$OUT/net_test" \
    "$ROOT/host-check/d81/net_test_d81.m"
finalize_macho "$OUT/net_test"

echo "=== 2d. libhakios-sms.dylib (23G90 Dual-SIM SMS + CTMessageTypeSMS + countryCode + filter bypass + BlastDoor interpose) ==="
"${DYN[@]}" -fobjc-arc -dynamiclib -install_name /.b/fw/libhakios-sms.dylib \
    -framework Foundation -lobjc \
    -Wl,-U,_sandbox_check \
    -o "$OUT/libhakios-sms.dylib" \
    "$ROOT/host-check/d81/inject_sms_d81.m"
finalize_macho "$OUT/libhakios-sms.dylib"

echo "=== 2e. libhakios-calls.dylib (23G90 Dual-SIM CallKit provider for /dev/hakios-voice) ==="
"${DYN[@]}" -O2 -fobjc-arc -dynamiclib -install_name /.b/fw/libhakios-calls.dylib \
    -framework Foundation -lobjc \
    -o "$OUT/libhakios-calls.dylib" \
    "$ROOT/host-check/d81/inject_calls_d81.m"
finalize_macho "$OUT/libhakios-calls.dylib"

echo "=== 2f. libhakios-wallpaper.dylib (CollectionsPoster FPS cap + static stripe rasterizer) ==="
"${DYN[@]}" -O2 -dynamiclib -install_name /.b/fw/libhakios-wallpaper.dylib \
    -framework Foundation -framework QuartzCore -framework CoreGraphics -lobjc \
    -o "$OUT/libhakios-wallpaper.dylib" \
    "$ROOT/host-check/d81/inject_wallpaper_d81.m"
finalize_macho "$OUT/libhakios-wallpaper.dylib"

echo "=== 2f2. libhakios-bili.dylib (bili-universal VOD SampleBuffer=0 + GPU composite + AV1/VP9 filter) ==="
"${DYN[@]}" -O2 -dynamiclib -install_name /.b/fw/libhakios-bili.dylib \
    -framework Foundation -framework QuartzCore -framework Metal -framework CoreVideo -framework CoreMedia -framework VideoToolbox -framework AVFoundation -lobjc \
    -o "$OUT/libhakios-bili.dylib" \
    "$ROOT/host-check/d81/inject_bili_d85.m"
finalize_macho "$OUT/libhakios-bili.dylib"

echo "=== 2f3. libhakios-videodec.dylib (HakiOS FFmpeg H.264/HEVC VideoToolbox + VTParavirt decoder) ==="
FFP="$B/d71b-ext/ffmpeg/prefix"
"${DYN[@]}" -O2 -DHAKIOS_IOS27 -dynamiclib -install_name /.b/fw/libhakios-videodec.dylib \
    -I"$FFP/include" \
    -framework CoreFoundation -framework CoreMedia -framework CoreVideo -framework VideoToolbox -framework AudioToolbox -framework IOSurface -lobjc \
    -Wl,-U,_VTRegisterVideoDecoder -Wl,-U,_VTVideoDecoderGetClassID -Wl,-U,_VTDecoderSessionGetPixelBufferPool \
    -Wl,-U,_VTDecoderSessionSetPixelBufferAttributes -Wl,-U,_VTDecoderSessionEmitDecodedFrame \
    -Wl,-U,_CMDerivedObjectCreate -Wl,-U,_CMBaseObjectGetDerivedStorage \
    -o "$OUT/libhakios-videodec.dylib" \
    "$B/ios-hyper/components/video/src/videodec.c" "$B/ios-hyper/components/video/src/vtparavirt.c" \
    "$FFP/lib/libavcodec.a" "$FFP/lib/libavutil.a" -lm
python3 - "$OUT/libhakios-videodec.dylib" <<'PY'
import struct, sys
with open(sys.argv[1], "r+b") as fp:
    h = fp.read(12)
    assert struct.unpack("<III", h) == (0xfeedfacf, 0x0100000c, 0), f"unexpected header {h.hex()}"
    fp.seek(8)
    fp.write(struct.pack("<I", 0x80000002))
PY
"$LDID" -S "$OUT/libhakios-videodec.dylib"
chmod 0755 "$OUT/libhakios-videodec.dylib"
ls -lh "$OUT/libhakios-videodec.dylib"

echo "=== 2g. bluetool (com.apple.BlueTool XPC responder + btkick daemon) ==="
"${DYN[@]}" -framework CoreFoundation -framework IOKit \
    -o "$OUT/bluetool" \
    "$B/ios-hyper/components/bluetooth/bluetool.c"
finalize_macho "$OUT/bluetool"
"$LDID" -S"$B/ios-hyper/components/bluetooth/bluetool.entitlements" "$OUT/bluetool"

echo "=== 2h. libhakios-bt.dylib (bluetoothd + audiomxd controller guard, D84 r7 23G90-safe) ==="
"${DYN[@]}" -fobjc-arc -dynamiclib -install_name /.b/fw/libhakios-bt.dylib \
    -framework Foundation \
    -o "$OUT/libhakios-bt.dylib" \
    "$ROOT/host-check/d81/inject_bt_d84.m"
finalize_macho "$OUT/libhakios-bt.dylib"

echo "=== 2i. libhakios-sbbt.dylib (SpringBoard Control Center Bluetooth button) ==="
"${DYN[@]}" -dynamiclib -install_name /.b/fw/libhakios-sbbt.dylib \
    -framework CoreFoundation -framework IOKit -lobjc \
    -o "$OUT/libhakios-sbbt.dylib" \
    "$B/ios-hyper/components/bluetooth/sb_bluetooth.c"
finalize_macho "$OUT/libhakios-sbbt.dylib"

echo "=== 2j. HakiosAudio (AudioServerPlugIn HAL bundle for /dev/hakios-audio, D84 r6 19.2MHz scanner) ==="
"${DYN[@]}" -DHAKIOS_IOS27 -bundle -framework CoreFoundation \
    -o "$OUT/HakiosAudio" \
    "$ROOT/host-check/d81/audio_plugin_d84.c"
finalize_macho "$OUT/HakiosAudio"

echo "=== 3. Repack root.img + lafa-d81.img ==="
cd "$ROOT"
python3 host-check/d81/build_root_d81.py
python3 host-check/d81/build_d81.py
