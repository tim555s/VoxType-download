# VoxType 打包流程（Cython 加密＋自包含版）：
# 0) Cython 將 pcinput/*.py 編成 build\pyd\pcinput\*.pyd（出貨冇 .py/.pyc）
# 1) PyInstaller onedir（spec 將 .pyd 放入 _internal\pcinput）
# 2) 複製模型
# 3) dist exe smoke（6 秒）＋外連檢查＋【自包含閘】：所有非 Windows 內置 DLL
#    （包括 msvcp140/vcruntime）必須由包目錄加載 → 保證喺完全冇裝嘢嘅
#    全新 Win10/11 機解压即用
# 4) zip ＋大小閘（≤450MB）
# 5) 成品部署去 F:\VoxType（exe ＋ _internal ＋ zip）
# 用法：powershell -File build.ps1
param([switch]$SkipBuild)
$ErrorActionPreference = "Stop"
$ROOT = Split-Path -Parent $PSScriptRoot
$DEPLOY = "F:\VoxType"
Set-Location $ROOT

if (-not $SkipBuild) {
    "== 0. Cython 編譯（防解編譯）=="
    Remove-Item -Recurse -Force "build\pyd" -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force "build\temp.*" -ErrorAction SilentlyContinue
    & .venv\Scripts\python.exe packaging\cython_ext.py build_ext -b build\pyd
    if ($LASTEXITCODE -ne 0) { throw "Cython 失敗" }
    $n = (Get-ChildItem "build\pyd\pcinput" -Filter *.pyd).Count
    "pyd 數量: $n"
    if ($n -lt 15) { throw "pyd 少咗（期望 >=15 個 pcinput 模組）" }

    "== 1. PyInstaller =="
    & .venv\Scripts\pyinstaller.exe --noconfirm --distpath dist --workpath build\work packaging\pcinput.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失敗" }

    # 出貨驗證：pcinput 模組唔可以有 .py/.pyc 洩落 dist（只查 _internal\pcinput）
    $leak = @(Get-ChildItem -Recurse "dist\VoxType\_internal\pcinput" -Include *.py, *.pyc -ErrorAction SilentlyContinue)
    if ($leak.Count -ne 0) { throw "source 洩露: $($leak[0].FullName)" }
    "pcinput source 洩露檢查: 0 ✓"

    "== 2. 複製模型（唔包 test_wavs）=="
    New-Item -ItemType Directory -Force "dist\VoxType\_internal\models" | Out-Null
    Copy-Item -Force models\silero_vad.onnx "dist\VoxType\_internal\models\"
    Copy-Item -Force models\gtcrn_simple.onnx "dist\VoxType\_internal\models\"
    Copy-Item -Force "models\3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx" "dist\VoxType\_internal\models\"
    Copy-Item -Recurse -Force "models\sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17" "dist\VoxType\_internal\models\"
    $mdl = (Get-ChildItem -Recurse "dist\VoxType\_internal\models" | Measure-Object Length -Sum).Sum
    "models bytes: $mdl"
}

# ——瘦身（用戶 12:24「盡量縮細」）：opencc 嘅靜態庫＋CLI exe 係 build 用途，
#    行 opencc_clib.pyd＋opencc.dll＋.ocd2 字典就夠，唔需要出貨（~7.6MB）
Get-ChildItem "dist\VoxType\_internal\opencc" -Recurse -File -Include *.lib,*.a,*.exp,
    opencc.exe,opencc_dict.exe,opencc_phrase_extract.exe | Remove-Item -Force

"== 3. dist exe smoke（6 秒自動收工）＋自包含閘 =="
$exe = "dist\VoxType\VoxType.exe"
$log = Join-Path $env:APPDATA "VoxType\VoxType.log"
$env:PCINPUT_SMOKE_SECONDS = "6"
$p = Start-Process -FilePath $exe -ArgumentList @("--smoke", "6") -PassThru
$conns = @()
$mods = @()
$deadline = (Get-Date).AddSeconds(90)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 1500
    if ($p.HasExited) { break }
    try {
        $conns += @(Get-NetTCPConnection -OwningProcess $p.Id -ErrorAction SilentlyContinue |
            Where-Object { $_.State -ne "Listen" -and $_.RemoteAddress -notmatch "^(127\.|::1|\[?::1)?$" -and $_.RemoteAddress -ne "0.0.0.0" })
    } catch {}
    if ($true) {
        # 啟動早期 ModuleFileName 會返空字串；每輪都收，攞最終完整嗰份
        try { $m = @(Get-Process -Id $p.Id -Module -ErrorAction Stop | ForEach-Object { $_.ModuleFileName } | Where-Object { $_ }); if ($m.Count -ge 1) { $mods = $m } } catch {}
    }
}
if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue; throw "dist smoke 超時未收工" }
$code = $p.ExitCode
"exit code: $code"
if ($code -ne 0) { throw "dist smoke 失敗 exit=$code" }
if ($conns.Count -ne 0) { throw "期間發現外出連線: $($conns | ConvertTo-Json -Compress)" }
"外出連線樣本: 0 ✓"
$lines = Get-Content $log -Encoding UTF8
$tail = ($lines | Select-Object -Last 40) -join "`n"
if ($tail -notmatch "app 啟動" -or $tail -notmatch "VoxType 收工") { throw "日誌唔完整：$tail" }
"日誌有始有終 ✓"

# ——自包含閘：喺完全冇裝嘢嘅機得 C:\Windows 內置嘢先至可以用——
$pkg = (Resolve-Path "dist\VoxType").Path
if ($mods.Count -ge 30) {
    $bad = @($mods | Where-Object { $_ -notmatch [regex]::Escape($pkg) -and $_ -notmatch "^C:\\Windows\\" })
    if ($bad.Count -ne 0) { throw "非系統非包內 DLL: $($bad -join '; ')" }
    # VC runtime（msvcp140/vcruntime140）喺 dev 機可能裝咗去 System32；office 全新機
    # 冇 → 必須由包內加載先算自包含
    $vc = @($mods | Where-Object { $_ -match "(?i)msvcp140|vcruntime140" })
    $vcOut = @($vc | Where-Object { $_ -notmatch [regex]::Escape($pkg) })
    if ($vcOut.Count -ne 0) { throw "VC runtime 靠系統裝緊（全新機用唔到）: $($vcOut -join '; ')" }
    "DLL 自包含閘（動態）✓（模組 $($mods.Count) 個；VC runtime 嚟自包內：$($vc.Count) 個）"
} else {
    # 沙箱/權限攔住模組列舉 → 退回靜態檢查：run-time DLL 必須全部喺包內
    $need = @("_internal\python312.dll", "_internal\base_library.zip")
    $miss = @($need | Where-Object { -not (Test-Path "dist\VoxType\$_") })
    if ($miss.Count -ne 0) { throw "包內缺關鍵 run-time: $($miss -join '; ')" }
    $vcFiles = @(Get-ChildItem "dist\VoxType\_internal" -Filter "*.dll" |
        Where-Object { $_.Name -match "(?i)^msvcp140|^vcruntime140" })
    if ($vcFiles.Count -lt 3) { throw "包內 VC runtime 不足（$($vcFiles.Count) 個）" }
    "DLL 自包含閘（靜態 fallback）✓：python312/base_library/VC runtime 全喺包內"
}

"== 4. zip ＋大小閘 =="
$zip = "dist\VoxType-0.1.0-win64.zip"
Remove-Item $zip -ErrorAction SilentlyContinue
Compress-Archive -Path "dist\VoxType" -DestinationPath $zip -CompressionLevel Optimal
$mb = [math]::Round((Get-Item $zip).Length / 1MB, 1)
"zip: $zip = $mb MB"
if ($mb -gt 450) { throw "zip $mb MB 超過 450MB 上限" }
"全部閘通過 ✓"

# 清走 PyInstaller 中間半成品
Remove-Item -Recurse -Force "build\work" -ErrorAction SilentlyContinue

# ——用戶裁決：成品部署去 F:\VoxType（加密版；根目錄唔留舊成品）——
if (Test-Path "$ROOT\VoxType.exe") { Remove-Item -Force "$ROOT\VoxType.exe" }
if (Test-Path "$ROOT\_internal") { Remove-Item -Recurse -Force "$ROOT\_internal" }
Remove-Item -Force "$ROOT\pcinput.exe" -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $DEPLOY | Out-Null
Copy-Item -Force "dist\VoxType\VoxType.exe" "$DEPLOY\VoxType.exe"
if (Test-Path "$DEPLOY\_internal") { Remove-Item -Recurse -Force "$DEPLOY\_internal" }
Copy-Item -Recurse -Force "dist\VoxType\_internal" "$DEPLOY\_internal"
Copy-Item -Force $zip "$DEPLOY\" -ErrorAction SilentlyContinue
Remove-Item -Force "dist\pcinput-0.1.0-win64.zip" -ErrorAction SilentlyContinue

""
"================================================"
" 加密成品（Cython .pyd，冇 source）："
"   本機行：F:\VoxType\VoxType.exe"
"   搬去其他完全冇裝嘢嘅機：解压 F:\VoxType\*zip，"
"   行解压出嚟嘅 VoxType\VoxType.exe"
"================================================"
