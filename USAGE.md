# 使用与构建指南（USAGE）

本文档说明如何在 **realme GT8 Pro（`RMX5200` / `lafa` / SM8850）** 上构建、临时引导并日常使用本项目的 iOS 26.6.2 (`23G90`) 系统。

> [!WARNING]
> **安全铁律**
> - **仅使用 `fastboot boot` 临时引导**，不要执行 `fastboot flash`、`fastboot erase` 或修改任何原厂底层分区。
> - 任何操作前请完整备份手机数据与原厂 `boot` / `vendor_boot` / `init_boot` 分区。
> - 如需返回原厂 Android，长按电源键重启手机即可。

---

## 一、前置准备

本仓库仅包含开源源码、补丁与构建脚本，构建前需在本地 Linux 主机（建议 Ubuntu/Arch，x86_64，安装 `clang`、`lld`、`python3`、`mtools`、`go`）准备好以下输入：

1. **已解锁 Bootloader 的 realme GT8 Pro (`RMX5200`)**，以及可用的 `adb` / `fastboot` 工具。
2. **合法获取的 iOS 26.6.2 (`23G90`, `iPhone16,1` / `D83AP`) IPSW**（用于生成本地 APFS 系统卷与抽取所需资源）。
3. **上游依赖源码与工具链**：
   - `xnu-12377`（HakiOS 补丁版）与 iOS 16.5 SDK、`xnu-clang`、`ldid`、`pacstrip`
   - `ios-hyper`（HakiOS 用户态/视频/蓝牙组件）与 `UniXNU` / `Mu-Silicium` UEFI 框架
   - **GPU 驱动（Mesa Turnip A8XX + `metal2vulkan` / `HakiosMetal`）**：按上游交叉编译 `libvulkan_freedreno.dylib` 与 `HakiosMetal`，放到 `$XUN_ROOT/build/d71b-ext/obj/`（`build_system_d81.py` 打包系统卷时会自动装入 `/hakios/lib/` 并链接到 `/System/Library/Extensions/HakiosMetal.bundle`）
   - FFmpeg `n7.1`（交叉编译 `h264`/`hevc` 静态库供 `libhakios-videodec.dylib` 使用）
   - **Apple ID / App Store（Redwood 组件）**：参考 [GIT-LINCC/nx789j-hakios-ios26](https://github.com/GIT-LINCC/nx789j-hakios-ios26)（v78）编译以下 6 个文件并放到 `$XUN_ROOT/apple_id_extracted/out/`，`build_root_d81.py` 会自动打包并注册对应的 LaunchDaemon：
     - `libredwood26_store.dylib`（Apple ID / App Store 账号与商店注入）
     - `redwood_anisetted`（Anisette 服务，对应 `com.redwood.anisetted`）
     - `redwood_nacd`（NAC / 2FA 认证服务，监听本地 `19836` 端口，状态目录 `/private/var/hakios_sapd/nac`）
     - `redwood_fpdec` + `libredwood26_fp.dylib`（App Store 应用 FairPlay 解密，配合 `kernel/hakios_fairplay.c` 的 `/dev/hakios_fp` 透明按页解密）
     - `libhakios-kcfix.dylib`（Keychain 适配修复）
     - 另需由 `userland/inject_sb_23g90.c` 编译 `libhakios-sb.dylib` 供 `build_root_d81.py` 打包。
4. **从本机原厂固件提取的设备侧文件**：
   - `UFSDxe.efi`（SM8850 UFS 4.1 UEFI 驱动，由引导器从 `payload.fat` 动态加载）
   - 手机 `modem_b` / `bluetooth_b` 分区固件（运行时直接由内核从手机 UFS VFAT 读取，无需重复打包）

---

## 二、构建步骤

构建脚本已全部去除了本机硬编码路径，只需通过环境变量 `XUN_ROOT` 指定存放 `build/` 上游工具链与固件的工作目录（默认当前仓库根目录），然后按顺序执行：

```bash
export XUN_ROOT=/path/to/your/workspace
```

### 1. 生成持久化 iOS 26.6.2 APFS 系统卷（仅首次）
```bash
python3 scripts/build_system_d81.py
```
生成本地 `d81-ios26-system.apfs` 后，通过 Android DSU 机制将其安装到 DSU 动态分区（不会覆盖原厂 Android 系统与数据）。

### 2. 编译 XNU 内核（含 SM8850 驱动与补丁）
```bash
python3 scripts/build_kernel_d81.py
```
将编译内核并集成以下驱动与补丁：
- SM8850 UFS 4.1 + DSU 持久化挂载、`MiniIOMobileFramebuffer`（120Hz `fb_direct` + `fb_double=1`）
- WCN7850 Wi-Fi（IOVA 复用 + 60s 稳连）、蓝牙 UART、双 NXP TFA9865 外放
- `soccp_chg_d85.c`（TI `sn28z729` 电量计 + 公版 PPS/UFCS 直充快充 + 平滑恒压降流与温控）
- `loader_return.c`（无限容量实时 USB 日志）与 `kern_exec.c`（用户态注入表）

### 3. 编译用户态组件并打包最终启动镜像
```bash
bash scripts/build_ui_d81.sh
```
该脚本会依次完成：
1. 编译全部用户态注入库与 HAL（`libhakios-cellular.dylib`、`libhakios-sbcell.dylib`、`libhakios-sms.dylib`、`libhakios-calls.dylib`、`libhakios-bili.dylib`、`libhakios-videodec.dylib`、`libhakios-bt.dylib`、`libhakios-sbbt.dylib`、`HakiosAudio` 等）；
2. 调用 `scripts/build_root_d81.py` 打包并逐字节校验 `root.img`；
3. 调用 `scripts/build_d81.py` 生成最终 Android Boot v4 镜像并通过 FV / `audit-fd.py` 审计。

---

## 三、临时引导进入 iOS 26.6.2

1. 将手机重启至 Bootloader（`adb reboot bootloader` 或关机后按音量减 + 电源键）。
2. 在电脑执行临时引导（**不刷写任何分区**）：
   ```bash
   fastboot boot lafa-d85.img
   ```
3. 手机将自动完成 UFS 4.1 冷启动并从本机 DSU 分区引导进入 iOS 26.6.2（可全程脱机，无需插电脑）。
4. **回到原厂 Android**：长按电源键强制重启，手机会自动进入原厂 Android 系统。

---

## 四、可选：通过 USB 抓取无限实时日志

1. 编译宿主机日志工具：
   ```bash
   go build -o lafa-d71b-send tools/client71b.go
   ```
2. 手机运行 iOS 期间插上电脑 USB，执行：
   ```bash
   ./lafa-d71b-send -log-only -log d85-phone.log
   ```
3. 日志支持**无限容量持续输出**（Core 0 内置 16 MB 环形缓冲，按 `Ctrl+C` 停止）。
4. **快充功率日志回放**：拔掉电脑插公版 PPS/UFCS 快充头充电 10–20 秒，再插回电脑运行上述命令，内核会自动回放刚才那次快充的实时电压、电流、瓦数与温度曲线。

---

## 五、日常使用说明

- **双卡流量切换**：下拉控制中心（QS）长按蜂窝数据图标，可直接在双卡之间切换数据卡。
- **快充**：插上公版 USB-PD PPS（如酷态科等，最高 ~45W）或公版 UFCS 充电器（~40W）会自动握手开启直充旁路，满血温度阈值 `<45°C`，`45°C/48°C` 分级降流，`50°C` 安全退回主降压（底层保留 SOCCP 硬件 JEITA 保护）。
- **视频播放**：B 站与抖音均已默认启用零拷贝渲染 / FFmpeg 软解 / HDR→SDR 色调映射，无需修改或重签 IPA。
- **文字偶发错乱**：若个别页面偶发部分文字渲染错乱，切换一下页面或返回重进即可恢复。
