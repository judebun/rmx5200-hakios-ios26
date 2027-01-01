@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion

REM GT8 Pro (RMX5200 / RE6030L1) Windows DSU installer for iOS 26.6.2 (23G90) d81-ios26-system.apfs
REM Usage:
REM   gt8-install-dsu.bat [d81-ios26-system.apfs] [64|128]
REM   gt8-install-dsu.bat --finish
REM Undo at any time from Android: adb shell su -c "gsi_tool wipe"

set "TMP_PHONE=/data/local/tmp/gt8-ios26-system.img"

if /I "%~1"=="--finish" goto :do_finish

set "IMG=%~1"
if "%IMG%"=="" set "IMG=d81-ios26-system.apfs"
set "GB=%~2"
if "%GB%"=="" set "GB=64"

if not "%GB%"=="64" if not "%GB%"=="128" (
    echo [ERROR] 建议容量仅允许 64 或 128 ^(GB^)，收到 "%GB%"
    pause
    exit /b 1
)

if not exist "%IMG%" (
    echo [ERROR] 找不到镜像文件: "%IMG%"
    echo 用法: gt8-install-dsu.bat d81-ios26-system.apfs 64
    echo 也可直接把 d81-ios26-system.apfs 拖到本 bat 上运行。
    pause
    exit /b 1
)

where adb >nul 2>&1 || (
    echo [ERROR] 未找到 adb，请先安装 Android Platform Tools 并加入 PATH
    pause
    exit /b 1
)

for /f %%S in ('adb get-state 2^>nul') do set "ADB_STATE=%%S"
if not "!ADB_STATE!"=="device" (
    echo [ERROR] 未检测到处于 Android/ADB 状态的手机，请开启 USB 调试并授权
    pause
    exit /b 1
)

for /f %%D in ('adb shell getprop ro.product.device') do set "DEV=%%D"
for /f %%M in ('adb shell getprop ro.product.model') do set "MOD=%%M"
if not "!DEV!"=="RE6030L1" (
    echo [ERROR] 仅限 realme GT8 Pro ^(RMX5200/RE6030L1^)，当前为 !MOD!/!DEV!
    pause
    exit /b 1
)
if not "!MOD!"=="RMX5200" (
    echo [ERROR] 仅限 realme GT8 Pro ^(RMX5200/RE6030L1^)，当前为 !MOD!/!DEV!
    pause
    exit /b 1
)

for /f %%U in ('adb shell su -c "id -u" 2^>nul') do set "UID=%%U"
if not "!UID!"=="0" (
    echo [ERROR] ADB Shell 无 root 权限，请在 KernelSU/Magisk 中授予 Shell root
    pause
    exit /b 1
)

for /f %%G in ('adb shell su -c "gsi_tool status" 2^>nul') do set "GSI_ST=%%G"
if "!GSI_ST!"=="installed" (
    echo [ERROR] 手机已存在 DSU。如需重装请先执行: adb shell su -c "gsi_tool wipe"
    pause
    exit /b 1
)

echo [1/4] 校验本地镜像大小与 SHA256...
for /f "usebackq tokens=1,2" %%A in (`powershell -NoProfile -Command "$f=Get-Item -LiteralPath '%IMG%'; $h=(Get-FileHash -Algorithm SHA256 -LiteralPath '%IMG%').Hash.ToLower(); Write-Output ($f.Length.ToString() + ' ' + $h)"`) do (
    set "ISZ=%%A"
    set "WANT_SHA=%%B"
)
if "%ISZ%"=="" (
    echo [ERROR] 读取本地镜像信息失败
    pause
    exit /b 1
)
echo       镜像大小: %ISZ% 字节, SHA256: %WANT_SHA%

set "GOT_SHA="
for /f %%H in ('adb shell su -c "[ -f %TMP_PHONE% ] && sha256sum %TMP_PHONE% | cut -c1-64 || true"') do set "GOT_SHA=%%H"
if /I "!GOT_SHA!"=="%WANT_SHA%" (
    echo [2/4] 手机端已有完整镜像且 SHA256 一致，跳过推送。
) else (
    echo [2/4] 正在按 1 GB 分片推送镜像到手机（规避 adb push 4GB 限制）...
    adb shell su -c "rm -f %TMP_PHONE% %TMP_PHONE%.part"
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
      "$src='%IMG%'; $chunkBytes=1024MB; $tmp=Join-Path $env:TEMP 'gt8-dsu-part.bin';" ^
      "$fs=[IO.File]::OpenRead($src); $buf=New-Object byte[] 4MB; $total=$fs.Length; $idx=0; $chunks=[math]::Ceiling($total/$chunkBytes);" ^
      "try { while($fs.Position -lt $total){ $idx++; Write-Host ('      推送分片 ' + $idx + '/' + $chunks + '...');" ^
      "  $out=[IO.File]::Create($tmp); $rem=[math]::Min($chunkBytes, $total - $fs.Position);" ^
      "  try { while($rem -gt 0){ $n=$fs.Read($buf,0,[math]::Min($buf.Length,$rem)); if($n -le 0){break}; $out.Write($buf,0,$n); $rem-=$n } } finally { $out.Close() }" ^
      "  & adb push $tmp '%TMP_PHONE%.part'; if($LASTEXITCODE -ne 0){ throw 'adb push failed' }" ^
      "  & adb shell su -c 'cat %TMP_PHONE%.part >> %TMP_PHONE% && rm -f %TMP_PHONE%.part'; if($LASTEXITCODE -ne 0){ throw 'append failed' }" ^
      "} } finally { $fs.Close(); if(Test-Path $tmp){ Remove-Item -Force $tmp } }"
    if errorlevel 1 (
        echo [ERROR] 分片推送失败
        pause
        exit /b 1
    )
    set "GOT_SHA="
    for /f %%H in ('adb shell su -c "sha256sum %TMP_PHONE% | cut -c1-64"') do set "GOT_SHA=%%H"
    if /I not "!GOT_SHA!"=="%WANT_SHA%" (
        adb shell su -c "rm -f %TMP_PHONE%" >nul 2>&1
        echo [ERROR] 手机端 SHA256 校验失败 ^(!GOT_SHA! != %WANT_SHA%^)，已清理临时文件
        pause
        exit /b 1
    )
    echo       SHA256 校验一致!
)

for /f "usebackq" %%Z in (`powershell -NoProfile -Command "[int64]%GB% * 1000000000"`) do set "SIZE=%%Z"
for /f "usebackq" %%P in (`powershell -NoProfile -Command "[int64]%GB% * 1000000000 - [int64]%ISZ%"`) do set "PAD=%%P"

echo [3/4] 正在创建 %GB% GB DSU（写入镜像与清零持久化数据区，耗时约 2~5 分钟，请勿拔线）...
adb shell su -c "{ cat %TMP_PHONE%; head -c %PAD% /dev/zero; } | gsi_tool install --gsi-size %SIZE% --userdata-size 1073741824 --install-dir /data/gsi/dsu/dsu"

:do_finish
echo [4/4] 检查 DSU 状态并禁用（使原厂 Android 保持默认启动）...
set /a TRIES=0
:wait_loop
set /a TRIES+=1
if !TRIES! GTR 60 (
    echo [ERROR] 等待手机返回 Android 超时，回到桌面并连接 ADB 后执行: gt8-install-dsu.bat --finish
    pause
    exit /b 1
)
set "ST="
for /f %%S in ('adb get-state 2^>nul') do set "ST=%%S"
if not "!ST!"=="device" (
    timeout /t 5 /nobreak >nul
    goto :wait_loop
)
set "BC="
for /f %%B in ('adb shell su -c "getprop sys.boot_completed" 2^>nul') do set "BC=%%B"
if not "!BC!"=="1" (
    timeout /t 5 /nobreak >nul
    goto :wait_loop
)

set "GSI_ST="
for /f %%G in ('adb shell su -c "gsi_tool status" 2^>nul') do set "GSI_ST=%%G"
if not "!GSI_ST!"=="installed" (
    adb shell su -c "rm -f %TMP_PHONE%" >nul 2>&1
    echo [ERROR] DSU 未安装成功 ^(gsi_tool status: !GSI_ST!^)，可执行 adb shell su -c "gsi_tool wipe" 清理后重试
    pause
    exit /b 1
)

adb shell su -c "gsi_tool disable"
adb shell su -c "gsi_tool status"
adb shell su -c "rm -f %TMP_PHONE%" >nul 2>&1

echo.
echo ====================================================================
echo  完成！%GB% GB DSU 已安装并禁用，原厂 Android 正常启动不受影响。
echo  现在重启至 fastboot 后执行: fastboot boot lafa-d85.img
echo  如需随时撤销并回收空间: adb shell su -c "gsi_tool wipe"
echo ====================================================================
pause
exit /b 0
