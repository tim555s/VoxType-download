# pcinput 設計文件：Siri 式離線語音輸入助手（Windows）

日期：2026-12-03　｜　狀態：待用家批准
工作目錄：`F:\pcinput`　｜　暫名：**pcinput**（產品名未定，出貨前可改）

---

## 1. 意向同點解

用家喺任何 Windows 程式（Word、WeChat、瀏覽器、Outlook…）撳入文字輸入位嗰陣，畫面彈出一個似 iPhone Siri 嘅流體發光圓球介面；用家直接講嘢（廣東話），程式將講出嘅嘢變做**繁體中文**文字，自動寫入嗰個輸入位。全程**離線**（目標機冇網路）、唔使裝嘢、唔使管理員權限，交付係一個 **EXE**（連模型資料夾同行）。

點解：目標機冇網路，雲端語音辨識（Azure/Google）全部用唔到；Windows 內置語音又唔支援廣東話。所以要一個本地、識廣東話、喺文書機（i5／8GB／冇 GPU）都跑到嘅方案。

## 2. 目標／非目標／反目標

**目標**
- G1：撳入可編輯文字位 → 圓球介面出現 → 自動聽 → 講完一句 → 將繁體文字寫入輸入位。延遲有兩個口径（都要量）：
  - **T1**＝VAD 判定句完嗰一刻 → 輸入位出現第一個字：**≤ 0.8 秒**；
  - **T2**＝聲學句尾（最後一個可聽到嘅音）→ 出現第一個字：**≤ 1.5 秒**（end-silence 0.6s + 辨識 ≤0.5s + 寫入 ≤0.05s + 餘量）。
  - implementer 可以做「半提前辨識」優化（trailing silence 0.3s 已提前將段送 ASR，句尾確認先寫入）去壓 T2，非必須。
- G2：完全離線：執行期間零網路請求（验收要有證據）。
- G3：輸出廣東話書面語（聽到的字句，簡轉繁）；另設「基本書面語轉換」模式（粵→普辭典規則），介面可切換。
- G4：交付 PyInstaller 打包嘅便攜 EXE，解壓即用。
- G5：介面觀感似 Siri：idle／聆聽／辨識中／完成 各有動畫（視覺參考：AE 教學片 BV1cR4y1p7JV 嘅全狀態循環）。

**非目標（v1 唔做）**
- 唔做逐字 partial 即時顯示（SenseVoice 係整句辨識，一句講完先出字）。
- 唔做 LLM 改寫成標準書面語（離線冇 LLM）；「基本轉換」只係辭典規則，best-effort。
- 唔做真·輸入法（唔入 IME 候選框、唔接管鍵盤），係「語音輸入助手」。
- 唔支援普通話以外嘢求：普通話照用同一模型都得，但验收以廣東話為準。
- 唔支援 Win7/8。

**反目標（做到但呢啲發生即當失敗）**
- 搶走用家滑鼠／鍵盤（除咗寫入文字嗰一刻）。
- 喺唔係輸入位嘅地方（按鈕、列表、桌面）彈出。
- 靜默上傳任何資料（隱私）。
- 要求安裝程式或管理員權限。

## 3. 約束

- 目標機：近幾年文書機（i5 以上、RAM ≥ 8GB、冇 GPU）；**Windows 10 都有**（唔可以假設 WebView2 一定喺）。
- 目標機冇網路 → 模型必須跟 package 行；模型下載只喺開發機做。
- 交付 package 總大小 ≤ ~450MB（zip）。
- 運行 RAM（working set）≤ 1.5GB；等待（idle 聆聽）時 CPU ≤ 3%。
- 客戶可見字句：繁體＋書面語（跟用家慣例）；程式碼註解／開發文件：繁體廣東話。

## 4. 方案（考慮過乜、點解揀 A）

| 方案 | 質素（廣東話） | 離線 | 冇 GPU 速度 | 大細 | 結論 |
|---|---|---|---|---|---|
| **A. SenseVoiceSmall int8（sherpa-onnx）+ Silero VAD** | 官方列明支援 `yue`，實測待验收 | ✓ | CPU 數百毫秒/句 | 模型 ~250MB | **揀咗** |
| B. Whisper large-v3（faster-whisper） | 最好 | ✓ | CPU 一句 10–30 秒，唔可用 | 1.5GB | 唔出货，留做內部質素對照 |
| C. Whisper small/medium int8 | 一般～差 | ✓ | 揀到但錯字多 | 0.5–1.5GB | 淘汰 |
| Windows 內置語音 | 無廣東話 | ✓ | — | 0 | 淘汰 |

**代價（用家已接受）**：一句講完先出字（唔係逐字）；輸出要簡轉繁；「書面語模式」係辭典規則、會錯。

介面層（揀咗）：**pywebview + Edge WebView2** 透明浮層畫 WebGL 流體圓球。
- 權衡：WebView2 喺 Win11 內置、Win10（有更新／有 Office）通常都有，但唔保證；PySide6 無外部依賴但 package +~150MB 又要自掳 shader 圓球；tkinter 最細但做唔出 Siri 質感。
- 我嘅決定：用 pywebview；啟動時檢測 WebView2 runtime，缺就彈一個原生繁體提示（講明要裝 WebView2，package 附 `WebView2Setup.exe` bootstrapper 備用）。如果用家目標機係完全冇網又冇 WebView2 嘅 Win10 舊機，先轉 PySide6 路線（見 §9 地雷）。

## 5. 使用者睇到嘅嘢（狀態機）

```
（睇唔到任何嘢）
   │  鼠標撳入任何可編輯文字位（UIA 偵測到 edit 獲得焦點）
   ▼
〔圓球出現〕喺螢幕右下角，idle：細球慢慢呼吸
   │  Silero VAD 偵測到你開始講嘢（自動，唔使撳）
   ▼
〔聆聽〕圓球變大、彩色波浪跟音量起伏
   │  停嘴 ≥0.6 秒（end-silence，可調）→ 一句完
   ▼
〔辨識〕球收細旋轉（通常 0.2–0.5 秒）
   │  出結果
   ▼
〔寫入〕文字即時打字進輸入位；圓球下面顯示同一句 caption 約 1.5 秒
   │
   └─► 返到〔聆聽〕：你可以繼續講第二句，逐句 append
焦点離開輸入位 → 圓球 fade 消失
```

- 圓球視窗**唔會搶 focus**（WS_EX_NOACTIVATE + 點擊穿透），所以打字位置永遠唔會比圓球郁走。
- 控制唔靠撳圓球（佢點擊穿透），靠：系統匣選單（啟動/暫停監聽、切換書面語模式、開機自啟、離開）＋全域熱鍵（預設 `Ctrl+Shift+Space` 暫停/恢復監聽）。全部可改設定。
- **唔搶 Esc**（我嘅決定，2026-12-03）：Excel 取消編輯、瀏覽器收 autocomplete、對話框 cancel 成日用 Esc，做全域鉤子會踩反目標「唔搶鍵盤」。圓球收起只靠 focus 離開或熱鍵。
- **寫入前嘅 race（我嘅決定）**：辨識完成嗰一刻如果 focus 已離開輸入位 → 唔亂寫：結果顯示喺圓球 caption 5 秒＋寫入 log，然後丟棄（唔好估半個位置塞入去）。
- **逐句 append 規則（我嘅決定）**：句同句之間唔插入额外空格/換行，靠模型自帶標點；若上一句尾部冇標點先補半形空格；英文詞原樣保留；標點由 SenseVoice 輸出決定（實測先知強弱）。
- 系統托盤圖示＋設定存 `%APPDATA%\pcinput\settings.json`。
- **圓球位置（我嘅決定）**：坐喺「焦点視窗所屬螢幕」（`MonitorFromWindow`）嘅工作區右下角——即係 taskbar 上面、唔蓋系統匣；per-monitor DPI 縮放；設定檔可改（四角／自訂座標）。多屏唔郁腦筋：邊個螢幕有人打字，球就喺嗰邊出。

## 6. 架構

```
FocusSentinel（user32 SetWinEventHook EVENT_OBJECT_FOCUS，out-of-context）
   └─ comtypes → UIA GetFocusedElement → ControlType ∈ {Edit, Document, ComboBox 子項, Spinner}
      → 非本程序視窗 → 話「輸入位 focus 咗」／「focus 咗離開」
Audion（sounddevice，16kHz mono，PortAudio 內置喺 wheel）
   └─ 512 樣本/chunk → Silero VAD（sherpa-onnx 內置 silero_vad.onnx）
      → 句段（speech start … trailing silence ≥0.7s → utterance 結束）
Transcriber（可插後端介面；出货 = SenseVoiceSmall int8 ONNX，language='yue'→auto 均可試，use_itn=True；對照 = faster-whisper large-v3，只喺開發機）
Postprocess（opencc `s2hk` 簡→港式繁體；可選 yue2sch 辭典規則層，最長匹配，預設 off）
Injector（寫入文字：UIA 確認 focus 仲喺目標 → 剪貼板備份 → SendInput Ctrl+V → 還原剪貼板；
          fallback：SendInput Unicode（VK_PACKET）逐字；兩路都要避開 IME 干預）
OrbUI（pywebview 透明、無框、topmost、toolwindow 視窗 + WebGL/Canvas 圓球；
       Python 經 js bridge 推 state：idle/listening/recognizing/writing/done + 音量 level）
Tray（pystray）＋ Settings（JSON）＋ Single-instance mutex
```

程序入口：`pcinput.pyw`（無 console），PyInstaller **onedir** 砌成 `pcinput.exe`。

## 7. 打包同交付

- PyInstaller onedir（唔使 onefile：onnxruntime 解壓慢、模型本来就行外）；`dist\pcinput\pcinput.exe` + `models\`（`sensevoice.int8.onnx`、`silero_vad.onnx`、tokens 等）+ `web\`（圓球 HTML/JS）+ `LICENSES\`。
- 模型來源（開發機落機）：sherpa-onnx GitHub releases `asr-models`：`sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17`（用 int8 檔）；silero VAD onnx 同 repo。ModelScope `iic/SenseVoiceSmall`（Apache-2.0 授權，ModelScope 頁確認）。
- **授權（已核實）**：Silero VAD 係 **MIT**（README 明言 permissive、可商用）；SenseVoice Apache-2.0；sherpa-onnx、OpenCC Apache-2.0；pywebview MIT；PyInstaller GPL2＋interpreter 例外（打包闭源 app OK）。全部可商用出貨，唔使 VAD 備胎。
- 交付 zip ≤ 450MB：`pcinput\` 解壓即用，双击 `pcinput.exe` 就郁，唔使安裝。
- 打包閘：CI 式 script 一次過 build → 起 EXE → healthcheck（見 §8）。

## 8. 验收（要附前後數字）

喺開發機（呢部 5070 Ti，但 **強制 CPU** 跑以貼近目標機）量：
1. **端到端延遲**：用「檔案注入模式」（設定指定 WAV 直接入 pipeline，唔使虛擬音頻裝置）播廣東話 WAV → 輸入位出現第一個字。量兩個口径：**T1（VAD 句尾判定→首字）≤0.8s；T2（聲學句尾→首字）≤1.5s**。15 段取中位數，記錄實際毫秒。
2. **離線證據**：執行期間拔網／防火牆 block，程式照常運作；記錄程式連線清單（should be 0）。
3. **模型載入**：由雙擊 EXE 到圓球可用 ≤ 3 秒。
4. **資源**：等待 CPU ≤ 3%、運行 RAM ≤ 1.5GB（工作管理員／psutil 截圖數字）。
5. **質素 gate**：語料 = 我哋自錄 **15 段廣東話句**（含中英夾雜、數字、粵語正字句），人手標注做 reference，語料同標注入 repo。計分 = CER script（字級編輯距離），規則：標點差異唔計錯；數字用 ITN（出「2026」當啱）；英文詞保留原文、要吻合；粵語正字（嘅、佢、哋、俾、畀）錯當錯；空格唔計。**CER ≤ 15% 先過閘**；唔過嘅出口見 §12（待用家定）。
6. **唔彈出**：撳按鈕／列表／桌面唔會彈圓球（人工測試 5 個程式）。
6b. **模擬慢機**：如果借唔到目標機，喺開發機用 CPU 親和力（限 4 核／8 線）＋低優先級模擬文書機，數字照樣記錄並標明「模擬」。
7. **寫入正確**：Word、記事本、WeChat 桌面版、瀏覽器 textarea 四個基本目標都寫到啱位；剪貼板還原。（用家常用程式清單待補，見 §12）
8. **兩隻模式**：「保留原句」出廣東話書面語繁體；「書面語」出基本轉換版（人工對照表）。
9. **收音裝置**：預設用系統預設錄音裝置；系統匣有裝置選擇器＋設定檔記低揀咗邊個；冇任何 mic 時要有可見提示（唔准靜默）。測試時用檔案注入模式，唔裝虛擬音頻裝置（避免同「唔使裝嘢」衝突）。
10. **日誌與診斷**：`%APPDATA%\pcinput\logs\` rolling log（1MB×5）＋崩潰 dump（faulthandler）；EXE 帶版本碼，log 首行寫版本／OS／裝置。離線機出事，用家夾 log 過嚀就夠。

## 9. 已知地雷

- **Win32 focus**：Electron/Chromium 嘅 contenteditable 都報 Edit，冇事；但个别自掳控件（遊戲、舊 Delphi 程式）報唔到 → 有全域熱鍵強制監聽做後路（手動模式）。
- **自己嘅視窗**：pywebview 視窗預設會搶 focus；一定要 set `WS_EX_NOACTIVATE|WS_EX_TRANSPARENT|WS_EX_TOOLWINDOW`，否則一彈出就把 focus 自輸入位搶走，成個流程死喺呢度。
- **剪貼板**：寫入前要備份、寫入後要還原；用戶複製緊嘢唔可以被吃。
- **OpenCC 用 `s2hk`** 唔使 `s2t`（要港式字形，例：裡/裏 類）。
- **yue2sch 辭典**係規則層：會誤改（例「俾」→「給」冇事，但語氣詞會變怪），預設 off，介面有开关。
- **sherpa-onnx + PyInstaller**：要 `--collect-all sherpa_onnx`（onnxruntime DLL）；開發機先驗證，唔好當砌完一定得。
- **WebView2 缺失（Win10）**：啟動檢測（registry `EdgeUpdate\Clients\{F3017226-...}` 或 webview 載入失敗）→ 原生 MessageBox 提示＋package 附 bootstrapper；完全冇網嘅 Win10 冇 WebView2 → 呢個 package 用唔到，要轉 PySide6 版（預留，未做）。
- **VAD 誤啟**：環境嘈會誤啟圓球辨識；SenseVoice 對純噪音會出垃圾句 → Postprocess 要有過濾（空句／重複字／confidence 閘， sherpa 有返回 confidence 就用）。
- **得一部機**：開發期間所有执行（build、模型跑、量度）串行；時間数字先可信。
- 唔好郁 `vendor\` 類型大檔慣例呢類（呢個項目唔涉及 BitPixie，兩邊唔好撞）。

## 10. 留俵起嘢人（implementer）自決嘅嘢

- 模組拆分、目錄結構、測試框架（建議 pytest + 假音頻 fixture）。
- VAD 參數（start/end threshold、min utterance length）、chunk 大細實際調校。
- 圓球嘅具體 shader／canvas 實作同配色（要似 Siri：多色流體、暗場發光；idle/listening/recognizing 三態要有明顯分別）。
- 熱鍵衝突檢測與設定檔 merge 策略。
- faster-whisper 對照模式嘅開關方式（只影響開發機）。
- 產品最終名稱／圖示。

## 11. 我（lead）揸棍嘅決定清單（用家可否決）

1. 引擎 A（SenseVoice + Silero VAD + OpenCC s2hk），用家已揀。
2. 介面棧 = pywebview + WebView2（Win10 檢測＋提示，唔預裝 fallback）。
3. 圓球位置 = 螢幕右下角固定（唔跟輸入位郁；follow-caret 留 v2）。
4. 自動聽（VAD）為主，Esc／全域熱鍵做煞停；圓球點擊穿透唔搶 focus。
5. 打包 = PyInstaller onedir + 模型外置（非 onefile，因為模型本来就喺外；exe 仍然係單檔双击即行）。
6. 預設「保留原句」模式；「基本書面語轉換」第二個掣。
7. 預設熱鍵 `Ctrl+Shift+Space`（暫停/恢復）；**唔搶 Esc**；收起靠 focus 離開。
8. 暫名 pcinput，出貨前改名唔影響架構。
9. 圓球坐焦点視窗所屬螢幕嘅工作區右下角，可改設定；多屏/DPI 有指定邏輯。
10. 寫入 race：focus 冇咗就丟棄＋提示＋入 log；逐句 append 靠模型標點，句尾冇標點先補空格；英文保留。
11. 验收口径 T1≤0.8s／T2≤1.5s；CER≤15%（計分規則見 §8.5）；測試用檔案注入模式。
12. 收音：預設系統裝置＋托盤選擇器；內置 rolling log／crash dump。
13. package 上限：目標 ≤450MB、硬上限 ≤520MB（zip 後）。

## 12. 用家已拍板嘅範圍決定（2026-12-03）

- (a) **目標機借唔到** → 验收預設用**模擬口径**：開發機限 4 核／8 線親和力＋低優先級模擬文書機，所有時間數字標明「模擬」；他日有真機再複量對照。
- (b) **WebView2**：用家會喺目標機跑我哋俵嘅檢測命令確認（見落）；確認前唔起 PySide6 fallback。若檢測話冇，先開 fallback 工作。
  檢測命令（目標機 PowerShell）：
  `Get-ItemProperty "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}", "HKCU:\Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" -Name pv -ErrorAction SilentlyContinue | Select-Object pspath, pv`
- (c) **CER 超閘出口 = 先測再傾**：閘唔過就帶住數據（CER 表＋對照 whisper 結果）開會定；push-to-talk 手動模式照做（本身已係 focus 偵測失效嘅後路）。
- (d) **验收程式清單**：基本四件套——Word／記事本／WeChat 桌面版／瀏覽器 textarea（加 Excel 儲存格如果順手，非硬性）。
- (e) **目標機有內置／鏡頭 mic**：开箱即用做預設假設；偵測唔到收音裝置時照樣要有可見提示＋托盤裝置選擇器。
