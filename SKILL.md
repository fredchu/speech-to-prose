---
name: speech-to-prose
version: 0.10.0
description: |
  把音檔/影片/YouTube 轉成「忠於原話的繁體中文整理短文」（不是 SRT 字幕；
  每段開頭帶對齊逐字稿的大概時間戳，預設同時輸出段落帶時間戳的 epub 電子書）。
  YouTube 自帶人工字幕時優先採用（需通過選軌／結構／內容三道守門）以跳過完整 ASR；
  沒有可用字幕的中文影音跑雙路 ASR（Breeze + VibeVoice）整理成繁中散文；**英文（非中文）影音預設產「中英對照版」**
  （英文在上、繁中翻譯在下，段落帶時間戳）。輸出 .md，保留原始字句與段落、輕度清理。
  當用戶說「整理成短文」「整理成文字稿」「把錄音整理成文章」「逐字整理」「不要做字幕」「最接近原話」
  「把這段語音整理成文章」「中英對照」「英文影片做對照」，或給一個錄音/演講音檔、
  影片、YouTube 連結並表明要「可讀文字稿而非字幕」時使用。
  觸發詞範例：`整理成短文`、`整理成文字稿`、`把錄音整理成文章`、`不要做字幕`、`最接近原話`、`中英對照`。
  不要用於：要帶時間軸的 SRT 字幕（用 srt）、要摘要重點（用 podcast-digest 或 polish）、
  已有文字只想潤稿（用 polish）、翻譯（用 translator 類）。
allowed-tools:
  - Bash
  - Read
  - Write
  - Agent
mutating: true
---

# speech-to-prose — 語音 → 忠於原話的整理短文

把講者的錄音整理成一篇**保留原始字句與段落**的繁體中文短文。與 `srt` 的根本差異：srt 產出帶逐句時間軸的 SRT 字幕並走重型字幕校正管線；本技能產出**流暢散文（非 SRT 結構）**，核心是把逐字稿整理成忠於原話的可讀文章——逐字稿優先取來源自帶的人工字幕，沒有才跑雙路 ASR。每段開頭附**段落級大概時間戳**方便對照影片（非逐句字幕時間軸）。

## Contract（保證）

- 輸出一份 `.md` 短文，**忠於講者原始用詞與語感**，只做輕度清理（補標點、修 ASR 錯字、修英文/術語、分段、刪純贅詞），**不摘要、不改寫語意、不正規化口語**。
- **來源自帶人工逐字稿時優先用它**（CC 路徑，Step 0.5）：省掉完整 ASR，且術語與英文本來就正確。但必須通過選軌、結構守門與**內容比對**三關才採用，任一關不過就安靜落回 ASR——CC 只是加速，ASR 才是保底的正確路徑。
- 沒有可用 CC 時，中文影音用**雙路 ASR 交叉比對**（Breeze 主 + VibeVoice 輔）提高術語與英文正確率。
- **英文（非中文）影音預設產「中英對照版」**：英文（來源語）在上、繁中忠實翻譯在下，每段帶時間戳（見 Step 0.5 / 英文分支）。用戶明確只要純中文可覆寫。
- 通過**散文品質 gate**（coverage 不足會警示）才算完成。
- **不確定的專有名詞經「內部交叉比對＋有界查證」後才修正**（Step 3.5）：查證未收斂者保留〔註：…〕標記，絕不憑單一外部搜尋結果自信改詞。
- **每段開頭帶對齊 ASR 時間軸的 `[HH:MM:SS]` 大概時間戳（預設開）**；**預設另輸出「段落帶時間戳」的 epub 電子書**（`--no-epub` 或用戶明說只要 md 才關）。
- 不產生 SRT 字幕、不嵌字幕。時間戳是**段落級大概值**（非逐句時間軸、非字幕）。

## Fidelity Mode（必先確定，預設 faithful）

散文整理混了三種產品，務必先釘死模式（否則 LLM 會默默正規化、丟掉原話）：

| mode | 做什麼 | 何時 |
|------|--------|------|
| **faithful（預設）** | 保留原始字句與段落，只補標點/修錯字/修英文術語/分段/刪純語助詞 | 用戶說「最接近原話」「整理成短文」 |
| verbatim | 幾乎逐字，連語助詞都留 | 用戶要逐字記錄 |
| summary | 抓重點改寫 | 用戶明確要摘要（多半改用 podcast-digest） |

預設 faithful。除非用戶明說，不要往 summary 漂。

## 逐字稿來源（兩條路，CC 優先）

| 來源 | 何時 | 產出 | 誰負責 |
|---|---|---|---|
| **CC（來源自帶人工逐字稿）** | Step 0.5 的 ③④ 都通過 | `$WORK/cc.<lang>.srt` | 本技能自有 `cc_probe.py` + `cc_verify_windows.py` |
| **ASR** | 沒有 CC，或 CC 未通過任一關 | `<檔名>.srt` / `<檔名>_vibevoice.srt` / `<檔名>_en.srt` | 重用 `srt` 技能（見下方 Adapter Contract） |

兩條路之後匯流到 Step 2，差異見「CC 路徑分歧」表。**fail-open 方向**：CC 相關的所有拒收都安靜落回 ASR，
因為 ASR 是既有的正確路徑、CC 只是加速。（注意這與 Step 3b `--local` 的 fail-closed 方向相反：
那邊管的是「不准偷上雲」，這邊管的是「轉錄來源選擇」，兩者是不同的東西。）

## ASR Adapter Contract（重用 srt 的 ASR，不複製）

沒有可用 CC 時走這裡。本技能不自己實作 ASR，重用 `srt` 技能的腳本。依賴點（srt 變動時這裡要同步）：

```bash
SRT_SKILL_DIR="${SRT_SKILL_DIR:-$HOME/.claude/skills/srt}"
SUBTITLE_DIR="${SRT_SKILL_DIR}/scripts"
VV_SCRIPT="${SRT_VV_SCRIPT:-$HOME/dev/vibevoice-poc/vibevoice_asr.py}"
TERMS="${SRT_TERMS:-$HOME/Documents/For_Claude/scripts/subtitle/srt_correct/terms_austin_v2.txt}"
DATA_DIR="${SRT_DATA_DIR:-$HOME/Documents/For_Claude/scripts/subtitle}"
CLOUD_ASR="${SUBTITLE_DIR}/cloud_asr.sh"        # RunPod 聽寫（srt 1.10.1+）
ASR_ENGINE="${SRT_ASR_ENGINE:-mlx}"             # mlx（本機 Apple Silicon，預設）、runpod 或 vast
```

消費契約：Breeze 產 `<檔名>.srt`、VibeVoice 產 `<檔名>_vibevoice.srt`（+ `_vibevoice.json`）。本技能只取其純文字，不依賴時間軸。

**Vast.ai 聽寫（`ASR_ENGINE=vast`，2026-09-03 起）**：用戶說「用 vast」「上 vast.ai」→ 跟 RunPod 同一支 `cloud_asr.sh`，
呼叫時帶 `CLOUD_ASR_PROVIDER=vast`（subtitle.sh 的 `--engine=vast` 會自己帶）；憑證 `VAST_API_KEY` 或
`~/.config/vastai/vast_api_key`，需要 `vastai` CLI 且帳號已掛 SSH 公鑰。5090 約 0.35–0.45 美元／小時，
起不來會自動換主機。細節見 srt SKILL.md 的 Vast.ai 段。
**RunPod 聽寫（`ASR_ENGINE=runpod`）**：用戶說「用 runpod」「租 GPU 聽寫」「跑雲端 ASR」「M1 Max 不在」
→ Step 1 改走 srt 的 `cloud_asr.sh`（開一台 RTX 4090、跑完自砍）。**只有 Step 1 聽寫上雲**，
Step 2 起全部不變。⚠️ 名詞別混：本技能的「雲端模式」一直是指 **Step 3 用 Sonnet 整理**；
RunPod 只換聽寫那一段，兩者互相獨立（可以 RunPod 聽寫 + `--local` 整理，也可以反過來）。
用之前要讓用戶知道三件事（數字出自 srt SKILL）：
- **雲端與本機聽寫結果不相等**：Breeze 差 2.07%、VibeVoice 差 10.6%，是穩定差異且不知道哪邊較對；
  large-v3 正常語音段兩側位元組級相同（n=1）。
- 一支 50 分鐘影片約 US$0.05-0.15；憑證讀 `RUNPOD_API_KEY` 或 `~/.config/runpod/api_key`，
  **沒設環境變數也會讀到檔案而真的開機**，測試時要用假的 `RUNPOD_API_BASE` 擋住。
- 收尾一律跑 `bash "${SUBTITLE_DIR}/runpod_reap.sh"` 確認沒有機器殘留。
> 中期目標：第二個 consumer 穩定後，把 ASR 抽成 srt/speech-to-prose 共用模組。現階段呼叫 + 契約即可。

## 執行步驟

### Step 0：解析輸入 + 工作目錄

判斷輸入：YouTube 連結 / 本地影片 / 本地音檔。建工作目錄（成品與中間檔不散落）：

```bash
WORK="${DATA_DIR}/prose/<簡短名稱>"   # 與 srt 的 media/ 分開
mkdir -p "$WORK"
# 本地檔 cp 進 WORK（不動原檔）；YouTube 用 srt 的 yt-dlp 慣例下載到 WORK
```

> ⚠️ 工作目錄會累積原音檔等大型媒體檔。若 `${DATA_DIR}` 位於 git repo 內，建議把 `prose/` 實體目錄放到 repo 外、原位置以 symlink 連回（skill 路徑不變、媒體不進 git），並在 repo 的 `.gitignore` 加上該路徑作為 backstop。若你的環境已這樣設置，不要把 symlink「修正」回真目錄。

### Step 0.5：來源逐字稿與語言判定（四步，順序不可換）

YouTube 來源可能**自帶人工逐字稿**。有可用的就跳過 ASR（CC 路徑），沒有才跑 ASR。
四步的順序是硬約束：`%(language)s` 實測常為 null，先定分支會卡死，所以「列候選 → 定語言 → 選軌」不能倒過來。

**① 列候選軌**（本地檔、非 YouTube 來源直接跳到 Step 1）

```bash
yt-dlp --skip-download --no-playlist --no-warnings -J "<url>" \
  | python3 -c "import json,sys; print(list(json.load(sys.stdin).get('subtitles') or {}))"
```

空 → 沒有候選，走 Step 1 ASR。

> ⚠️ **只看 `subtitles`，不看 `automatic_captions`**。後者是機器聽寫，品質等同或劣於本地 ASR。
> 且它的枚舉會隨 yt-dlp 選到的 player client 變動（實測同一支影片 `--list-subs` 列 160 種、`-J` 回 0），
> **不得**用它的空值推論「這支沒字幕」。
> 另注意 `subtitles` 只是**候選集**：yt-dlp 的判準僅是 `kind != 'asr'`，裡面可能混有翻譯軌、
> forced 軌、對應非主音軌的字幕。要靠 ②③④ 三關才能確定可用。

**② 定口說語言**（優先序：用戶明示 > 可信 metadata > 音訊 LID）

```bash
yt-dlp --skip-download --print "%(language)s" "<url>"   # 常為 NA，不可依賴

# 都拿不到 → 音訊 LID。④ 的內容守門一定會用到完整音檔，所以在這裡就一次下載完，
# 切 30 秒出來做 LID —— 不要為了 LID 另外下載一次片段。
yt-dlp -x --audio-format m4a -o "$WORK/audio.%(ext)s" "<url>"
ffmpeg -hide_banner -loglevel error -y -i "$WORK/audio.m4a" -ss 60 -t 30 "$WORK/_lid.wav"
# 省略 --language 才是自動偵測（--language None 是非法值，argparse 會拒絕）
mlx_whisper "$WORK/_lid.wav" --model mlx-community/whisper-large-v3-mlx \
    --output-format txt --output-dir "$WORK" --output-name _lid
```

> 中文音檔的 LID 輸出會是**簡體**，那是 whisper 的正常行為，不代表 CC 軌有問題
> ——內容守門自己會做 OpenCC 正規化再比對。

> CC 文字的字元分布**不能**取代音訊 LID：「英文音訊 + 中文翻譯軌」的 CC 就是中文，
> 字元分布看起來完全合理。要辨別原話語言只能碰音訊。

語言決定分支：`zh*` → 中文分支；非中文 → 英文/對照分支（**預設產中英對照版**，用戶明確只要純中文才不做對照）。

**③ 選軌 + 結構守門**

```bash
# 存下 envelope，下面綁定路徑變數時要用
python3 "$SP_DIR/scripts/cc_probe.py" "<url>" --out-dir "$WORK" --spoken-lang "<②的語言>" \
    > "$WORK/cc_probe_envelope.json"
```

| exit | 意義 | 動作 |
|---|---|---|
| 0 | 可用，字幕已下載 | **先綁 `CC_SRT`（見下），再進 ④** |
| 1 | 無候選軌 | 安靜走 Step 1 ASR |
| 2 | 有候選但拒收（語言不符／守門未過／無法唯一選軌） | 走 Step 1 ASR，**回報 envelope 的 reason** |
| 3 | 環境或網路錯誤 | 回報；本地已有媒體才落 ASR |

exit 0 後**立刻綁定路徑**，④ 與之後所有步驟都用這個變數：

```bash
CC_SRT=$(python3 -c "import json,sys; print(json.load(sys.stdin)['srt_path'])" \
    < "$WORK/cc_probe_envelope.json")
```

> **讀 envelope 的 `srt_path`，不要自己 glob 目錄、也不要手寫 `cc.<lang>.srt`**（非 0 時它是 null）。
> 檔名取自**候選軌的 language key**，不必然等於你傳的 `--spoken-lang`——傳 `zh` 而實際命中
> `zh-Hant` 軌時，手寫路徑會找不到檔，導致內容守門白白失敗並落回 ASR。

**④ 內容守門（不可省）**

③ 只驗**結構**——時間涵蓋、cue 密度、字元密度、時間軸合法性。一條密度正常的
**翻譯軌／精華濃縮軌／整體 offset 軌**會全部通過。Step 4 的 coverage 也抓不到
（散文本來就由 CC 生成，比值必然接近 1）。所以必須再比對內容：

```bash
# 完整音檔應該在 ② 就下載好了；若 ② 是靠用戶明示或 metadata 拿到語言而沒下載，這裡才補。
# 不可用 yt-dlp --download-sections 切窗：切點對齊 keyframe，實測請求 25 秒實得 34.99 秒
# 且起點不定，會讓比對靜默失準（無錯誤訊號，只看到重合度偏低）。
[ -f "$WORK/audio.m4a" ] || yt-dlp -x --audio-format m4a -o "$WORK/audio.%(ext)s" "<url>"
DUR=$(yt-dlp --skip-download --print "%(duration)s" "<url>")
python3 "$SP_DIR/scripts/cc_verify_windows.py" \
    --srt "$CC_SRT" --audio "$WORK/audio.m4a" --duration "$DUR" --lang "<②的語言>"
```

| exit | 動作 |
|---|---|
| 0 | **CC 路徑成立** → 跳過 Step 1，進 Step 2（走下方「CC 路徑分歧」） |
| 2 | 內容不符（回報是哪個窗、實際重合度）→ 走 Step 1 ASR |
| 3 | 環境錯誤 → 回報；走 Step 1 ASR |

> **CC 路徑不是零 ASR**：仍有一次完整音檔下載 + 3 段 20–30 秒短 ASR。
> 相對於完整雙路（22 分鐘影片推估 16 分鐘）仍是數量級節省，但別宣稱「零 ASR」。

### Step 0.5 結束：綁定逐字稿路徑（後續所有步驟只引用這組變數）

兩條路匯流在這裡。**先綁好變數，之後的步驟一律用變數，不要再手寫檔名**——
`cc_probe.py` 產出的檔名取自候選軌的 language key，可能與你傳的 `--spoken-lang` 不同
（例如傳 `zh` 而軌是 `zh-Hant`），手寫 `cc.<lang>.srt` 會找不到檔。

```bash
# CC 路徑（③④ 都 exit 0）：直接沿用 ③ 之後綁好的 $CC_SRT，不必重讀 envelope
TRANSCRIPT_SRT="$CC_SRT"
TRANSCRIPT_TXT="$WORK/_cc.txt"
TRANSCRIPT_SOURCE="CC"

# ASR 路徑（沒有候選軌，或 ③④ 任一未過）
#   中文分支
TRANSCRIPT_SRT="$WORK/<檔名>.srt"        # Breeze，時間戳來源
TRANSCRIPT_TXT="$WORK/_breeze.txt"       # 骨幹；另有 $WORK/_vv.txt 供交叉比對
TRANSCRIPT_SOURCE="ASR"
#   英文分支
TRANSCRIPT_SRT="$WORK/<檔名>_en.srt"
TRANSCRIPT_TXT="$WORK/_en.txt"
TRANSCRIPT_SOURCE="ASR"
```

**單一映射原則**：`$TRANSCRIPT_TXT` 就是散文整理的輸入、coverage 的分母、noun_xref 的掃描對象；
`$TRANSCRIPT_SRT` 就是時間戳來源。CC 路徑不另產 `_en.txt`——英文 CC 一樣用 `_cc.txt`。

### CC 路徑分歧總覽（③④ 都通過才適用；細節在各步驟本文）

| 步驟 | ASR 路徑 | CC 路徑 |
|---|---|---|
| Step 1 | Breeze+VV／Whisper | **跳過** |
| Step 2 | `_breeze.txt`+`_vv.txt`／`_en.txt` | `_cc.txt`（單一來源） |
| Step 3 | 雙版交叉比對 | 單版；標點負擔更重（CC 常無標點）；**剔除 SDH 標記** |
| Step 3 分段門檻 | 「≤ ~300 行純文字」 | **改以字元數計**——CC 一行一 cue，實測 22 分鐘影片 615 行但僅 7.7k 字元 |
| Step 3b `--local` | `--breeze` + `--vv` + `prose_system_prompt.txt` | `--cc` + **`prose_system_prompt_cc.txt`**（單輸入模式；**不得複製同一檔冒充雙路**，runner 已擋） |
| Step 3.5 名詞查證 | 必跑 | 降為 sidecar `items` 非空才跑 |
| Step 3.9 / 4.6 | 必跑 | 不變 |
| Step 4 coverage | 以 ASR 文字為分母 | 以 `_cc.txt` 為分母；**偵測力下降**（自我比值），真正的內容守門在 Step 0.5 ④ |
| Step 4.5 時間戳 | Breeze srt／`_en.srt` | CC srt；英文分支仍走 `--bilingual` |
| Step 5 清理 | 清 `_breeze.txt`/`_vv.txt` | 清 `_cc.txt` 與**守門用的 `audio.m4a`**；保留 CC srt |

**英文分支同樣適用**：命中英文候選軌就跳過 Whisper，Step 3 中英對照照跑，
並免掉英文 Whisper 的反幻覺旗標與尾段掃描（**那些只適用於 ASR fallback**）。
英文 CC 的純文字一樣叫 `_cc.txt`，不是 `_en.txt`。

### Step 1：雙路 ASR（中文分支，重用 srt）

> 沒有候選字幕軌、或 Step 0.5 的 ③④ 任一未通過就走這裡（**正常分支，不是錯誤**）。

短音檔（≤ 55 分鐘）：
```bash
cd "${SUBTITLE_DIR}" && ./subtitle.sh "$WORK/<檔名>" --breeze        # Breeze 主
cd "$WORK" && python3 "$VV_SCRIPT" "$WORK/<檔名>" --terms "$TERMS" --terms-max 50 --json \
    --output "$WORK/<檔名>_vibevoice.srt"                            # VibeVoice 輔（等 Breeze 跑完才開）
```
**本地兩者不可同時跑，先跑完 Breeze 再跑 VV**：兩者都把音檔轉成同一個 `<檔名>.wav`，subtitle.sh 收尾會刪掉它，同時跑會讀到截斷或被刪的檔（srt 技能 GPU 互斥表，已出事兩次）。只有雲端 VV（`cloud_asr.sh --vv`）可與本地 Breeze 同時跑。

⚠️ **輸入檔不可以是 .wav**：subtitle.sh 會把輸入轉成**同名** 16kHz wav，.wav 輸入等於 ffmpeg 原地覆寫自己、直接失敗（2026-07-16 實測，且失敗後外層腳本沒 set -e 會假裝成功——確認產物 srt 存在才算數）。來源是 wav 先轉 m4a（`ffmpeg -i in.wav -c:a aac in.m4a`），YouTube 下載直接用 `-x --audio-format m4a`。

**長音檔（> 55 分鐘）必須走切段**（mlx_audio 硬限 59 分，超過靜默 trim）：
```bash
python3 "${SUBTITLE_DIR}/vv_longaudio.py" "$WORK/<檔名>" --terms "$TERMS" --terms-max 50 \
    --output-json "$WORK/<檔名>_vibevoice.json" --output-srt "$WORK/<檔名>_vibevoice.srt"
```

**RunPod 版（`ASR_ENGINE=runpod`）**——同樣的產物、同樣的檔名，Step 2 起不用改：
```bash
cd "${SUBTITLE_DIR}" && SRT_ASR_ENGINE=runpod ./subtitle.sh "$WORK/<檔名>" --breeze   # Breeze 主
bash "$CLOUD_ASR" "$WORK/<檔名>" "$WORK" "<檔名>" zh \
    --vv --json --terms "$TERMS" --terms-max 50                                     # VibeVoice 輔
```
- 兩條各開一台機器，可平行；VV 這條輸入直接給原媒體檔，不共用 subtitle.sh 那個 wav。
- **長音檔不用切段**：cloud_asr.sh 的 VV 模式自己在雲端按靜音切、切完再接回（> 55 分鐘自動觸發）。
- 兩條都有 US$0.5 的單次預算上限（步驟之間才檢查，最多超一個步驟）。

### Step 1（英文分支）：本機 Cohere 優先，Whisper 備援

本機英文優先用 Cohere Transcribe 2（**不跑 Breeze/VV，那是中文雙路**）。沿用 `SRT_COHERE_PYTHON`（隔離環境 Python）與 `SRT_COHERE_MODEL`（本機模型目錄，含 config.json 與 safetensors）；兩者未設、環境損壞或推論失敗時，印一行原因，自動退回 mlx_whisper large-v3，保留 `--condition-on-previous-text False` 與 `--hallucination-silence-threshold 2`。不安裝或升級套件。Cohere 固定 `language="en"`、`transcript_mode="verbatim"`、逐字時間，不傳提示詞。時間合句保留英文詞界與段內原文，優先句末；長句以約 100 字元／6 秒為軟門檻、8 秒為硬上限，再依逗號或詞界切分，不拆數字／時間／URL。輸入契約為 WAV，格式檢查在載入模型前執行。無法安全對齊就明確失敗並走備援，不靜默丟字。空結果（包含純靜音）也刻意退回 Whisper，避免把漏辨識當無語音；保留原反幻覺旗標，但仍須人工檢查靜音／尾段。Whisper 不在 PATH 時會清楚報錯並回傳非零碼。

**只在本機 ASR 路線執行以下入口**；人工字幕通過時仍跳過，`ASR_ENGINE=runpod|vast` 仍走既有雲端命令，不呼叫此入口：

```bash
export PATH="$HOME/.local/bin:$PATH"
SP_DIR="${SPEECH_TO_PROSE_DIR:-$HOME/.claude/skills/speech-to-prose}"
python3 "$SP_DIR/scripts/transcribe_en.py" "$WORK/<檔名>.wav" --output-dir "$WORK"
```
- 產 `<檔名>_en.srt`（英文、含時間軸）。跑完**掃尾段**確認沒有重複句迴圈（幻覺徵兆：均勻 0.5s 分段 + 同句重複）；若有 → 幻覺沒壓下，調高 `--hallucination-silence-threshold` 或加 `--compression-ratio-threshold 2.4` 重跑。
- 抽純文字：`python3 "$SP_DIR/scripts/srt_to_text.py" "$WORK/<檔名>_en.srt" > "$WORK/_en.txt"`。

**RunPod 版（`ASR_ENGINE=runpod`）**：faster-whisper large-v3（CT2 FP16），同樣產 `<檔名>_en.srt`：
```bash
bash "$CLOUD_ASR" "$WORK/<檔名>" "$WORK" "<檔名>_en" en --largev3
```
- 雲端已內建 `condition_on_previous_text=False` 與 `compression_ratio_threshold=2.4`；
  **沒有** `hallucination_silence_threshold`，所以跑完一樣要掃尾段。尾段仍幻覺 → 改本機 mlx_whisper 重跑那段。
- 不用先抽 wav（腳本自己正規化成 16 kHz 單聲道 FLAC 再上傳）。

### Step 2：抽純文字（deterministic）

```bash
SP_DIR="${SPEECH_TO_PROSE_DIR:-$HOME/.claude/skills/speech-to-prose}"
# 一律用 Step 0.5 綁定的變數，不要手寫檔名
python3 "$SP_DIR/scripts/srt_to_text.py" "$TRANSCRIPT_SRT" > "$TRANSCRIPT_TXT"
# ASR 中文分支額外抽第二版供交叉比對（CC 路徑沒有這一份）
python3 "$SP_DIR/scripts/srt_to_text.py" "$WORK/<檔名>_vibevoice.srt" > "$WORK/_vv.txt"
```

### Step 3：LLM 散文整理（latent — 判斷，不是腳本）

**輸入契約依路徑不同**：

| | 輸入 | 骨幹與比對 |
|---|---|---|
| **ASR 路徑** | `$TRANSCRIPT_TXT`（Breeze）+ `_vv.txt` | 以 Breeze 為骨幹，用 VV 交叉比對**英文名詞、財經術語、同音字**（VV 標點較完整可參考） |
| **CC 路徑** | **只有 `$TRANSCRIPT_TXT`** | 單一來源，**沒有第二版可比對**。CC 是人工字幕，沒有 ASR 諧音誤認要修——不要無中生有地「調解」或改動看起來沒問題的字 |

CC 路徑的額外規則：
- **標點負擔更重**：人工字幕常完全無標點，補標點是主要工作。
- **剔除 SDH 標記**：`【音樂】`、`(笑)`、speaker 標籤等非原話內容一律刪除；講者實際說的話一律保留。
- **分段門檻改以字元數計，不看行數**：CC 一行一條 cue，實測 22 分鐘影片 615 行但僅 7.7k 字元，沿用行數門檻會誤判成長音檔而做不必要的分段。

共通規則：
- **保留原始字句**：補標點、修錯字、修英文拼寫、分段、刪純語助詞；不摘要、不改語意、不換句型。
- **標點契約**：中文散文一律**全形標點**（，。：；？！）；英文句內（前後都是拉丁字元）維持半形。分段 subagent 常各自漂移，Step 3.9 有 deterministic 正規化兜底，但 prompt 仍應明示此契約。
- 講者明顯離題的插話（如旁白）可獨立成段保留，不刪。
- 多人對話：**不做 speaker diarization**；只有當 ASR 文字本身明顯有輪流（你問我答）才用分段呈現，否則輸出連續散文。
- 不確定的人名/作品/時事用語不要改（講者可能引用你不知道的東西）；ASR 嚴重聽不清處用〔註：…〕標記，不硬填。
- **可疑名詞收集（供 Step 3.5 查證）**：整理時發現「名詞與上下文矛盾、但不確定正解」（公司名/ticker/人名/術語聽起來就不對勁）→ 記入 sidecar（見下），照常先照 ASR 原樣輸出＋標〔註〕。**sidecar 內容絕不寫進 prose.md**。

**Sidecar 契約**（單一 JSON envelope，非陣列非 JSONL）：
```json
{"seg": 1, "overflow": false,
 "items": [{"term": "KISS", "para_head": "有位S9008129想詢問KI",
            "context": "想詢問KISS在2027年CPO這裡的看法", "guess": "KEYS"}]}
```
（`para_head` = 該段落前 10 字，定位輔助；srt 技能的 sidecar 用 `ts` 時間戳，本技能 Step 3 時散文尚未加戳，故用 `para_head`。實際定位以 `context` 子串為準。）
- `guess` 可選——**只准在查證收斂後拿來比對，禁止用於任何搜尋 query 或候選生成**（防確認偏誤）。
- `items` 每段上限 10 條，超過取矛盾最明顯前 10、envelope 標 `"overflow": true`。
- 短音檔（主 session 整理）：寫 `$WORK/_uncertain_terms.json`。
- 長音檔分段 subagent：各段寫 `$WORK/_uncertain_seg_N.json`，**回傳文字維持純散文**；envelope 多帶 `"prose_sha256"`（該段回傳散文文字的 SHA-256），主 session 聚合時對實收文字重算比對，不符即棄（防 stale/斷點殘留）。

**分派**（門檻依路徑不同，**別把兩者混用**）：

| 路徑 | 短內容判準 |
|---|---|
| ASR | 單段 ≤ ~300 行純文字 |
| **CC** | 單段 **≤ ~12,000 字元**（漢字為主時約等於 12k 字）。**不看行數**——CC 一行一條 cue，實測 22 分鐘影片 615 行但僅 7.7k 字元，用行數會把正常短音檔誤判成長音檔 |

- 短內容 → 主 session 直接整理。
- 長內容 → 分段派 Sonnet subagent（每段帶前一段尾段做銜接），最後接起來；分段/銜接規則固定，不靠單次主 session 硬吞。

輸出寫到 `$WORK/<簡短名稱>_prose.md`（含標題行 + 來源/日期 meta）。

**章節標題（供 epub 目錄，必做——epub 預設會產）**：在明顯主題轉折處插入 `## [HH:MM:SS] 主題` 標題（時間戳取該段），讓 epub 切出章節目錄（`prose_to_epub.py` 已設 `--split-level=2`）。`##` 標題行不會被 Step 4.5 加段落時間戳（跳過 `#` 行）。約每 1-3 分鐘或每個主題一節；只有一個 `#` 標題、零 `##` 的 md 會產出「沒有章節的單章 epub」。

> 以上是**雲端模式（預設）**。要本地整理見 Step 3b。

### Step 3（英文分支）：中英對照整理（latent）

英文影音預設走這裡。用 `$TRANSCRIPT_TXT` 產「中英對照」草稿（ASR 路徑即 `_en.txt`，CC 路徑即 `_cc.txt`）：

- **英文段落（faithful，輕度清理）**：合併 ASR 破碎斷句成通順段落、修明顯 ASR 錯字（人名/產品名/專有名詞先查再改，不確定用〔註：…〕）、正確標點大小寫；不摘要、不改寫。
- **繁中翻譯（faithful，台灣用語）**：忠實翻譯該段，不摘要不加料；技術術語保留英文原文，其餘自然中文；語氣貼近講者。
- **版面**：每個段落單元 = 一行英文（來源語）在上、一行繁中翻譯在下，單元間空行分隔。**英文與中文各自只佔一行**（段落內文不換行，用標點連貫）——這是 `prose_timestamp.py --bilingual` 的結構契約。
- **分派**：短內容主 session 直接做；長內容派 Sonnet subagent 產草稿（EN 段 + ZH 段，同上格式），主 session 校術語。門檻同中文分支的路徑分流——**ASR 看 ~300 行，CC 看 ~12,000 字元不看行數**。
- **長內容分段實務**（2026-07-16 以 1.5h 訪談實證）：(1) 句子邊界＋等字數切段，**記下各段字數偏移**；(2) 章節標題時間用「字數偏移 → srt 累計字數」映射取得（deterministic、天然單調）——**不要用文字匹配**：名詞修正後散文與 srt 的原始誤聽對不上，匹配會漏也會假中；(3) subagent 的〔註〕規定用全形冒號統一格式；(4) 名詞修正套用後必再跑一輪冗餘註清理（「X〔註：或為 X〕」型套套邏輯）。
- **著作權**：對公開演講/影片做**個人研讀用**的轉錄+翻譯（存私人 inbox、不公開散布）屬合理個人使用；成品加註「個人研讀用，勿轉散布」。

輸出寫到 `$WORK/<簡短名稱>_prose.md`（標題 + meta + 對照段落，先不加時間戳，交給 Step 4.5 `--bilingual`）。同中文分支：在主題轉折處插 `## [HH:MM:SS] 主題` 章節標題供 epub 目錄。

### Step 3b：本地模式（`--local`，opt-in，fail-closed 不打雲端）

> **Routing**：`--local` 在本技能只代表「Step 3 散文整理改用本地 LLM」，**不是 SRT 字幕本地化**。若用戶要的是帶逐句時間軸的 SRT 字幕（即使說了 `--local`），仍 route 到 `srt`；只有要「非 SRT 字幕的散文」（即使帶段落時間戳）才留在本技能。

**觸發**：用戶說 `--local` /「用本地」/「離線」。預設仍走 Step 3 雲端（潤飾較精）；本地模式省雲端額度、可離線，忠實度足夠但潤飾略淺（gemma4:26b 對拍實測 coverage 0.91、ASR 諧音/英文術語修正達標、繁中乾淨、~43s/短段）。

**範圍**：v1 **只支援短音檔**。長度門檻依路徑不同，超過一律回 exit 4——**不要硬切**，告知用戶改雲端（長音檔分段 local 待 v2，需先拿 2-3 長樣本對拍）：

| 路徑 | 門檻 |
|---|---|
| ASR | `--max-asr-lines` 300 行 / `--max-asr-han` 6000 漢字 |
| CC | `--max-cc-chars` 12000 字元（**不看行數**） |

**執行**（deterministic runner，重用 srt 的 ollama_llm.py，模型可換）：
```bash
SP_DIR="${SPEECH_TO_PROSE_DIR:-$HOME/.claude/skills/speech-to-prose}"
# ASR 路徑（雙來源）
python3 "$SP_DIR/scripts/prose_local.py" \
    --breeze "$WORK/_breeze.txt" --vv "$WORK/_vv.txt" \
    --system "$SP_DIR/scripts/prose_system_prompt.txt" \
    --out "$WORK/<簡短名稱>_prose.md"

# CC 路徑（單一來源，**必須配 CC 專用 prompt**）
python3 "$SP_DIR/scripts/prose_local.py" \
    --cc "$TRANSCRIPT_TXT" \
    --system "$SP_DIR/scripts/prose_system_prompt_cc.txt" \
    --out "$WORK/<簡短名稱>_prose.md"
# 模型預設 gemma4:26b，可用 SPEECH_TO_PROSE_LOCAL_MODEL 覆寫
```

> ⚠️ **CC 路徑不要用 `prose_system_prompt.txt`**：那份從第一行就假設雙路 ASR，還要求「用兩版交叉判斷修諧音誤認」。
> 人工字幕沒有諧音誤認可修，那條指示會鼓勵模型改動本來就正確的文字。`prose_system_prompt_cc.txt` 已改成
> 補標點／分段／剔除 SDH 標記，並明寫「不要以諧音為由改字」。
>
> ⚠️ **不得把同一份 CC 同時餵給 `--breeze` 與 `--vv`** 來繞過單輸入限制——那會讓模型以為有兩個獨立來源可交叉比對，
> 反而調解出原本不存在的差異。runner 已擋（兩組參數互斥）。

**token 預算**：`--max-tokens` 未指定時**依輸入自動推導**為 `max(4096, 輸入字元 × 1.1)`；明確指定時絕不調高，
若不足會在**呼叫模型前**回 exit 4 並告知需要多少。faithful 整理的輸出長度約等於輸入，
沿用固定 4096 會讓超過約 3500 字的素材必然截斷（實測 EP219 7761 字曾因此 exit 2）。

**fail-closed（離線契約，不偷上雲）**：依 exit code 處理，**任何非 0 都不自動打雲端**：
- `0`：成功（runner 內已含 coverage gate + 簡體掃描 + 去 code fence），直接進 Step 5，**不必再跑 Step 4**。
- `2`：推論/驗證失敗（空輸出 / 截斷 / coverage 出界 / HTTP 非 JSON 等推論崩潰）。失敗稿落 `<out>.rejected` 不污染成品路徑。問用戶要不要 `--cloud-fallback`（退回 Step 3 雲端整理）；用戶要離線就停在這裡回報，不要自作主張上雲。
- `3`：環境不可用（Ollama 沒開 / 模型不在 / srt wrapper 載入失敗）。提示 `ollama serve` +（必要時）`ollama pull <model>`。
- `4`：長音檔（行數或漢字數超限），本地 v1 不支援（見上）。

> 簡體偵測是 warning-only（粗字表、不 block；gemma4 對拍實測簡體 0）。要硬性 gate 需換 OpenCC，留 v2。

### Step 3.5：名詞查證（latent＋工具混合，主 session；在 coverage/時間戳之前）

聚合 sidecar（長音檔先過 `prose_sha256` 比對，不符即棄並警示）→ 去重（normalized term 為 key）→ 對每個獨特可疑名詞走**四層查證**，證據不足寧可標〔註〕不硬修：

- **L0 全文內部交叉比對（最優先，零成本）**：同一實體講者通常提多次、ASR 錯法不一致（實例：KISS 在他處被聽對成「keys」）。跑變體叢集掃描，再由 LLM 判讀候選段落的語境是否指向同一實體：
```bash
python3 "$SP_DIR/scripts/noun_xref.py" --term "<詞1>" --term "<詞2>" \
    "$TRANSCRIPT_SRT" "$TRANSCRIPT_TXT" --json      # ASR 中文分支再加上 "$WORK/_vv.txt"
```
- **L1 本地資源**：講者 terms 檔（`srt_correct/terms_<講者>.txt`）、投影片 OCR terms（srt 場景）、wiki。
- **L2 中性 WebSearch**：**query 只准用上下文關鍵詞**（如「CPO 光通訊 測試設備 股票」），**禁止把猜測答案放進 query**（帶假設搜尋=確認偏誤，2026-07-06 K&S 事故）。搜尋得候選清單後才驗音近。
- **L3 未收斂**：保留〔註〕，可帶候選寫「〔註：或為 X〕」。

**套用門檻**（滿足其一才改詞，且候選必須是不靠 guess 發現的）：
1. L0 內部證據：他處音近變體＋該處上下文獨立支持同一實體
2. L1 權威對應：terms 檔已有／slide OCR 命中／官方名稱與音**完全**相同（全同音，非僅音近）
3. L2 雙重收斂：中性搜尋候選中**恰一個**同時音近一致＋領域吻合；若換一組上下文關鍵詞結果就變，視為未收斂

**量上限**：聚合後最多 30 個獨特名詞進查證（按出現段數×語境重要性排序，其餘直接 L3）；WebSearch 短音檔 ≤10 次、長音檔 ≤20 次；溢出必須回報統計、不得靜默截斷。
**修正套用**：以 `context` 子串定位段落、段內精確 match `term` 逐處 Edit；找不到→報告人工確認；絕不全檔字串替換。雙語對照版只改來源語行。
**查證報告**：逐 mapping 一行 `原詞 → 新詞 @ 位置（證據層級）`＋「考慮過的候選＋淘汰理由」（負面證據）＋溢出統計。
**回寫**：確認 mapping 寫回講者 terms 檔——provenance 獨立註解行在前、mapping 行保持純 `wrong→correct`（行內加 `#` 會被 srt parser 吃進 term，禁止）。
**不可驗證類**：會員 ID、暱稱、私人人名→永不搜尋，直接標註。
**收尾**：刪 `$WORK/_uncertain*.json`（保證 Step 4/4.5 輸入乾淨）。

### Step 3.9：標點正規化（deterministic，必跑）

LLM 整理（尤其分段 subagent）常在全形/半形標點間漂移，靠 prompt 不可靠，一律用腳本兜底：

```bash
# 中文散文：CJK 相鄰的半形 , : ; ? ! .（句點需前字元為 CJK）→ 全形
python3 "$SP_DIR/scripts/punct_normalize.py" "$WORK/<簡短名稱>_prose.md"
# 中英對照版：只動 CJK 佔比 > 0.3 的譯文行，來源語（英文）行原樣保留
python3 "$SP_DIR/scripts/punct_normalize.py" "$WORK/<簡短名稱>_prose.md" --mode bilingual
```

- 冪等；只轉換與 CJK 相鄰的半形標點——時間戳 `[00:12:34]`、URL、純英文句（`A, B` 兩側都是拉丁字元）天然不動。
- 跳過 code fence、`>` blockquote（meta 行）、YAML front matter。
- 在 Step 4 coverage 之前跑（時間戳前後跑都安全，但慣例放這裡）。

### Step 4：散文品質 gate（散文沒有 SRT 的機械不變量，需自己驗）

```bash
python3 "$SP_DIR/scripts/prose_coverage.py" --asr "$TRANSCRIPT_TXT" --prose "$WORK/<...>_prose.md" --json
```
檢查中文字數 coverage ratio（散文 / ASR）：
- ratio < 0.6 → WARN「可能漏聽或過度摘要」，回 Step 3 補。
- ratio > 1.3 → WARN「可能加料/過度潤稿」，回 Step 3 收。
- 0.6–1.3 → 通過（faithful 整理通常比 ASR 略短：刪語助詞）。
gate 只警示不阻斷，但 WARN 必須處理或向用戶說明。

**英文/對照分支的 coverage**：`prose_coverage.py` 只算中文字數，英文分支不適用。改用英文字數比對：prose 各區塊首行（來源語行）總字數 ÷ ASR 純文字總字數，門檻同 0.6–1.3（2026-07-16 三部英文片實測 0.94–1.00）。待固化為 `prose_coverage.py --lang en`。

### Step 4.5：段落時間戳（deterministic，預設開）

把逐字稿時間軸對齊到散文，每段開頭就地加 `[HH:MM:SS]　` 前綴。用 `$TRANSCRIPT_SRT`
（ASR 中文分支即 Breeze srt，時間軸細、錨點密；CC 路徑即人工字幕軌，斷句由人切、錨點更貼段落邊界）：

```bash
# 中文散文
python3 "$SP_DIR/scripts/prose_timestamp.py" "$TRANSCRIPT_SRT" "$WORK/<簡短名稱>_prose.md"
# 短片想用 [MM:SS]：加 --fmt ms

# 英文中英對照版：加 --bilingual（只戳英文行、中文譯文行原樣，尾端補硬換行讓英上中下）
python3 "$SP_DIR/scripts/prose_timestamp.py" "$TRANSCRIPT_SRT" "$WORK/<簡短名稱>_prose.md" --bilingual
```

- 演算法：8-gram 叢集錨定（非中毒游標）→ 單調骨架 → 相鄰錨點間按段落序內插 → 單調 clamp。**冪等**（已加戳可安全 re-run）。
- **`--bilingual`**：每空行分隔區塊只取**首行（來源語）**對齊加戳 + 尾端補 markdown 硬換行；其餘行（譯文）原樣保留。防呆：首行若中文為主 → 判結構畸形、跳過並 WARN（來源語應在上）。
- **fail-closed**：錨定覆蓋率 < 0.5（或零錨點）→ exit 2 **不寫**（多半是 srt 與 md 不對應）。確認無誤要硬寫用 `--force`。
- 輸出摘要 `段數/錨點/覆蓋率/首尾時間/非單調`；**覆蓋率應 > 0.6、非單調應為 0**，否則查。
- 標題（`#`）、前言（`>` blockquote / YAML front matter）、code fence 區塊不加戳。時間戳是大概值，**內容近乎重複的相鄰段可能共用時間戳**（對齊本質限制，不影響單調）。

### Step 4.6：epub（預設做；`--no-epub` 或用戶明說只要 md 才跳過）

由**已加戳的** md 產「段落帶時間戳的 epub 電子書」（包 pandoc）。**預設帶封面**（Books 首開第一頁即封面；無封面時 pandoc title page 在 Books 首開近乎空白、像壞掉）：

```bash
# 1) 取封面（YT 影片 → 縮圖；podcast → 節目/單集封面。yt-dlp 支援的平台同一招）
yt-dlp --skip-download --write-thumbnail --convert-thumbnails jpg -o "$WORK/cover" "<url>"
# YT 縮圖原生常是 webp，--convert-thumbnails jpg 需 ffmpeg（srt 環境已有）
# 純 RSS podcast：抓 episode/show artwork URL 下載存成 $WORK/cover.jpg
# 本地檔來源沒有封面 → 跳過，不帶 --cover

# 2) 產 epub
python3 "$SP_DIR/scripts/prose_to_epub.py" "$WORK/<簡短名稱>_prose.md" --cover "$WORK/cover.jpg"
# 預設輸出同目錄同名 .epub；title 取 md 第一個 # 標題；成功行含 cover=yes/no
```

- `--cover` 只收 jpg/png（Apple Books 相容性策略；webp 是合法 EPUB media type 但先轉檔）；驗 magic bytes、關係鏈（OPF cover-image ↔ spine 首項 wrapper）、temp+atomic replace，全 fail-closed exit 2。
- **前置頁已精簡**（0.6.1）：不產題名頁（`--epub-title-page=false`）、目錄 nav 移出 spine（Books 用自己的目錄 UI）。Books 翻頁模式封面後仍有**一頁**空白——閱讀器強制每章從右手頁開始（同實體書），內容層關不掉，屬正常。
- **拿不到封面不是錯**：不帶 `--cover` 照舊產無封面 epub，回報用戶即可（首開第一頁會是近空白 title page）。

- 時間戳前綴是段落內文，pandoc 原樣保留 → epub 每段 `<p>` 開頭即帶時間戳（結構同參考的 Allen 3Q2026 epub）。
- **章節目錄**：`--toc --split-level=2` 把 md 的 `## 標題` 切成獨立章節 + 產目錄。所以 Step 3 要在主題轉折插 `## [HH:MM:SS] 主題`，否則 epub 只有時間戳、沒有章節（2026-07-05 踩過：早期散文只有一個 `#` 標題 → 產出無章節單章 epub）。
- **fail-closed**：無 pandoc → exit 3（提示 `brew install pandoc`）；產出不良構 → exit 2。

### Step 5：交付 + 清理

- 把成品 `.md`（已加戳）＋ epub（預設有；跳過 Step 4.6 時無）交付（預設複製到 `inbox/`，或用戶指定位置）。
- 清理中間純文字：ASR 路徑清 `_breeze.txt`/`_vv.txt`/`_en.txt`；CC 路徑清 `_cc.txt` 與 `cc_probe_envelope.json`。兩者都清 `_uncertain*.json` 與 ASR 暫存。
- **CC 路徑額外清 `$WORK/audio.m4a`**——那是 Step 0.5 ④ 內容守門專用的暫存音檔，用完即無價值。
  ⚠️ 這與下一條的「原音檔」是**兩回事**：若用戶給的輸入本身就是本地音檔，那份是 canonical 來源，**不可刪**。只刪守門自己下載的那一份。
- **保留原音檔（用戶提供的來源）、`$TRANSCRIPT_SRT`（時間戳來源）、成品 .md / .epub**。

## 完成後回報
- 成品 .md 路徑（+ epub 路徑，若有）
- 輸入時長
- **`transcription source`**：`CC(<lang>)` 或 `ASR`
  - CC 時附：選了哪條軌與淘汰了誰、結構守門各項數值、內容守門三窗的 overlap
  - ASR 時附：引擎（Breeze + VV 是否都成功）、長音檔是否走切段；**若曾嘗試 CC 但落回，必須說明 reason**（不得靜默）
- coverage ratio + 任何 WARN
- 時間戳摘要（段數/錨點/覆蓋率/首尾時間）
- 名詞查證摘要（查證 N／修正 M／標註 K／溢出 O；有修正時附逐條 mapping＋證據層級）
- fidelity mode

## Output（持久化位置宣告）

- 成品短文 `.md`（已加段落時間戳）：`${SRT_DATA_DIR}/prose/<簡短名稱>/<簡短名稱>_prose.md`（`prose/` 可為指向 repo 外的 symlink，見 Step 0），並複製一份到 `inbox/`（或用戶指定路徑）。
- epub（預設）：同目錄 `<簡短名稱>_prose.epub`，一併交付（`--no-epub` 時不產）。
- 中間逐字稿產物：工作目錄內，Step 5 清理。**`$TRANSCRIPT_SRT` 保留為時間戳來源**——ASR 路徑是 `<檔名>.srt`／`<檔名>_en.srt`，CC 路徑是 `cc_probe.py` envelope 給的 `srt_path`。

## 邊界與限制
- **CC 路徑不是零 ASR**：仍需下載完整音檔 + 3 段 20–30 秒短 ASR 做內容守門。省的是完整雙路 ASR，不是全部。
- **CC 路徑的三道關卡都可能落回 ASR**，這是正常分支不是錯誤：候選軌語言不符、結構守門未過（截斷／稀疏／時間軸畸形）、內容比對未達門檻。落回時必須回報 reason。
- **內容守門的門檻仍是 provisional**：overlap 0.5、cue／字元密度、voiced 判準都只用少量樣本校準過。已知負向樣本只有「翻譯軌」一類（TED），forced／zh-CN／offset／濃縮軌尚未蒐集。
- **內容守門只看三個窗**：窗外的局部不符抓不到，這是取樣設計的固有限制。
- **繁簡差異靠 OpenCC 正規化**：mlx_whisper 對中文音檔輸出簡體、人工 CC 多為繁體，兩側不統一會讓合法字幕被誤拒（實測同句 overlap 僅 0.15）。opencc 不可用時對中文明確報錯，不靜默降級。
- **段落時間戳是大概值**：錨定段誤差數秒、內插段可能微飄，但全程單調不亂序，供對照影片足夠，非逐句字幕精度。覆蓋率過低會 fail-closed（見 Step 4.5）。
- **英文分支走 ASR 時**：本機單路 Cohere 優先，環境未設或失敗就退回帶反幻覺旗標的 Whisper（無雙路交叉比對；見 Step 1 英文分支，跑完必掃尾段）。**走 CC 時不適用**——那些旗標是 ASR fallback 專屬，命中英文候選軌就整段跳過。中英對照為**個人研讀用途**（公開內容的私用轉錄/翻譯），成品加註勿轉散布。
- **`--bilingual` 對齊只對每區塊首行（來源語）**，結構契約是「來源語一行在上、譯文一行在下」；譯文行不對齊不加戳，首行若中文為主會被判畸形跳過。
- **epub 需 pandoc**（`brew install pandoc`）；無 pandoc 時 epub fail-closed（回報並提示安裝），不影響 .md 產出。
- 純音檔跳過任何畫面/投影片處理（本技能本來就不做 caption）。
- 不做 speaker diarization（多人只在 ASR 明顯輪流時分段）。
- 極短音檔（< ~30 秒）避免過度分段與過度潤稿。
- 重用 srt ASR；srt 的 ASR 腳本/路徑變動時，依 Adapter Contract 同步。
- 本地模式（`--local`，Step 3b）v1 僅短音檔；fail-closed 不自動上雲；預設 gemma4:26b，可用 `SPEECH_TO_PROSE_LOCAL_MODEL` 覆寫。潤飾深度略遜雲端，要最精的整理用預設雲端模式。
- 需要**講者分離（diarization）/ 結構化摘要 / 高光 / 帶逐句時間軸的逐字稿** → 用 `podcast-digest`（本技能刻意不做 diarization、只給段落級大概時間戳而非逐句時間軸；本技能的「中英對照」是 faithful 逐段翻譯散文，非結構化摘要——兩者是協作不是替代）。
- **名詞查證（Step 3.5）是有界的**：上限內查不完的落〔註〕不硬修；帶假設搜尋（把猜測放進 query）被明文禁止——內部交叉比對（L0）優先於一切外部搜尋。
- 是「忠於原話的整理」，不是逐字法律級 transcript、也不是摘要。
