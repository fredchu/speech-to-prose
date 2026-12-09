# speech-to-prose

> Turn a recording/video/YouTube into a **faithful Traditional-Chinese prose write-up** — not SRT subtitles, but with a per-paragraph approximate timestamp, a timestamped EPUB with cover by default, and automatic **bilingual (source + Chinese) output for non-Chinese audio**. A [Claude Code](https://claude.com/claude-code) skill.
> 把錄音／影片／YouTube 轉成**忠於原話的繁體中文整理短文**——不是 SRT 字幕，但每段開頭帶大概時間戳、預設輸出帶時間戳與封面的 EPUB，英文（非中文）影音則**自動產中英對照版**。一個 [Claude Code](https://claude.com/claude-code) skill。

**[English](#english) · [繁體中文](#繁體中文)**

---

## English

### What it does

Sibling skill to [`srt`](https://github.com/fredchu/srt-skill). Where `srt` produces per-cue timecoded SRT subtitles through a heavy correction pipeline, `speech-to-prose` produces **flowing prose** that stays faithful to the speaker's original wording and paragraphs — light cleanup only (punctuation, ASR typo/English fixes, paragraphing, filler removal). No summarizing, no rewriting.

Pipeline (Chinese audio): transcript source selection (CC-first, see below) → LLM prose integration (faithful fidelity) → noun verification pass → prose coverage gate → per-paragraph timestamp alignment → `.md` + EPUB (default on). When no usable caption track exists, the transcript comes from dual-ASR (Breeze + VibeVoice, cross-referenced for terms/English).

**CC-first: use the source's own captions when they hold up** (default, YouTube input): a human-uploaded caption track already has the terms and English right, so a full dual-ASR run is wasted work. Every YouTube URL is probed for candidate tracks first, but a candidate is only adopted after three gates, and failing any of them falls back to ASR quietly — captions are an accelerator, ASR is the correct path.

The probe reads yt-dlp's `subtitles` field only, never `automatic_captions`: machine transcription is no better than local ASR, and its enumeration varies by player client (the same video listed 160 languages via `--list-subs` and zero via `-J`), so an empty value there proves nothing. Even `subtitles` is only a *candidate set* — yt-dlp's criterion is just `kind != 'asr'`, which admits translation tracks, forced tracks, and tracks belonging to a non-primary audio track.

- **Track selection + structural gates** (`scripts/cc_probe.py`): exact BCP-47 match before same-family fallback; tail/head coverage, cue density, character density and timeline validity measured on a start-sorted view. Accepted tracks are published normalized — cues stable-sorted by start time with timing lines and body lines preserved verbatim, so downstream text extraction and timestamp alignment never see file-order artifacts.
- **Content gate** (`scripts/cc_verify_windows.py`): structural checks cannot tell whether the captions match the *audio*. A translation track, a condensed highlight track or a globally offset track passes all of them, and the prose coverage gate can't catch it either (the prose is generated from the captions, so the ratio is ~1 by construction). Three windows are sampled from head/middle/tail, each transcribed with a short ASR run and compared to the captions in the same time range by directional containment. Chinese is canonicalized through OpenCC first, because Whisper emits Simplified for Mandarin audio while uploaded tracks are usually Traditional.

CC-first is **not zero-ASR**: the content gate still needs the full audio plus three 20-30s transcriptions. It replaces a full dual-ASR pass, not all of it. The completion report always states `transcription source` (`CC(<lang>)` or `ASR`), and must give the reason whenever a candidate was found but rejected.

**Per-paragraph timestamps** (default on): each paragraph is prefixed with an approximate `[HH:MM:SS]` aligned to the ASR timeline via monotonic n-gram anchoring + interpolation (`scripts/prose_timestamp.py`), so you can jump back to the video. Fail-closed when alignment coverage is too low.

**Noun verification pass** (Step 3.5): proper nouns that contradict their context (companies, tickers, people, jargon) are collected during integration, then verified through four evidence layers — whole-transcript phonetic cross-reference first (`scripts/noun_xref.py`: same entity is usually mentioned more than once and mis-recognized differently each time), local sources, then neutral web search with the model's guess barred from queries (hypothesis-driven search confirms itself). Unresolved nouns stay marked `〔註：…〕` rather than guessed. Confirmed fixes are applied per-occurrence and fed back into the speaker glossary.

**EPUB with cover** (default on; `--no-epub` to skip): a timestamped-paragraph e-book via pandoc (`scripts/prose_to_epub.py`). `--cover <img>` embeds a cover image — YouTube thumbnail for videos, show/episode artwork for podcasts — so e-readers (e.g. Apple Books) open on a real cover page instead of a near-blank title page. jpg/png only (reader compatibility), validated fail-closed: magic-byte signature, container→OPF→spine relationship chain, temp-file build with atomic replace (a failed build never clobbers an existing EPUB). Front matter is trimmed for Apple Books' recto-start pagination: no title page, nav kept out of the spine (Books builds its own TOC from the manifest), so reading flow is cover → chapter 1 with a single unavoidable blank verso after the cover — same as a print book. `--split-level 1` keeps the whole piece as one chapter and uses `##` sections only as TOC anchors (handy for single podcast episodes); the default `2` makes each `##` section its own chapter. Section anchors are ASCII (`section-1`…) because some readers normalize CJK anchors into identical underscores and collide.

**Read-along subtitles** (`scripts/prose_to_vtt.py srt prose.md`): splits the finished prose into sentences and times each one against the transcript SRT, writing WebVTT whose text is exactly the book text — what read-along readers need, since they highlight by matching subtitle text inside the book. Prints a match ratio; low ratios mean the prose and SRT do not correspond.

**Bilingual for non-Chinese audio** (default): Local English audio is transcribed with Cohere Transcribe 2 when configured, otherwise Whisper large-v3 (mandatory anti-hallucination flags) and rendered as a **source-on-top / Traditional-Chinese-below** bilingual document, timestamped per paragraph (`prose_timestamp.py --bilingual`). This is for personal study; don't redistribute copyrighted material.

**Punctuation normalization** (deterministic, mandatory): Chinese prose gets fullwidth punctuation throughout; bilingual documents keep halfwidth on English source lines and normalize only the Chinese translation lines (`scripts/punct_normalize.py`, `--mode bilingual`). Only halfwidth punctuation adjacent to CJK characters is converted, so timestamps, URLs and pure-English sentences are naturally untouched; idempotent. Exists because LLM subagents drift between punctuation styles across segments — the script backstops the prompt contract.

### Why a separate skill

Prose has fewer mechanical invariants than SRT, so omission and over-editing are harder to detect. It needs its own quality gate (`scripts/prose_coverage.py`) and a pinned **fidelity mode** (default: faithful, not summary) so the LLM doesn't silently normalize away the original voice. It reuses `srt`'s ASR via a documented adapter contract instead of duplicating it.

### Requirements

- The [`srt`](https://github.com/fredchu/srt-skill) skill (provides the ASR backends: Breeze via `subtitle.sh`, VibeVoice). MLX / Apple Silicon for local ASR.
- Python 3, `ffmpeg`. See `srt`'s README for the ASR stack.
- Optional local English ASR: set `SRT_COHERE_PYTHON` to an isolated Python with a compatible `mlx-audio`, and `SRT_COHERE_MODEL` to a Cohere Transcribe 2 model directory (config.json + safetensors). Add the Whisper executable directory to `PATH` first (commonly `export PATH="$HOME/.local/bin:$PATH"`), then run `python3 scripts/transcribe_en.py input.wav` (WAV input); it produces `input_en.srt` using English verbatim mode and no prompt. Missing/broken environments or failed inference print a reason and automatically fall back to `mlx_whisper` with `--condition-on-previous-text False --hallucination-silence-threshold 2`. Non-WAV input is diagnosed before loading Cohere and falls back. English cues prefer sentence endings, with roughly 100-character / 6-second soft targets and an 8-second hard limit; numbers, URLs and word boundaries are preserved. Empty Cohere results deliberately fall back too, since silence cannot be distinguished from missed speech from text alone: the original Whisper anti-hallucination flags remain, but inspect silence/tails for hallucinations. If Whisper is unavailable, the entry reports a clear error and exits nonzero. No packages are installed automatically. Cloud RunPod/Vast and accepted-caption paths bypass this local-only entry.
- `mlx-whisper` (Whisper large-v3) for local English fallback, and for the CC content gate's window sampling.
- `yt-dlp` — track probing and audio extraction for YouTube input.
- `opencc` — Simplified/Traditional canonicalization in the CC content gate. Without it the gate fails loudly on Chinese rather than silently degrading.
- `pandoc` — for the default EPUB output (skipped gracefully with `--no-epub`).

### Install

```bash
git clone <repo-url> ~/dev/speech-to-prose
ln -sfn ~/dev/speech-to-prose ~/.claude/skills/speech-to-prose   # Claude Code
ln -sfn ~/dev/speech-to-prose ~/.codex/skills/speech-to-prose    # Codex CLI
```

Invoke with phrases like 「整理成短文」「把錄音整理成文章」「不要做字幕」「最接近原話」.

### Tests

```bash
pytest test/                              # prose pipeline tests
python3 scripts/tests/test_noun_xref.py   # noun cross-reference scanner (stdlib, no pytest)
```

### License

MIT.

---

## 繁體中文

### 這是什麼

[`srt`](https://github.com/fredchu/srt-skill) 的姊妹技能。`srt` 產出帶逐句時間軸的 SRT 字幕、走重型校正管線；`speech-to-prose` 產出**流暢散文**，忠於講者原始用詞與段落——只做輕度清理（補標點、修 ASR 錯字/英文、分段、刪語助詞），不摘要、不改寫。

流程（中文影音）：逐字稿來源選擇（CC 優先，見下）→ LLM 散文整理（faithful 模式）→ 名詞查證 pass → 散文品質 gate → 段落時間戳對齊 → `.md` + EPUB（預設開）。沒有可用字幕軌時，逐字稿來自雙路 ASR（Breeze + VibeVoice，交叉比對術語/英文）。

**CC 優先：來源自帶的字幕通過驗證就採用**（預設，YouTube 輸入）：人工上傳的字幕軌本來就把術語與英文寫對了，再跑一輪完整雙路 ASR 是白工。所以每個 YouTube 連結都會**先探候選軌**，但候選要過三道關才採用，任一關不過就安靜落回 ASR——字幕只是加速，ASR 才是正確路徑。

探測只讀 yt-dlp 的 `subtitles`、**不讀 `automatic_captions`**：機器聽寫的品質不會比本地 ASR 好，而且它的枚舉會隨 player client 變動（同一支影片 `--list-subs` 列 160 種語言、`-J` 回 0），拿它的空值推論「沒字幕」是錯的。就算是 `subtitles` 也只是**候選集**——yt-dlp 的判準僅是 `kind != 'asr'`，翻譯軌、forced 軌、對應非主音軌的字幕都會混在裡面。

- **選軌 + 結構守門**（`scripts/cc_probe.py`）：exact BCP-47 比對優先於同族 fallback；頭尾涵蓋、cue 密度、字元密度、時間軸合法性一律在依起始時間排序的視角上計算。通過的軌會**正規化後才發布**——cue 依起始時間 stable sort，時間行與內文行逐字保留，讓下游的文字抽取與時間戳對齊不會看到檔案順序的雜訊。
- **內容守門**（`scripts/cc_verify_windows.py`）：結構檢查看不出字幕是否**對應音訊**。翻譯軌、精華濃縮軌、整體位移軌全都能通過，而散文品質 gate 也抓不到（散文本來就由字幕生成，比值必然接近 1）。所以另抽頭中尾三個時間窗，各跑一次短 ASR，與同時間範圍的字幕做方向性 containment 比對。中文先經 OpenCC 正規化，因為 Whisper 對中文音檔輸出簡體，而上傳的字幕多半是繁體。

CC 路徑**不是零 ASR**：內容守門仍需完整音檔加三段 20-30 秒的辨識。它取代的是完整雙路 ASR，不是全部。完成回報一律標明 `transcription source`（`CC(<lang>)` 或 `ASR`），且找到候選卻拒收時必須說明原因。

**段落時間戳**（預設開）：每段開頭加對齊 ASR 時間軸的大概 `[HH:MM:SS]`，用單調 n-gram 叢集錨定 + 內插（`scripts/prose_timestamp.py`）方便跳回影片；覆蓋率過低時 fail-closed 不寫。

**名詞查證 pass**（Step 3.5）：整理時收集「與上下文矛盾的專有名詞」（公司、ticker、人名、術語），走四層查證——全文音近變體交叉比對優先（`scripts/noun_xref.py`：同一實體通常被提到多次、每次錯法不同）、本地資源、再來才是中性網路搜尋（**禁止把猜測放進 query**，帶假設搜尋只會自我證實）。查不動的保留〔註：…〕不硬改；確認的修正逐處套用並回寫講者術語表。

**帶封面 EPUB**（預設開；`--no-epub` 跳過）：由帶時間戳的散文經 pandoc 產電子書（`scripts/prose_to_epub.py`）。`--cover <img>` 嵌入封面——YT 影片用縮圖、podcast 用節目/單集封面——電子書閱讀器（如 Apple Books）首開第一頁就是封面，不再是近乎空白的 title page。只收 jpg/png（閱讀器相容性），fail-closed 驗證：magic bytes 簽名、container→OPF→spine 關係鏈、temp 檔建置 + atomic replace（建置失敗絕不毀掉既有 EPUB）。前置頁已針對 Apple Books 的右手頁分頁精簡：不產題名頁、目錄 nav 移出 spine（Books 用 manifest 自建目錄 UI），閱讀流為「封面 → 第一章」，封面後僅剩一頁閱讀器強制的空白（同實體書）。`--split-level 1` 讓整篇一章、`##` 小節只當目錄錨點（單集 podcast 適用）；預設 `2` 是每個 `##` 一章。小節錨點用英數（`section-1`…），因為部分閱讀器會把中文錨點正規化成等長底線而撞名。

**跟讀字幕**（`scripts/prose_to_vtt.py srt prose.md`）：把整理好的散文切句，用逐字稿 SRT 的時間軸對出每句時間，輸出文字與書上**一字不差**的 WebVTT——跟讀閱讀器是拿字幕文字到書裡比對來標字，所以不能直接用 ASR 原文。會印出吻合率，偏低代表散文與 SRT 對不上。

**英文（非中文）影音預設產中英對照版**：本機英文優先用 Cohere Transcribe 2（設定 `SRT_COHERE_PYTHON` 與 `SRT_COHERE_MODEL`；verbatim、不傳提示詞），未設定或失敗自動退回 Whisper large-v3（**原反幻覺旗標保留**），並印出原因。雲端與人工字幕跳過邏輯不變。辨識後，排成**來源語在上、繁中翻譯在下**、每段帶時間戳的對照文件（`prose_timestamp.py --bilingual`）。屬個人研讀用途，勿散布受著作權保護內容。

**標點正規化**（deterministic，必跑）：中文散文一律全形標點；對照版英文來源行維持半形、只正規化中文譯文行（`scripts/punct_normalize.py`，`--mode bilingual`）。只轉換與 CJK 相鄰的半形標點——時間戳、URL、純英文句天然不動；冪等。存在的原因：分段派 LLM subagent 時各段標點風格會漂移，腳本兜底、不靠 prompt 約定。

### 為什麼獨立成技能

散文沒有 SRT 的機械不變量，漏聽與過度潤稿更難偵測，所以需要自己的品質 gate（`scripts/prose_coverage.py`）與釘死的 **fidelity mode**（預設 faithful、非 summary），避免 LLM 默默正規化掉原始語感。ASR 透過文件化的 adapter contract 重用 `srt`，不複製程式碼。

### 需求

- [`srt`](https://github.com/fredchu/srt-skill) 技能（提供 ASR 後端：Breeze `subtitle.sh`、VibeVoice）。本地 ASR 需 MLX / Apple Silicon。
- Python 3、`ffmpeg`。ASR 技術棧見 `srt` 的 README。
- `mlx-whisper`（Whisper large-v3）：本機英文 Cohere 未設定或失敗時的備援，CC 內容守門的時間窗取樣也用它。Cohere 使用獨立 Python 與模型目錄，設定方式見上方英文說明；先將 Whisper 執行檔目錄加入 PATH（常見為 `export PATH="$HOME/.local/bin:$PATH"`），再跑 `python3 scripts/transcribe_en.py input.wav`（WAV 輸入），產出 `input_en.srt`。空結果（包含純靜音）刻意退回帶原反幻覺旗標的 Whisper，避免把漏辨識誤認為無語音；靜音與尾段仍須檢查幻覺。
- `yt-dlp`：YouTube 輸入的候選軌探測與音檔抽取。
- `opencc`：CC 內容守門的繁簡正規化。缺它時對中文明確報錯，不靜默降級。
- `pandoc`：預設 EPUB 輸出需要（`--no-epub` 時可省）。

### 安裝

```bash
git clone <repo-url> ~/dev/speech-to-prose
ln -sfn ~/dev/speech-to-prose ~/.claude/skills/speech-to-prose   # Claude Code
ln -sfn ~/dev/speech-to-prose ~/.codex/skills/speech-to-prose    # Codex CLI
```

觸發詞：「整理成短文」「把錄音整理成文章」「不要做字幕」「最接近原話」。

### 測試

```bash
pytest test/                              # 散文管線測試
python3 scripts/tests/test_noun_xref.py   # 名詞交叉比對掃描器（純標準庫，不需 pytest）
```

### 授權

MIT。
