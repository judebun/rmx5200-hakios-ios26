#!/usr/bin/env bash
# GT8 Pro (RMX5200 / RE6030L1) DSU installer for iOS 26.6.2 (23G90) d81-ios26-system.apfs
# Adapted from ios-hyper/tools/ios-hyper/phone/install-system.sh.
#
# Creates a reversible Android DSU (64 or 128 GB) in /data with d81-ios26-system.apfs at the start
# and zeros after (for persistent /private/var past block 2042368), then DISABLES the DSU
# so ColorOS/Android keeps booting normally.
#
# Usage:
#   bash gt8-install-dsu.sh /path/to/d81-ios26-system.apfs 64
#   bash gt8-install-dsu.sh --finish
#
# Undo at any time from Android: adb shell su -c 'gsi_tool wipe'
set -euo pipefail

die() { echo "gt8-install-dsu: $*" >&2; exit 1; }
POLL=${GT8_DSU_POLL:-5}
TRIES=${GT8_DSU_TRIES:-180}
TMP=/data/local/tmp/gt8-ios26-system.img

ad() { adb "$@" | tr -d '\r'; }
su_() { adb exec-out su -c "$1" | tr -d '\r'; }

in_android() {
	[ "$(adb get-state 2>/dev/null | tr -d '\r')" = device ] &&
		[ "$(su_ 'getprop sys.boot_completed' 2>/dev/null)" = 1 ] &&
		[ "$(su_ 'id -u' 2>/dev/null)" = 0 ]
}

wait_android() {
	local try=0
	until in_android; do
		try=$((try + 1))
		[ "$try" -le "$TRIES" ] || die "手机未返回 Android，回到桌面并连接 ADB 后执行: bash $0 --finish"
		sleep "$POLL"
	done
}

ask() {
	local out try
	for try in 1 2 3 4 5 6; do
		wait_android
		out=$(su_ "$1; echo \"rc=\$?\"") || out=
		case $out in *rc=*) printf '%s\n' "$out"; return 0 ;; esac
		sleep "$POLL"
	done
	die "ADB 反复断开，请稳定留在 Android 桌面后执行: bash $0 --finish"
}

finish() {
	local status out try
	echo "gt8-install-dsu: 检查 DSU 状态并禁用（若手机短暂重启属正常现象，请保持连接）..."
	out=$(ask 'getprop ro.gsid.image_running')
	[ "$(printf '%s\n' "$out" | sed -n 1p)" != 1 ] || die "手机正从 DSU 启动，请重启回正常 Android 后执行: bash $0 --finish"
	out=$(ask 'gsi_tool status')
	status=$(printf '%s\n' "$out" | grep -v '^rc=' | sed -n 1p) || status=
	if [ "$status" != installed ]; then
		ask "rm -f $TMP" >/dev/null || true
		die "DSU 未安装成功 (gsi_tool status: ${status:-empty})。可执行 adb shell su -c 'gsi_tool wipe' 清理后重试"
	fi
	for try in 1 2 3 4 5 6; do
		out=$(ask 'gsi_tool disable')
		[ "$(printf '%s\n' "$out" | tail -n 1)" = rc=0 ] && break
		[ "$try" = 6 ] && die "DSU 已安装但尚未禁用！请手动执行: adb shell su -c 'gsi_tool disable'"
		sleep "$POLL"
	done
	ask 'gsi_tool status' | grep -v '^rc=' || true
	ask "rm -f $TMP" >/dev/null || true
	echo "gt8-install-dsu: 完成！DSU 已创建并处于 disabled 状态，Android 正常启动不受影响。"
	echo "gt8-install-dsu: 如需撤销回收空间: adb shell su -c 'gsi_tool wipe'"
}

if [ "${1:-}" = --finish ]; then
	[ $# = 1 ] || die "用法: $0 --finish"
	finish
	exit 0
fi

IMG=${1:-d81-ios26-system.apfs}
GB=${2:-64}
case $GB in
	64|128) ;;
	*) die "建议容量仅允许 64 或 128 (GB)，收到 '$GB'" ;;
esac

SIZE=$((GB * 1000000000))
STORE=$((2042368 * 4096)) # 8,365,539,328 bytes (XNU ufs.c write_first)
[ -s "$IMG" ] || die "找不到镜像文件: $IMG（用法: bash $0 /path/to/d81-ios26-system.apfs 64）"
isz=$(stat -c %s "$IMG")
[ $((isz % 4096)) = 0 ] || die "$IMG 大小不是 4096 字节整数倍"
[ "$isz" -lt "$STORE" ] || die "$IMG ($isz B) 超过 write_first ($STORE B)"

[ "$(adb get-state 2>/dev/null | tr -d '\r')" = device ] || die "未检测到处于 Android/ADB 状态的手机"
dev=$(ad shell getprop ro.product.device)
mod=$(ad shell getprop ro.product.model)
[ "$dev" = RE6030L1 ] && [ "$mod" = RMX5200 ] || die "仅限 realme GT8 Pro (RMX5200/RE6030L1)，当前为 $mod/$dev"
[ "$(su_ 'id -u')" = 0 ] || die "ADB Shell 无 root 权限，请在 KernelSU/Magisk 中授予 Shell root"

status=$(su_ 'gsi_tool status' | sed -n 1p)
[ "$status" != installed ] || die "手机已存在 DSU (gsi_tool status: installed)。如需重装请先执行: adb shell su -c 'gsi_tool wipe'"

free=$(su_ "df /data | tail -1" | awk '{print $4 * 1024}')
need=$((SIZE + isz))
free_gb=$((free / 1000000000))
need_gb=$((need / 1000000000))
[ "$free" -gt $((need + 16 * 1024 * 1024 * 1024)) ] ||
	die "/data 剩余 ${free_gb} GB，创建 ${GB} GB DSU 需约 ${need_gb} GB + 16 GB 安全余量，请选更小容量或清理空间"

want=$(sha256sum < "$IMG" | cut -c1-64)
got=$(su_ "[ -f $TMP ] && sha256sum $TMP | cut -c1-64 || true")
if [ "$got" = "$want" ]; then
	echo "gt8-install-dsu: 手机端已有完整镜像且 SHA256 一致，跳过推送 ($want)"
else
	echo "gt8-install-dsu: 正在分片推送 iOS 26.6.2 系统镜像到手机 ($((isz / 1000000)) MB，规避 adb push 4GB 上限)..."
	su_ "rm -f $TMP ${TMP}.part"
	CHUNK_MB=1024
	CHUNK_BYTES=$((CHUNK_MB * 1024 * 1024))
	CHUNKS=$(((isz + CHUNK_BYTES - 1) / CHUNK_BYTES))
	CHUNK_LOCAL=$(mktemp /tmp/gt8-dsu-chunk.XXXXXX)
	trap 'rm -f "$CHUNK_LOCAL" "${said:-}"' EXIT
	for ((idx = 0; idx < CHUNKS; idx++)); do
		echo "gt8-install-dsu:   推送分片 $((idx + 1))/${CHUNKS}..."
		dd if="$IMG" of="$CHUNK_LOCAL" bs=4M skip=$((idx * CHUNK_MB / 4)) count=$((CHUNK_MB / 4)) status=none
		adb push "$CHUNK_LOCAL" "${TMP}.part"
		su_ "cat ${TMP}.part >> $TMP && rm -f ${TMP}.part"
	done
	rm -f "$CHUNK_LOCAL"
	got=$(su_ "sha256sum $TMP" | cut -c1-64)
	[ "$got" = "$want" ] || { su_ "rm -f $TMP" || true; die "手机端 SHA256 校验失败 ($got != $want)，已清理临时文件"; }
	echo "gt8-install-dsu: SHA256 校验一致 ($want)"
fi

echo "gt8-install-dsu: 正在创建 ${GB} GB DSU（slot=/data/gsi/dsu/dsu，写入镜像与清零数据区，耗时约 2~5 分钟，请勿拔线）..."
said=$(mktemp)
su_ "{ cat $TMP; head -c $((SIZE - isz)) /dev/zero; } | gsi_tool install --gsi-size $SIZE --userdata-size 1073741824 --install-dir /data/gsi/dsu/dsu; echo \"install-rc=\$?\"" |
	tee "$said" || true
rc=$(sed -n 's/^install-rc=//p' "$said")
case $rc in
	0) ;;
	'') echo "gt8-install-dsu: 安装末尾 ADB 断开（正常，等待手机稳定）" ;;
	*) echo "gt8-install-dsu: gsi_tool install 返回 $rc，继续核查状态..." ;;
esac
finish
