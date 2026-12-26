<img src="tools/icon/bokucho.svg" alt="Bokucho" width="96" height="96">

# Bokucho 墨蝶

[English](README-en.md) · [下載](../../releases) · [Windows 使用說明](PORTABLE_README.md) · [參與開發](CONTRIBUTING.md)

Bokucho 是開源的遊戲翻譯工作台。它把遊戲裡的文字和圖片整理成可校對的翻譯專案，由 AI 打草稿、由人定稿，再做成玩家執行一次就能套用、也能還原的補丁。

支援 **KiriKiri / KAG**、**LiveMaker / LiveNovel**、**Pixel Game Maker MV**、**Ren'Py**、**RPG Maker MV / MZ / XP / VX / VX Ace**、**Unity（Mono / IL2CPP）**、**Unreal Engine 4 / 5**。提供 Windows 桌面版與 Python CLI。

> [!IMPORTANT]
> Bokucho 只發行翻譯資料與套用工具，不包含、不提供也不託管任何遊戲的執行檔、破解補丁或其他未經授權的遊戲資料。原廠遊戲檔案由翻譯者與玩家以各自的合法副本提供。

## 功能特色

- **完整桌面流程**：建立專案、擷取、翻譯、校對、品質檢查與發行都在同一個程式裡。
- **支援各大 AI 供應商**：內建 Claude、Gemini、OpenRouter、OpenAI、DeepSeek、OpenAI 相容 API，包括 Ollama、LM Studio 等本機服務。
- **人工成果不會被蓋掉**：機器草稿和校對過的譯文分開管理，翻譯和重翻都不會改動已校對的譯文。
- **譯名一致**：專案與全域詞彙表、提示詞庫、上下文、依 token 分批、多把 API key 輪替與速率限制。
- **來源語言篩選**：用 BCP 47 語言標籤逐行篩選後才送出；混合語言內容的其他行與原始位置保持不變。
- **品質檢查**：檢查變數、控制碼、格式、行數、原文殘留、目標語言與詞彙表使用情況。
- **圖片翻譯**：用 PP-OCRv6 偵測與辨識文字、LaMa 擦除原字，再自動排版，也能手動編輯。
- **補丁不含遊戲原檔**：依引擎採用套用時編譯、掛載外掛或原生翻譯檔。
- **GUI 與 CLI 共用流程**：可以互動操作，也能放進腳本與 CI。

## 支援引擎

| 引擎 | 擷取與回寫 | 補丁帶翻譯圖片 |
|---|---|---|
| KiriKiri / KAG（KiriKiri 2 / Z） | 未加密 `.xp3` 封包裡的 `.ks` 與 `.scn` 劇本與人名，以及選定資料夾裡的圖片 | 是 |
| LiveMaker / LiveNovel | 打包或解包的遊戲、劇本、選項、變數顯示文字 | 是 |
| Pixel Game Maker MV | `project.json` 的文字素材（加密或未加密），並替翻譯用到的遊戲字型補字 | 是 |
| RPG Maker MV / MZ | JSON 資料、事件文字、選項、plugin note tags | 是 | 
| RPG Maker XP / VX / VX Ace | `.rxdata`、`.rvdata`、`.rvdata2` 資料，以及 `.rgssad`、`.rgss2a`、`.rgss3a` 封包 | 是 |
| Ren'Py | 由官方 SDK 產生的 `game/tl/` 翻譯檔 | 否 |
| Unity（Windows，Mono / IL2CPP） | TextAsset、MonoBehaviour、程式碼裡的字串，以及 `text_files` 指定的文字檔 | 是 |
| Unreal Engine 4 / 5（Windows） | `Content/Paks` 裡的 `.locres` 文字；沒有來源語言的 `.locres` 時，改讀素材裡的可在地化文字與字串表。用 IoStore 的 UE 5.4 到 5.6 遊戲，還會讀標成不可翻譯的文字，以及介面、資料表與藍圖物件裡的非拉丁字母字串。支援 `.pak` 與 `.utoc` / `.ucas`、AES 加密、Zlib / Gzip / Zstd / Oodle 壓縮 | 否 |

補丁檔名為 `<專案>-<來源語言>2<目標語言>-patcher.exe`，例如 `MyGame-ja2zh-tw-patcher.exe`。玩家把它放進遊戲資料夾執行即可。Unity 補丁套用時要連網，依遊戲的 Unity 版本下載 BepInEx 與 XUnity.AutoTranslator。

Unreal Engine 補丁只在 `Content/Paks` 加一個結尾是 `_P` 的封包（例如 `MyGame-Windows_0_P.pak`；用 IoStore 的遊戲還有同名的 `.utoc` / `.ucas`），引擎會讓它優先於原本的封包，遊戲檔案不會改動。遊戲字型缺的字，會在玩家電腦上從玩家自己的遊戲字型補好，放進這個封包。直接存在素材裡的文字，也是在玩家電腦上改寫玩家自己的素材，放進同名的 `.utoc` / `.ucas`；補丁不含遊戲素材。執行檔裡的字串和藍圖程式碼裡的普通字串不會擷取；藍圖程式碼裡的可在地化文字，在沒有來源語言的 `.locres` 時會擷取。有些字串是遊戲拿來比對的名稱，翻譯後若功能異常，請清空該條譯文。翻譯會取代遊戲裡的來源語言，所以遊戲語言要設成來源語言。加密的遊戲會自動從遊戲程式找出金鑰；找不到時，在 `project.toml` 的 `[engine]` 設定 `aes_key = "0x..."`（64 個十六進位數字）；補丁不帶這組金鑰，所以這種遊戲若把字型或素材也加密，就不能補字或改寫素材裡的文字。封包有開發者簽章（`.sig`）的遊戲只能擷取與翻譯，不能做補丁；LZ4 壓縮的封包還不能讀。

Godot 尚不支援翻譯；KiriKiri 遊戲的加密封包也還不支援（引擎自己打亂的劇本可以翻譯）。

## 快速開始

### 1. 啟動

從 [Releases](../../releases) 下載 `Bokucho-Windows-x64.zip`，解壓縮到資料夾，執行 `Bokucho.exe`，並讓整個資料夾保持在一起。
可以在「設定」的「介面語言」改成英文。

### 2. 建立翻譯專案

1. 按「建立專案」。
2. 填寫「專案位置」與「專案名稱」。
3. 在「遊戲路徑」按「瀏覽」，選擇遊戲資料夾或執行檔。
4. 確認偵測到的遊戲引擎。
5. 設定來源與目標語言。預設是日文（`ja`）到繁體中文（`zh-tw`）。
6. 再按一次「建立專案」。

### 3. 設定翻譯模型

1. 打開「模型」。
2. 按「新增介面」，再從「供應商」選擇服務。
3. 填入「API Key」，選擇模型，再按「儲存」。
4. 按「測試介面」確認連線，再按「使用介面」。

介面由所有專案共用。同一個供應商可以存多把 API key，也可以為不同模型各建一個介面。

> [!WARNING]
> 金鑰存在 `Resource/credentials.json`，內容只有 Base64 編碼。不要分享這個檔案。

### 4. 擷取與翻譯

1. 打開「字串」，按「擷取文字」。再次擷取會把新內容合併進既有翻譯。
2. 翻譯前可以先到「詞彙表」按「從劇本讀取專有名詞」，統一譯名。
3. 回到「字串」，按「翻譯」，在「翻譯儀表板」按「開始」。

翻譯可以暫停和繼續，完成的批次會立即存檔。如果遊戲混有多種語言，到「設定」選擇來源語言；`und` 代表不限制。

譯文是簡體中文時（例如用「匯入」貼進來的既有譯文），可以在「字串」按「文字轉換」轉成繁體：「簡體 → 繁體」會連用詞一起轉換（例如「软件」→「軟體」），「只轉字」只換字形，也可以把彎引號改成「」『』。按「轉換」前會先顯示會改動幾句；已校對的句子不會改動，轉換後無法復原。選擇會存進 `project.toml`，CLI 的 `bokucho transform` 也照這個設定。

### 5. 校對

在「字串」選擇一筆內容，修改譯文後按「標記已校對」，再按「下一個」。狀態流程是：

```text
未翻譯 -> 機翻 -> 已校對
```

「開始」只翻譯未翻譯的內容。要連機翻一起重翻，在「翻譯儀表板」從「開始」旁的選單選「重新開始」。兩者都不會改動已校對的內容。只重翻一筆時，從「標記已校對」旁的選單選「標記未翻譯」。不需要翻譯的內容（例如程式用的字串）選「標記忽略」，遊戲中會保留原文。

### 6. 翻譯圖片（選用）

1. 打開「圖片」，按「掃描並辨識文字」。
2. 辨識結果會以圖片文字單元加入「字串」，沿用相同的翻譯與校對流程。
3. 回到「圖片」，檢查文字框與字型，按「擦除並排版」。

模型下載、GPU 需求、儲存位置與內建字型請見 [Windows 使用說明](PORTABLE_README.md)。

### 7. 檢查與發行

1. 打開「品質檢查」查看缺陷與警告，按「前往」可以跳到對應文字。
2. 打開「發行」，確認引擎、文字單元與未翻譯數量。LiveMaker 專案要先選擇遊戲文字字型。
3. 按「下一步」，再按「開始構建」。
4. 補丁在 `dist/<timestamp>/<專案>-<來源>2<目標>-patcher.exe`。

未翻譯的內容會以原文套用。正式發布前，請在遊戲副本上套用、啟動、測試。

## 從原始碼執行

需要 Python 3.12 以上與 [uv](https://docs.astral.sh/uv/)：

```powershell
git clone https://github.com/bokucho-developer-team/bokucho.git
cd bokucho
uv sync --locked --extra dev --extra web
uv run --extra web bokucho-gui
```

圖片 OCR 與自動排版需要額外安裝依賴：

```powershell
uv sync --locked --extra dev --extra web --extra images
```

Unity 專案需要 UnityPy：

```powershell
uv sync --locked --extra dev --extra web --extra unity
```

加密或用 Oodle 壓縮的 Unreal Engine 遊戲需要 cryptography 與 pyooz，`dev` 已經包含；只安裝套件時用 `--extra unreal`。

## CLI

安裝依賴後，可以用 CLI 跑完整流程：

```powershell
.\.venv\Scripts\Activate.ps1

bokucho init D:\Translations\my-game --game "D:\Games\MyGame"
cd D:\Translations\my-game

$env:ANTHROPIC_API_KEY = "your-key"
bokucho extract
bokucho build-glossary
bokucho translate --limit 20
bokucho translate
bokucho review
bokucho qa
bokucho build-patch
```

執行 `bokucho --help` 查看全部命令，`bokucho <command> --help` 查看參數。主要命令：

- 專案與文字：`init`、`detect`、`extract`、`inject`
- 翻譯：`build-glossary`、`glossary`、`translate`、`import`、`transform`、`review`
- 驗證：`qa`、`verify`
- 圖片：`images extract --ocr`、`images render`
- 發行：`patch-runtime`、`patch-font`、`build-patch`

## 感謝名單

<p align="center"><img src="https://contrib.rocks/image?repo=bokucho-developer-team/bokucho"></p>

## 參與開發

Bokucho 以 `EngineAdapter` 隔離遊戲引擎，以 `Translator` 隔離 LLM 供應商，兩邊透過中立的 `TextUnit` 格式合作。開發環境、測試命令與擴充方式請見 [CONTRIBUTING.md](CONTRIBUTING.md)。
