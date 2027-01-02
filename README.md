# rmx5200-hakios-ios26 (realme GT8 Pro / SM8850)

在 **realme GT8 Pro（真我 GT8 Pro，型号 `RMX5200`，代号 `lafa`，骁龙 8 Elite Gen 5 / SM8850）** 上运行原生 **iOS 26.6.2 (`23G90`, `arm64e`, `iPhone16,1` / `D83AP`)** 的实验性移植项目。

本项目结合 **UniXNU** 引导/平台生态与 **HakiOS (`ios-hyper`)** `xnu-12377` 内核及用户态适配层，采用 **UFS 4.1 + Android DSU 独立持久化分区** 方案，**不破坏原厂 Android 系统与用户数据分区**，支持完全脱离电脑独立启动。

> [!CAUTION]
> **风险与合规声明（必读）**
> 1. **仅使用 `fastboot boot` 临时引导**：请勿随意 `fastboot flash`、擦除或修改底层关键分区（如 `modem`、`persist`、`fsg`、`sbl`、`xbl` 等），操作前务必做好完整备份。
> 2. **不包含任何专有/受版权保护文件**：本仓库仅提供开源代码、驱动补丁、构建脚本与文档，**不分发任何 Apple IPSW 系统镜像、dyld 缓存、FairPlay 资产或高通/OEM 闭源签名固件**，用户需自行从合法渠道准备本地固件与 IPSW。

---

## 一、双系统架构

- **原厂 Android**：保留完整原厂分区与数据，重启即可回到 Android。
- **iOS 26.6.2 (`23G90`)**：运行于 Android DSU 动态分区上的持久化 APFS 卷，通过 `fastboot boot` 临时引导进入（支持脱机独立启动，也可随时插 USB 抓取实时内核日志）。

---

## 二、核心技术突破（截至 D85 r33）

1. **UFS 4.1 + Android DSU 独立启动**：冷启动高通 SM8850 UFS 4.1（SMMU CB2 1:1 映射），自动扫描 GPT（LUN 0/4/5）与 `lp_metadata` 挂载持久化 APFS 根卷与 `/private/var`，完全脱离 PC 传镜像；自动检测 A/B 激活槽位并只读载入每台手机自己的 LUN 5 EFS（`modemst1/modemst2/fsc/fsg`）。
2. **真 5G NR / 4G LTE 双卡双待**：SM8850 MPSS 基带、IPA 数据通路、状态栏双卡信号与 5G 图标、短信/通话框架，以及控制中心（QS）双卡流量卡实时切换。
3. **120Hz 硬件直出 + 多图层高速合成**：BOE AE084 面板（1179×2556 @ 460 ppi）支持 DPU 硬件直出 `fb_direct`（最高 120Hz）；针对视频/画中画等多图层场景启用 `fb_double=1` 可缓存内存 4 核高速合成，配合 `HakiosMetal` (`metal2vulkan` + Mesa Turnip) 驱动 GPU 渲染。
4. **全系统视频播放与 HDR→SDR 适配**：接入 HakiOS FFmpeg 视频解码层（`libhakios-videodec.dylib`，支持 H.264 / HEVC 8-bit & 10-bit）；实现 B 站零拷贝 `IJKSampleBufferWrapView` 直出、抖音 8/10-bit 流畅播放及 EDR→SDR 色调映射（修复 10-bit HDR 过曝）。
5. **真双电芯电量计 + 公版 PPS/UFCS 直充快充**：打通 SM8850 SOCCP `PMIC_RTR_SOCCP_APPS` GLINK 通道，直读 TI `sn28z729` 双电芯电量计，支持公版 USB-PD PPS（最高 ~45W，高电量实测酷态科 10U 35W+）、公版 UFCS（~40W）与 Fixed PD 9V，具备平滑滞回恒压降流与 45°C / 48°C / 50°C 安全温控。
6. **WCN7850 Wi-Fi 稳连 + 蓝牙与双扬声器**：修复 Wi-Fi 断连重连 DMA/IOVA 复用泄漏与 60s 误断连并补全状态栏信号格；打通 WCN 蓝牙 UART 与双 NXP TFA9865 外放。
7. **Apple ID / App Store 与 7 核 WALT 调度**：支持 Apple ID 登录与应用安装；7 核 SMP 接入 Android 风格 WALT 调度与触控升频（537/768 MHz 空闲下限）。
8. **无限容量实时 USB 调试日志**：解除原 `loader_log` 1.25 MB 上限，Core 0 改为 16 MB 环形缓冲单调流式输出。

---

## 三、硬件适配状态矩阵（D85 r33）

| 模块 | 状态 | 说明 |
| --- | --- | --- |
| 独立引导与 UFS 4.1 | ✅ 正常 | UFS 4.1 + DSU 持久化 `/private/var`，脱机启动 |
| CPU / 7 核 SMP | ✅ 正常 | Android WALT 风格调度 + 触控升频 |
| 显示与触控 | ✅ 正常 | 1179×2556 (`460 ppi`)，120Hz `fb_direct` + `fb_double=1`，Synaptics S3910 触控与物理按键/截图 |
| GPU (`HakiosMetal`) | ✅ 基本正常 | `metal2vulkan` + Mesa Turnip，偶发部分文字渲染错乱（切页恢复） |
| Wi-Fi (WCN7850) | ✅ 正常 | 连接、重连、60s 稳连、状态栏信号格 |
| 蜂窝与双卡 | ✅ 正常 | **5G NR / 4G LTE** 数据、双卡信号、控制中心切换流量卡、短信与通话框架 |
| 蓝牙与外放 | ✅ 正常 | 蓝牙开关/连接/播放正常，双 NXP TFA9865 外放正常 |
| 视频播放 | ✅ 正常 | B 站、抖音、Safari/相册 H.264 & HEVC 8/10-bit 流畅播放（CPU 软解） |
| 电量计与快充 | ✅ 正常 | TI `sn28z729` 真电量 + 公版 PPS (~45W) / UFCS (~40W) / PD 9V + 平滑降流与温控 |
| USB 实时日志 | ✅ 正常 | 无限容量流式输出 |
| 相机 | ❌ 未适配 | 前后置摄像头与 ISP 暂不可用 |

---

## 四、已知问题（Known Issues）

1. **相机不可用**：前后置摄像头及高通 ISP 尚未适配，无法拍照和录像。
2. **文字偶发渲染错乱**：界面偶发部分文字乱码/花字（GPU 渲染/字形图集同步问题），切换页面后恢复正常。
3. **视频解码为 CPU 软解**：当前由 FFmpeg (`libhakios-videodec.dylib`) 软解 H.264/HEVC，尚未适配 SM8850 高通 Iris 硬件 VPU；暂不支持 AV1/VP9 硬解（已自动回落到 H.264/HEVC）。
4. **私有快充协议不支持**：支持公版 PPS / 公版 UFCS / Fixed PD，不支持真我私有 SuperVOOC 与魔改 UFCS。
5. **蓝牙编解码受限**：仅支持基础 SBC/AAC，不支持 LHDC/LDAC，部分场景音质一般。
6. **其他未适配硬件**：指纹/面容传感器、NFC、独立 GPS、深度休眠待机功耗优化。

---

## 五、构建与使用指南

完整的环境准备、构建步骤、临时引导方法、USB 实时日志抓取与日常使用说明请见：👉 **[USAGE.md](USAGE.md)**

---

## 六、致谢（Credits）

- [UniXNU](https://github.com/UniXNU/UniXNU) 及其各设备社区仓库（`UniXNU-uke`、`UniXNU-sheng`、`UniXNU-fairlady` 等）
- HakiOS (`ios-hyper`) 与 [nx789j-hakios-ios26](https://github.com/GIT-LINCC/nx789j-hakios-ios26)
- Mesa Turnip / `metal2vulkan` / FFmpeg
