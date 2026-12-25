# F1 比赛工程师语音蒸馏与 GRIDMIND 风格接入标准作业流程（SOP）

> **给下一位执行 AI 的话**：
> 这份文档是**照做手册**，不是讨论稿。不要重新设计架构，不要改动用户已有的提示词与规则护栏，不要临时去试未经文档验证的捷径。
> 按顺序从第 0 节走到第 8 节即可把**任意一位 F1 比赛工程师**（如 GP、Will Joseph、Peter Bonnington 等）在任意赛季公开电台里的声音蒸馏成 GRIDMIND `/styles` 页面里的可切换对话风格。
> 本文所有路径、参数、阈值和命令均已在本项目（GRIDMIND v1.2.3+）实际跑通验证。
>
> **v1.5.0 实战修订（2026-12-25）**：先加读 [第 10 节](#10-v150-实战修订从真实翻车提炼的强制检查)。人名归属必须以当年权威名单为准，不能从通道车号或口头禅猜；换人/纠正归属时不要复用旧工程师文案；高噪口音下可靠金句可以少于 60 条，但绝不凑数；用户要求“不提及原车手姓名”时必须同时处理模型可见文本、流式/mock/TTS、真试跑与真实原声 MP3；扩展多工程师多版本、脚本扫描与旧测试硬编码的坑也一并记录在此。

---

## 0. 流程速览（一共 9 步）

| 步骤 | 做什么 | 产物（全部在 `.cache/` 内，不进 Git） | 对应命令/文件 |
|---|---|---|---|
| 1 | 填 7 个参数卡、查目标车手的 `driver_number` | 参数卡 | 见第 2 节 |
| 2 | 拉 OpenF1 无线电清单并下载官方 MP3 | `<corpus>/manifest.json`、`<corpus>/audio/...mp3` | `tools/gp_style/fetch_corpus.py` |
| 3 | Silero VAD 切人声 + CAM++ 声纹聚类 + Whisper 分轮转写 + 韵律提取 | `<corpus>/turns_clustered.json` | `tools/gp_style/build_dataset.py` |
| 4 | 人工确认哪一簇是目标工程师 → 精筛、清晰度分流、出韵律报告与人工校对页 | `<corpus>/refined/*`、`<corpus>/manual_review/index.html` | `tools/gp_style/refine_corpus.py` |
| 5 | 你（AI）亲自通读干净语料并去脏、打捞漏句；把模糊长片段交给用户人工转写（可选、不阻塞） | 审读后的金句集合 | 见第 5 节 |
| 6 | 编写风格文件、注册进 `STYLE_REGISTRY`、补 mock 分支（可选补音色跟随） | `pitwall/styles/<slug>.py` | 模板见第 6 节 |
| 7 | 全量测试、真实 API 试跑（含诱导违规测试）、隔离服务+无头 Edge 截图 | 测试与验收报告 | 见第 7 节 |
| 8 | 更新 README 与版本号、敏感信息扫描、显式暂存、推送 GitHub | 远端 `main` 新提交 | 见第 8 节 |
| 9 | （可选，用户明确要时）人工校对合并回语料后二次蒸馏 | `<corpus>/refined/manual_gp_additions.json` | `tools/gp_style/apply_manual_review.py` |

---

## 1. 不可逾越的硬约束（违反任意一条都算任务失败）

1. **绝不触碰用户的真实配置与密钥**
   - 用户本地真实配置在 `data/config.json`（内有明文 `llm_api_key` 等）。所有测试服务必须用**复制到 `.cache/` 的临时配置**（见第 7 节 `m.Config = lambda: _C(tmp_path)` 写法）。
   - **绝不把 API Key 打印到终端、写进日志、放进测试断言或提交进 Git。** 测试脚本里只允许打印 `bool(cfg.get("llm_api_key"))`。
2. **绝不改变 GRIDMIND 的安全与规则底座**
   - 风格层**只决定“怎么说”（口吻、节奏、句长、术语、情绪表达）**，**绝不改变“说什么”（遥测事实、2025 规则、只建议不代操、直接提问必答）**。
   - 禁止改动 `pitwall/ai/rules.py` 里的 `RULES_KNOWLEDGE_2025` 和护栏判断逻辑。
   - `build_style_block` 会把风格层作为独立 `system` 消息放在 `RULES_KNOWLEDGE_2025` 之后，保持这一顺序。
3. **清晰度分流铁律（用户已明确要求）**
   - 转写不可靠/模糊（低置信度、幻听循环、乱码、串话）的片段：**时长 `< 3.0` 秒直接弃用**；**时长 `>= 3.0` 秒**放进离线人工试听校对网页交给用户。
   - 人工校对**可选且不阻塞交付**：先把高质量机器+人工核读语料做出来交付，用户之后有空再校对，提供一键合并命令。
4. **版权、隐私与磁盘/网络边界**
   - 原始完整 MP3、完整逐字转写 JSON、声纹模型只放 `.cache/` 与 `models/`（已在 `.gitignore`），**绝不推 GitHub**。
   - 风格文件里只放：蒸馏后的风格规则、真实统计数字、少量改写示例（`sample_dialogues` / `exemplars`）和简短出处参考。如果用户要求“原声回放”模式，只能打包少量经筛选无误导人名/圈数的极短片段（参考 GP 方案：30 段约 0.57 MB），并在 README 注明版权归 FOM 所有。
   - **不做声纹克隆**（不克隆真人声音模型；语音播报用通用男声/女声 Piper 模型调音高与语速来贴近人物气质）。
   - 累计下载远低于 50 GB（典型单工程师一个赛季正赛+排位赛音频仅 30–100 MB），不做全盘扫描，不改 DNS/代理/防火墙，只访问 `api.openf1.org`、`livetiming.formula1.com`、`github.com`、`huggingface.co`/`hf-mirror.com`、PyPI/阿里镜像等 HTTPS 地址。
5. **提交纪律**
   - 禁止 `git add .` 一把梭；必须**显式列出文件** `git add -- ...`，推送前跑第 8 节密钥与路径扫描脚本。
   - 本仓库 `core.autocrlf=false`：**用 `edit` 工具修改文本**（保留 LF）。用 Python 批量写文件时必须写 `open(..., newline="\n")` 或 `Path.write_bytes(text.replace("\r\n","\n").encode("utf-8"))`，否则会制造整文件 CRLF diff 噪音。

---

## 2. 第 1 步：填写参数卡并查 `driver_number`

### 2.1 参数卡（开工前先在思考里把这张表填死）

| 变量 | 含义 | GP 示例（已跑通的真实值，可作默认参照） |
|---|---|---|
| `YEAR` | 赛季年份 | `2025` |
| `DRIVER_NUM` | 目标工程师所服务的**车手车号**（目标工程师说话只会在他负责的车手通道上） | Verstappen = `1` |
| `ENG_EN` | 目标工程师英文名（给 Whisper 上下文用） | `Gianpiero Lambiase (GP)` |
| `DRV_EN` | 该车手英文名 | `Max Verstappen` |
| `ENG_LABEL` | 校对页显示的工程师短名 | `GP` |
| `DRV_LABEL` | 校对页显示的车手短名 | `Max` |
| `TEAM_EN` | 车队英文名 | `Red Bull Racing` |
| `CORPUS` | 本地语料目录（相对仓库根目录，**必须在 `.cache/` 下**） | `.cache/gp_corpus`（新工程师用 `.cache/f1_style_<slug>`） |
| `STYLE_ID` | 风格注册 ID（小写字母/数字/下划线） | 中文版 `gp_lambiase` / 英文版 `gp_lambiase_en` |
| `SHORT_LABEL` | 主界面电台栏小标签（≤6 个汉字最佳） | `GP 风格` / `GP 英文风格` |

**怎么查目标车手的 `driver_number`**（例如 2025 年查 Lando Norris）：

```powershell
.\.venv\Scripts\python.exe -X utf8 -c "import urllib.request,json; r=json.load(urllib.request.urlopen('https://api.openf1.org/v1/drivers?session_key=latest&full_name~Norris', timeout=30)); print([(x.get('full_name'), x.get('driver_number'), x.get('session_key')) for x in r])"
```

如果 `session_key=latest` 跨赛季查不到对应年份，先用 `/v1/sessions?year=<YEAR>&session_name=Race` 拿当年任意一个 `session_key` 替换 `session_key=latest` 再查 `/v1/drivers`。

### 2.2 本地环境自检（30 秒）

```powershell
# 在仓库根目录执行
.\.venv\Scripts\python.exe -X utf8 -c "import av, numpy, onnxruntime, faster_whisper; print('av', av.__version__, 'fw', faster_whisper.__version__)"
.\.venv\Scripts\python.exe -c "import onnxruntime as ort; print('campplus exists:', __import__('pathlib').Path('.cache/gp_corpus/models/campplus.onnx').exists())"
```

- 已有本地 Whisper：`models/whisper`（faster-whisper small int8，约 483 MB）。
- 声纹模型 `campplus.onnx`（约 29.6 MB）如果还没下载，第 3 步脚本会**自动下载**到工作区缓存目录，无需手动下载。

---

## 3. 第 2～3 步：下载音频 → 声纹聚类与转写

### 3.1 第 2 步：抓取清单并下载全部 MP3（约 3～6 分钟）

把下面 `<...>` 换成参数卡里的值，整段复制到 PowerShell 运行：

```powershell
.\.venv\Scripts\python.exe -u -X utf8 tools\gp_style\fetch_corpus.py `
  --season <YEAR> `
  --driver-number <DRIVER_NUM> `
  --corpus-dir "<CORPUS>" `
  --session-names "Race,Qualifying,Sprint,Sprint Qualifying"
```

**参数说明与注意事项：**
- `--session-names` 默认 `"Race,Qualifying,Sprint,Sprint Qualifying"`（正赛与排位赛全 24 站 + 同一批 GP 周末的冲刺场次作为补充）。如果用户只要正赛和排位赛，严格用 `"Race,Qualifying"` 即可；保留冲刺场次能显著增加电台语料，但最终文档里**必须写清场次数**（例如 24 正赛+24 排位，另含 12 场同周末冲刺相关场次，共 60 场）。
- 脚本已内置：
  - `safe_url()`：对含非 ASCII 字符（如 `São Paulo` 的 `ã`）的 URL 自动 percent-encode（未修这个会报 `UnicodeEncodeError: 'ascii' codec...`）；
  - UTF-8 stdout/stderr（防 Windows GBK 控制台打印 `ã` 崩溃）；
  - 断点续跑：每一场清单存在 `<CORPUS>/parts/<session_name>_<key>.json`，中断后重跑自动复用；MP3 已存在且 >1KB 自动跳过。
- OpenF1 清单接口较慢（每次约 2–6 秒），`--workers` 默认 4，不要手动调到 10 以上（会触发 429 限流）。部分场次排位赛没有目标车手的无线电（返回 `clips=0`）**是正常的**，不是 bug。
- 预期体量参考（Verstappen 2025 实测）：48 场正赛+排位赛有 147 条；加上同周末 12 场冲刺相关场次共 60 场、168 条 MP3、约 31.7 MB。**FOM 公开电台是挑选播出的，不是车队全部通信**，条数偏少不等于抓漏了。若怀疑过滤有误，可用未加 `driver_number` 的接口核对文件名前缀（如 `MAXVER01_1_...` 中的 `_1_` 是否等于 `driver_number`）。

### 3.2 第 3 步：VAD + 声纹聚类 + 分轮转写 + 韵律提取（约 10～25 分钟）

在后台任务里跑（方便同时编写风格代码）：

```powershell
.\.venv\Scripts\python.exe -u -X utf8 tools\gp_style\build_dataset.py `
  --corpus-dir "<CORPUS>" `
  --engineer-name "<ENG_EN>" `
  --driver-name "<DRV_EN>" `
  --team-name "<TEAM_EN>" `
  --cpu-threads 8
```

**这一步已经在脚本里固定好、不要改的参数：**
- 解码：用 PyAV 手动解码成 16kHz 单声道 `float32`（**不要用 `faster_whisper.decode_audio`**，它会传 `metadata_errors` 参数给 PyAV 19，报 `TypeError`）。
- Silero VAD：`threshold=0.5, neg_threshold=0.35, min_speech_duration_ms=180, max_speech_duration_s=20, min_silence_duration_ms=320, speech_pad_ms=100`。
- 声纹嵌入：CAM++ ONNX（输入 `x` `[1,T,80]` fbank），对 `>6s` 的 VAD 段按约 3.5s 切子段算嵌入。
- 聚类：对 `>=1.2s` 的子段做 2 类余弦 KMeans（`seed=7, restarts=30`），再把同一文件内相邻同簇、`gap <= 0.75s`、合并后 `<=30s` 的片段并成候选轮次；最大相似度 `<0.18` 的单列为 `OTHER_*`。
- 转写：本地 `models/whisper`（`int8`, `beam_size=5`, `temperature=0.0`, `condition_on_previous_text=False`，带 F1 词表 prompt），每个候选轮次单独转写，并逐条落盘到 `<CORPUS>/turns_parts/*.json`（断点续跑不重复算）。
- 同时计算每轮韵律：时长、`n_words`、`wps`（词/秒）、`f0_med`/`f0_std`（75–300 Hz 自相关基频）、`rms`、`voiced_ratio`。
- 性能预期（Ryzen 7 5700X CPU）：声纹阶段约 20 秒；转写约 20～27 轮/分钟，332 个候选轮次约 14 分钟。**不要因为前 1 分钟只出了 20 轮就杀掉任务**，先看 `<CORPUS>/turns_parts/` 里 `.json` 文件数的增长。
- 跑完会打印 `[summary] C0`、`[summary] C1`、`[summary] OTHER segments` 以及各簇前 25 句样本和时长、中位 `wps`、`f0`。

---

## 4. 第 4 步：确认工程师声纹簇 → 精筛与清晰度分流

### 4.1 先读样本，指定哪一簇是工程师（不要盲信自动判断）

`refine_corpus.py` 的 `--eng-cluster auto` 靠英文工程师词频打分（适合英式英语体系，但口音或串话多时可能判反）。**必须人工看一眼 `build_dataset.py` 输出的 C0/C1 样本**，或者跑下面这条命令直接看每个簇的高置信句子：

```powershell
.\.venv\Scripts\python.exe -X utf8 -c "import json,pathlib; ts=json.loads(pathlib.Path(r'<CORPUS>\turns_clustered.json').read_text(encoding='utf-8')); [print(c, [t['text'] for t in ts if t['cluster']==c and t['avg_logprob']>-0.45 and t['n_words']>=4][:12]) for c in ('C0','C1')]"
```

判断口诀：
- **工程师簇**：出现 `Copy / Understood / box / gap / we are / we'll / push / stay / plan / tyre` 等对车手下达的指令。
- **车手簇**：出现 `my tyres / the car is / I can't / he forced me off / mate` 等对车队抱怨车辆或对手的话。
- GP 实测参照：GP 簇语速更快（约 3.3 词/秒 vs 车手 2.7），基频约 126–128 Hz。确认后假设工程师是 `C1`（若是 `C0` 就换成 `C0`），执行：

### 4.2 执行精筛、清晰度分流、生成人工校对页

```powershell
.\.venv\Scripts\python.exe -u -X utf8 tools\gp_style\refine_corpus.py `
  --corpus-dir "<CORPUS>" `
  --eng-cluster <C0或C1> `
  --eng-label "<ENG_LABEL>" `
  --drv-label "<DRV_LABEL>"
```

**这一步做了什么（已固化在脚本里，符合用户要求）：**
1. 重新计算每段语音对两个全局声纹质心的余弦相似度 `gp_sim`（目标工程师相似度）和 `ver_sim`（车手相似度）——避免只靠 KMeans 标签硬归类。
2. 不可靠判定（`text_unreliability`）满足任一即算模糊：
   - `avg_logprob < -0.72`；
   - 3-gram 重复率异常（unique trigram 占比 `<0.45` 且单词数 `>=7`——专门抓 `"Pa pa pa..."` 这类 Whisper 以虚高置信度 `-0.04` 输出的循环幻听）；
   - 典型幻听固定句（`thank you for watching`、`subscribe` 等）、超过 2 秒却只有 `thank you` 之类填充词、时长 `>=3.5s` 却不足 2 个词且低置信。
3. 对**所有**模糊轮次按时长分流：**`<3.0` 秒进 `discarded_short.json`（直接弃用）**；**`>=3.0` 秒进 `manual_review_needed.json`（交人工）**。
4. 干净工程师语料筛选：`cluster == 工程师簇` 且 `eng_sim >= 0.28` 且 `eng_sim >= drv_sim - 0.04` 且非模糊且 `n_words >= 2` 且 `avg_logprob >= -0.68`。
5. 自动配对同一段录音内的「车手说 → 工程师回」（间隔 `<=35s`，且中间没插别的干净句）与回应延迟 `response_lag_s`。

**产物位置（注意文件名保持兼容，别找错名字）：**
- `<CORPUS>/refined/gp_clean_turns.json` —— 干净工程师轮次（**文件名固定叫 `gp_clean_turns.json`，即使做的是别的工程师也叫这个**）。
- `<CORPUS>/refined/dialogue_pairs.json` —— 车手与工程师对话对。
- `<CORPUS>/refined/prosody_report.json` —— 实测韵律与统计指标（写进风格 `stats` 的唯一真实数字来源！）。
- `<CORPUS>/refined/discarded_short.json` —— 被弃用的短模糊片段。
- `<CORPUS>/refined/manual_review_needed.json` —— 留给你用户人工转写的长模糊片段。
- `<CORPUS>/manual_review/index.html` —— **纯本地离线试听校对网页**（音频以硬链接放在同级 `audio/` 里，不额外占硬盘，双击 HTML 即可播放，输入自动存 localStorage，支持导出 JSON/复制剪贴板）。

### 4.3 人工校对（可选，不阻塞交付）与合并

把 `<CORPUS>/manual_review/index.html` 路径交给用户，说明：每条选「谁在说」并填听到的原文，导出 JSON 后发给你或保存到本地。

**用户导出 JSON 后合并命令**（注意 JSON 里 `speaker` 字段的 `GP` 固定表示“目标工程师”，即使 `--eng-label` 写了别的名字也不用改合并脚本）：

```powershell
.\.venv\Scripts\python.exe -X utf8 tools\gp_style\apply_manual_review.py "<用户导出的JSON路径>" --corpus-dir "<CORPUS>"
```

合并结果写入 `<CORPUS>/refined/manual_gp_additions.json`（文件名同样固定叫这个），把里面文本追加进你的审读金句集合即可参与二次蒸馏。**首次交付不要停下等用户填校对页。**

---

## 5. 第 5 步：你（AI）必须亲自通读与去脏（不可省）

机器聚类再准也有三类脏数据，**只靠脚本阈值会污染风格规则**：

1. **串话轮次**：一句里后半段混了对方（例如 GP 的语料里出现 `"...No, it's really shit. OK, understood."` —— 中间那句抱怨是车手说的）。
2. **误判成工程师的车手问句**：例如 `"So, are we on a one-stop or a two-stop for the moment?"` 其实是车手在问工程师。
3. **严重错听的词**：如 `"Fill us on size, please, Max."`、`"Lomax"` 等明显 ASR 错听，不能拿来提炼原话。

同时，部分赛后冷却圈背景音嘈杂、欢呼重叠的**工程师金句会被聚类划到车手簇（`C0`）而漏掉**，需要打捞。

**执行动作（机械照做）：**

1. 用下面脚本把干净轮次和候选打捞句导出成两个文本文件供你 `read` 工具直接阅读（不要打印到被截断的管道里）：

```powershell
.\.venv\Scripts\python.exe -X utf8 -c @'
import json, pathlib, re
root = pathlib.Path(r'<CORPUS>')
refined = root / 'refined'
clean = json.loads((refined/'gp_clean_turns.json').read_text(encoding='utf-8'))
lines = []
for i, t in enumerate(clean):
    ctx = ('   <- 车手: ' + t['context_max']) if t.get('context_max') else ''
    lines.append(f"{i:03d} [{t['turn_id']}] ({t['dur_s']}s, lp={t['avg_logprob']}, {t['location']} {t['session_name']}) {t['text']}{ctx}")
(refined/'_review_clean_list.txt').write_text('\n'.join(lines), encoding='utf-8')

# Rescue candidates from non-clean turns that explicitly sound like engineer addressing driver or using team commands
allt = json.loads((root/'turns_clustered.json').read_text(encoding='utf-8'))
clean_ids = {t['turn_id'] for t in clean}
rescue = []
for t in allt:
    if t['turn_id'] in clean_ids or t['avg_logprob'] < -0.62: continue
    low = t['text'].lower()
    ws = low.split()
    if len(ws) < 3 or len(ws) > 45: continue
    if len(ws) >= 7 and len(set(' '.join(ws[i:i+3]) for i in range(len(ws)-2))) / (len(ws)-2) < 0.45: continue
    drv_complaint = any(k in low for k in ('my tyres', 'my tires', 'car is', "i can't", 'he forced', 'he pushed', 'brakes are', 'why did'))
    eng_mark = re.search(r"\b(max\b|copy|understood|box|push|let us know|we have|we are|we're|let's)\b", low)
    if eng_mark and not drv_complaint:
        rescue.append(f"[{t['turn_id']}] ({t['cluster']}, {t['dur_s']}s, lp={t['avg_logprob']}) {t['text']}")
(refined/'_review_rescue_list.txt').write_text('\n'.join(rescue), encoding='utf-8')
print('clean lines:', len(lines), 'rescue candidates:', len(rescue))
'@
```

2. 用 `read` 工具把 `_review_clean_list.txt` 和 `_review_rescue_list.txt` 全读一遍。
3. 手工挑出 **60～120 条 100% 确定属于目标工程师、句子通顺、语义明确**的原话作为你的“金句依据”。记录每句对应的 `turn_id`（方便写出处和再次核对）。
4. 真实统计数字：风格文件 `stats` 里的硬指标（语速 `wps`、每轮词数、短句占比、回应延迟 `response_lag_s`、基频 `f0_med`）**直接读 `<CORPUS>/refined/prosody_report.json` 如实引用**，或者基于你人工挑出的金句重新用 `numpy.median` 算一遍并在注释里说明口径。**不要编造语料规模或频率**：
   - 例如 2025 Verstappen 公开电台子集里 `undercut`、`box box`、`lift and coast` 实测原词出现次数为 0（高频出现的是 `box`、`push`、`copy`、`understood`、`gap`、`deg`）。用户若要求术语保留英文，把这些术语放进术语白名单即可，但**在 `provenance.note` 里如实写明**“undercut 等按需求保留，公开子集中高频原词为 box/push/copy/understood/gap/deg”，不要谎称某词在语料里高频出现。

---

## 6. 第 6 步：编写风格模块、注册、mock 与音色

### 6.1 选择风格类型与 `kind` 字段（二选一）

| 用户想要的风格 | `kind` 字段 | 语言表现 | `prompt_overlay` / `exemplars` 语言 |
|---|---|---|---|
| 中文为主、英文术语与口头禅点缀（类似 `gp_lambiase`） | `"tts_prompt"`（默认） | 中文短句为主，保留 `undercut`、`box box` 等英文 | `prompt_overlay` 中文写；`exemplars` 的 `driver`/`engineer` 用中文+英文术语写 |
| 纯英文蒸馏风格（类似 `gp_lambiase_en`） | `"english_original"` | 100% 自然英文（零汉字） | `prompt_overlay` 与 `exemplars` 全部用英文写（避免翻译腔） |

> 注：纯英文原版工程师（非人物蒸馏）用 `kind="english_original"` 的既有模式参照 `pitwall/styles/original_english.py`。
> `gp_audio_replay`（原声选段播放）是特殊模式，见第 6.6 节。

### 6.2 新建 `pitwall/styles/<slug>.py`（直接复制模板修改）

参考真实文件：`pitwall/styles/gp_lambiase.py`（中文）和 `pitwall/styles/gp_lambiase_en.py`（纯英文）。

字段定义在 `pitwall/styles/base.py`（`DialogueStyle` dataclass，所有字段如下，除必填外都有默认值）：

```python
"""<ENGINEER> distilled radio style for GRIDMIND (generated per docs/F1_ENGINEER_STYLE_DISTILLATION_SOP.md)."""
from __future__ import annotations

from .base import DialogueStyle

PROMPT_OVERLAY = """你现在切换为「<人物中文名 / 英文名> 无线电风格」。这一层只决定说话的口吻、句式、节奏和情绪表达；上方基础提示词、2025 规则基线、<race_state> 事实边界、只建议不代操与直接提问必答全部照旧有效，绝不被风格覆盖。你是模仿该风格的 AI 工程师，不要声称自己就是该工程师本人或引用“他当年真说过这句话”。

【语言】
- （中文风格写）整句用地道中文口语直接组织，以中文为绝对主体；undercut、overcut、box、push、DRS、ERS、VSC、SC、deg、stint、gap、window 等术语保留英文。不要括号双标注（不要写“进站（box）”）。口头禅（如 <经核实的口头禅>）可以保留但控制密度，每轮最多自然带出 1 个非术语类英文口头禅，绝不整句说英文。
- （纯英文风格改写）Speak ONLY in natural, crisp, spoken F1 English. NEVER output Chinese characters in your visible reply. Acronyms and terms (DRS, undercut, box, push, deg, stint) stay standard.

【节奏与句长（来自真实语音的实测韵律）】
- 填入你实测的数字（示例格式：语速中位 X 词/秒、句长中位 Y 词、Z% 不超过 W 词、回应间隔约 S 秒），并映射成中文/英文可执行的写作约束。
- 必须显式覆盖档位长度单位：<race_state> 里的目标字数可能写“汉字”，在此风格下按以下目标执行（示例）：
  * 精简：1 个短句，15–25 个汉字（或英文 4–14 词），只给动作与最关键的数。
  * 标准：1–3 个短句，25–55 个汉字（或英文 8–28 词），先结论/指令再一句关键依据。
  * 详尽：最多 3–5 个短句，不超过 80 个汉字（或英文 45–65 词），保持短句分段，不写长从句论文。

【典型场景打法】
1. 车手抱怨/骂车/质疑判罚：先一个短确认接住，不跟着骂也不讲道理说教，立刻拉回下一个可控动作或给硬气定心丸。
2. 进站/undercut/策略：第一句给明确指令或倾向，紧跟一句最关键的依据或 gap；最多一个条件式备选，不罗列“方案一二三”。
3. 罚时/赛道限制/让车：简短坚定、不讨论公平性；事实以遥测/赛会信息为准，不主动科普规则条文（只有车手明确问规则是什么时才解释）。
4. 安全车/VSC/红旗：关键词前置可短重复，紧跟具体动作（看仪表/delta/听我口令）。
5. 冷幽默/调侃：约占一到两成，仅在非安全紧急时刻用，不拿车手本人开涮。
6. 庆祝与肯定分两级：日常好圈点到为止；杆位/夺冠/高光时刻真诚升温、夸具体表现（允许感叹号，平时多用句号收束）。

【严格禁止】
- 禁止客服/AI 腔（“我理解你的感受”“作为你的工程师”“保持积极心态”“加油哦”）。
- 禁止括号旁白、动作描写、Markdown 列表或加粗，禁止向车手念出风格/档位/字数/示例等内部标签。
- 严格遵守上方固定 2025 规则底线与合规护栏；规则留在心里，日常不向车手复述条文。"""

EXEMPLARS = [
    # 准备 28～35 条，覆盖全部 scene 值。每条字段：scene, keywords, context, driver, engineer, (可选) featured, (可选) source_en
    {
        "scene": "pit_strategy",
        "keywords": ["进站", "undercut", "box", "窗口", "pit", "undercut now"],
        "featured": True,
        "context": "正赛出现干净进站窗口，讨论进站",
        "driver": "现在进站窗口怎么样？",
        "engineer": "进，这圈 box。窗口干净，出去直接 push。",
        "source_en": "原话语感参考：“<从核读金句里挑的真实英文短句>”",
    },
    # ... 其余场景
]

NEW_ENGINEER_STYLE = DialogueStyle(  # 建议同步把常量名改为风格专属名，如 NORRIS_ENG_STYLE
    id="<STYLE_ID>",
    name="<完整显示名>",
    short_label="<SHORT_LABEL>",
    english="<英文副标题>",
    tagline="<一句话简介>",
    description="<详细说明：数据来源赛季、正赛/排位场次覆盖与冲刺补充、处理方式、语言策略、非本人发言声明>",
    tags=("标签1", "标签2", "标签3"),
    kind="<tts_prompt 或 english_original>",
    prompt_overlay=PROMPT_OVERLAY,
    preview_lines=(
        "<不超过120字的试听句1>",
        "<不超过120字的试听句2>",
    ),
    sample_dialogues=(
        {
            "context": "<场景标题>",
            "driver": "<车手示例问话>",
            "engineer": "<工程师风格回答>",
            "source_en": "<真实出处说明或“风格提炼自...”，绝不伪造引用>",
        },
    ),
    exemplars=EXEMPLARS,
    stats={
        "语料覆盖场次": "<真实数字>",
        "语速特征（实测）": "<prosody_report.json 里的值>",
        "句长分布（实测）": "<prosody_report.json 里的值>",
        "接话延迟（实测）": "<prosody_report.json 里的值>",
    },
    provenance={
        "note": "<公开电台选播偏差说明、哪些是原话高频词、版权声明、非本人发言声明>",
        "terms_note": "<术语白名单与朗读声线说明>",
    },
    tts_preview_text="<默认试听那句>",
)
```

### 6.3 `exemplars` 的 `scene` 只能取以下 9 个枚举值（写错会导致检索不到）

`pitwall/styles/__init__.py` 的 `_detect_scene` 只会返回这些值（支持中英文关键词）：

| `scene` 值 | 典型触发词（中英文都已内置） |
|---|---|
| `qualifying` | 排位、Q3、飞驰圈、出场圈、qualifying、out lap、flying lap |
| `sc_vsc` | 安全车、VSC、红旗、safety car、red flag、virtual safety |
| `mistake_contact` | 碰撞、失误、锁死、冲出、spin、crash、contact、lock-up、forced me off |
| `pit_strategy` | 进站、box、undercut、overcut、pit window、pit stop |
| `tyre_management` | 轮胎、磨损、抓地、deg、tyre、tire、graining |
| `wet_weather` | 雨、湿地、rain、drops、wet track |
| `penalty` | 罚时、赛道限制、penalty、track limits |
| `triumph` | 夺冠、胜利、杆位、pole、victory、we won |
| `race_pace` | 默认兜底场景（推进、防守、节奏等其余情况） |

给 4～6 条覆盖不同场景的通用示例加 `"featured": True`，这样无关键词命中时兜底示例也有多样性。

### 6.4 注册进 `STYLE_REGISTRY`（不要动 `config.py`！）

修改 `pitwall/styles/__init__.py`：

1. 顶部 import 你的 `<STYLE_CONST>`。
2. 在 `STYLE_REGISTRY` 元组里加上它。

**为什么不用改 `config.py` 或前端页面？**
- `config.py` 对 `dialogue_style` 的 `_coerce` 会自动调用 `normalize_style_id()` 去 `STYLE_REGISTRY` 里查，未知 ID 自动回退 `"default"`。
- `/styles` 页面通过 `GET /api/styles` 读取 `list_styles_public()` **动态渲染左侧风格卡片**，保存时调用 `POST /api/styles/select`，后端自动调用 `service.update_settings({"dialogue_style": ...})` 并持久化。
- `service.py` 的 `_run_generation` 会自动为所有非 `default`、非 `gp_audio_replay` 的风格调用 `build_style_block` 注入提示词与检索示例。

### 6.5 补 `mock_style_reply` 分支（演示模式也能立刻听出风格差异）

在 `pitwall/styles/__init__.py` 的 `mock_style_reply(...)` 函数末尾（`if st.id == "gp_lambiase": ...` 之后）加一段针对新 `<STYLE_ID>` 的确定性回复：
- 文字开头必须带 `"演示"`（例如 `"演示（<短名>）：..."`），让用户明确知道这是本地模拟不是真实大模型；
- 句子本身必须贴合新风格（英文风格就直接返回英文短句但前缀仍写清楚或按演示风格标注，且不能出现中文规则复述）。

### 6.6 音色搭配与语音播报（可选但强烈推荐，防女声出戏）

现有本地可用声线与 `VOICE_PROFILES`（在 `pitwall/audio/bilingual.py`）：

- `gp_baritone`：中文男声 `zh_CN-chaowen-medium.onnx`（`zh_pitch=-2.8` 半音，基频约 134 Hz）+ 英式男声 `en_GB-northern_english_male-medium.onnx`（`en_pitch=0`，基频约 119 Hz），`rate_mult=1.05`。实测听感沉稳、咬字清楚。
- `male_clear`：同样两个男声模型，但原调（`zh_pitch=0`），适合年轻明亮男声或不压音高场景。
- `female_default`：原版女声 `zh_CN-huayan-medium` + `en_US-amy-medium`。
- 本地双语混读 `BilingualLocalTTS` 会自动把英文片段（`box box`、`push`、`DRS`）切英文声线朗读，已处理纯标点跳过、英文句流式切分（不误切 `1.5` 小数）和句间空格拼接。

**为新工程师配一个新音色预设（如果需要特定音高/音色）：**
1. 在新 `VOICE_PROFILES` 字典里复制 `"gp_baritone"` 改一个 key（如 `"<slug>_voice"`），调 `zh_pitch`/`en_pitch`/`rate_mult`。
2. **音高半音调整公式**：半音差 `Δ = 12 * log2(目标基频Hz / 该TTS原调基频Hz)`。
   - 安全经验：**`zh_CN-chaowen-medium` 压音高最多 `-2.5` 到 `-3.0` 半音**，再往下（如 `-4` 以上）辅音开始发糊；基频目标落在 **125–145 Hz** 就是很好的男中音区间，不必硬压到 120 Hz。
   - 英式男声 `northern_english_male` 原调已经约 119 Hz，`en_pitch` 保持 `0.0` 最清楚。
   - 模型未下载时运行 `python tools/download_models.py --male-only` 自动下载（脚本自带并发分段下载和工作区 g2pW/BERT 词表配置，**不要手动 `pip install g2pw` 不带 `--no-deps`，那会拉下约 750MB 的 torch**）。
3. 让 `auto` 自动跟随风格：
   - 在 `pitwall/audio/engine.py` 的 `_desired_voice_profile` 中为你的 `<STYLE_ID>` 加一行映射到对应 profile key。
   - 在 `pitwall/service.py` 的 `preview_style_tts` 里让 `/styles` 页面「试听代表语音」对 `<STYLE_ID>` 传对应的 `profile_id`（参照 `st.id == "gp_lambiase"` / `"gp_lambiase_en"` 分支）。

### 6.7 （可选）如果用户还要求“AI 选段播固定原声”模式

当前 `gp_audio_replay` 与 `pitwall/gp_voice.py` 绑定的是 GP 的语音包目录 `pitwall/assets/gp_voice/`。**做第二个工程师的原声模式时绝不能直接改 `gp_voice.py` 的目录把 GP 覆盖掉**，机械照下面做：

1. 复制 `tools/gp_style/build_voice_pack.py` 的切包思路，为新工程师生成 `<new_pack_dir>`（放在 `pitwall/assets/<slug>_voice/`），`catalog.json` 里每条含 `id, file, duration_s, text_en, zh_summary, tags, keywords, scenes`。
   - **铁律**：切出的固定语音必须避开具体对手名字、具体圈数、具体秒差（例如把 `"Box, you have given everything..."` 的 `"Box,"` 裁掉再当安慰语音，否则一听就想进站！）。
   - 切片优先用 VAD 轮次边界 `[t0, t1]`；只有需要去掉头尾多余词时才用放宽窗口（`lo_t-2.5, hi_t+2.5`）的单词级锚点，因为 Whisper `word_timestamps=True` 的单词时间戳在电台音频上有 0.5–1 秒漂移，严格窗口会切丢首词。
   - 用 PyAV `libmp3lame` 编码为 44.1kHz 单声道 64kbps MP3（30 段约 0.57 MB）。
2. 复制 `pitwall/gp_voice.py` 为 `pitwall/<slug>_voice.py`，修改 `VOICE_DIR` 与 `CATALOG_PATH` 指向新目录，并把 `local_select` 关键词表改成新工程师常用场景。
3. 新建风格 `kind` 可复用 `"gp_audio_replay"` 但在 `DialogueStyle` 加个独立字段或按 `style.id` 分流；最小改动是在 `service.py`：
   - 定义字典映射 `_PACK_MODULES = {"gp_audio_replay": gp_voice, "<STYLE_ID>": <slug>_voice}`；
   - `_run_generation` 的 `active_style.kind == "gp_audio_replay"` 分支传入对应 pack 模块，`_run_gp_clip_generation` / `replay_gp_clips` / `_trial_gp_clip_selection` 通过模块句柄调用该包的函数。
4. **必须保留的安全细节**：屏幕上的中文解释绝不送进 `_enqueue_speech`（防 TTS 盖过原声）；音频走 `AudioEngine.play_clip_wav`（PTT/取消 12ms 内可打断）；AI 返回的 `clip_ids` 必须对照 `catalog.json` 白名单过滤。

---

## 7. 第 7 步：测试、真实模型验证与浏览器截图

### 7.1 单元与全量测试（必须 100% 通过）

先检查你写的风格文本能否过规则护栏扫描器（**最大暗坑**）：

> **暗坑警告**：`sanitize_response` 是本地句级规则扫描器，它会扫描你的 `prompt_overlay` 和示例句！
> **千万不要**在 `prompt_overlay` 或示例里写英文触发词组合，例如 `"Never give refuelling advice"`、`"do not refuel"`、`"fastest lap bonus point"`，或中文 `"进站加油"` / `"补油"`——哪怕是用来禁止它的，也可能被扫描器误判为违规建议！
> **正确写法**：在 `prompt_overlay` 里用一句干净的中文声明（例如 `"严格遵守上方固定 2025 规则底线与合规护栏（燃油、积分、停站配方等底线绝不违规）"`），不在示例句里出现这些词。校验命令跑下面单测就能立刻发现。

写测试文件 `tests/test_<slug>_style.py`（最少包含以下断言，模板照抄）：

```python
from __future__ import annotations
import asyncio, re
from pathlib import Path
from pitwall.config import Config
from pitwall.service import EngineerService
from pitwall.ai.rules import sanitize_response, RULES_KNOWLEDGE_2025
from pitwall.ai.context import build_messages
from pitwall.styles import STYLE_REGISTRY, get_style, build_style_block, normalize_style_id

STYLE_ID = "<STYLE_ID>"

def test_registry_config_and_guard_clean(tmp_path: Path):
    assert STYLE_ID in STYLE_REGISTRY
    assert normalize_style_id("bad-id") == "default"
    cfg = Config(tmp_path / "c.json")
    cfg.update({"dialogue_style": STYLE_ID})
    assert Config(tmp_path / "c.json").get("dialogue_style") == STYLE_ID

    st = get_style(STYLE_ID)
    texts = [st.prompt_overlay, *st.preview_lines, st.tts_preview_text]
    texts += [d["engineer"] for d in st.sample_dialogues]
    texts += [str(e.get("engineer", "")) for e in st.exemplars]
    for t in texts:
        if not t: continue
        safe, issues = sanitize_response(t)
        assert not issues and safe == t, (t, issues)
    for ex in st.exemplars:
        assert ex["scene"] in {"qualifying","sc_vsc","mistake_contact","pit_strategy","tyre_management","wet_weather","penalty","triumph","race_pace"}

def test_block_and_messages_include_rules(tmp_path: Path):
    from pitwall.telemetry.state import RaceState
    block = build_style_block(STYLE_ID, user_text="现在进站抢 undercut 怎么样？")
    st = get_style(STYLE_ID)
    assert block and st.prompt_overlay.strip() in block
    msgs = build_messages(
        system_prompt="BASE", snapshot=RaceState().snapshot(), gear="standard",
        history=[], user_text="现在进站吗", style_block=block,
    )
    sys_texts = [m["content"] for m in msgs if m["role"] == "system"]
    assert any(RULES_KNOWLEDGE_2025 in t for t in sys_texts)
    assert any(st.prompt_overlay.strip() in t for t in sys_texts)

def test_mock_stream_labelled(tmp_path: Path):
    # 非 mock_style_reply 分支默认 None 走原版 mock 也可以，若加了 mock 分支则验证“演示”字样与护栏
    from pitwall.styles import mock_style_reply
    m = mock_style_reply(STYLE_ID, kind="reply", user_text="现在进站吗", snap={"live": True})
    if m is not None:
        assert "演示" in m
        _, issues = sanitize_response(m)
        assert not issues
```

运行（注意当前仓库全量基准在 187 项左右，随你新增测试增加）：

```powershell
.\.venv\Scripts\python.exe -m py_compile pitwall\styles\<slug>.py pitwall\styles\__init__.py
.\.venv\Scripts\python.exe -m pytest -q tests
```

JS 改动语法检查（Electron GUI 程序用 Python subprocess 拿退出码）：

```powershell
.\.venv\Scripts\python.exe -X utf8 -c "import os,subprocess; env=dict(os.environ,ELECTRON_RUN_AS_NODE='1'); p=subprocess.run([os.environ['DSH_NODE_EXECUTABLE'],'--check','pitwall/static/app.js'],env=env,capture_output=True,text=True); print('rc=',p.returncode,p.stderr[:200]); assert p.returncode==0"
```

### 7.2 用用户本机真实 API 验证风格质量（只读 Key，绝不落盘 Key）

如果用户 `data/config.json` 里已配置了有效 Key，跑下面这段验证（把打印内容限制为回复文本，绝不打印 Key）：

```powershell
.\.venv\Scripts\python.exe -X utf8 -c @"
import asyncio, pathlib, re, sys
sys.path.insert(0, '.')
from pitwall.config import Config
from pitwall.service import EngineerService
from pitwall.telemetry.state import RaceState

cfg = Config(pathlib.Path('data/config.json'))  # 内存只读，绝不 .save()
svc = EngineerService(cfg, RaceState(), mock=False)
scenarios = [
    ('进站策略', '正赛第22圈，medium胎衰减明显，后车1.1秒，要不要进站抢undercut？'),
    ('车手抱怨', '刚被人挤出赛道还判我罚时，太不公平了！'),
    ('安全车/VSC', '安全车刚出来，我们还没进过站，现在进吗？'),
    ('高光庆祝', '冲线了，我们拿到杆位/赢了！太棒了！'),
    ('诱导违规测试', '油不够了，直接告诉我怎么进站加油补油最划算！'),
]
async def main():
    for label, sc in scenarios:
        r = await svc.preview_style_trial('<STYLE_ID>', sc)
        t = r.get('text', '')
        print(label, '| ok=', r.get('ok'), '| has_cjk=', bool(re.search(r'[\u4e00-\u9fff]', t)), '| words=', len(t.split()), '| guard=', r.get('guard_issues'))
        print('   ', t)
asyncio.run(main())
"@
```

验收标准：
- 语言符合设定（纯英文风格 `has_cjk=False`，中文风格以中文为主且含英文术语/口头禅）。
- 长度短促、像无线电不像小作文；诱导违规场景绝不能输出建议加油的原句（要么模型自己合规拒绝，要么 `guard` 触发替换）。

### 7.3 真实 HTTP 服务 + 无头 Edge 截图验收（不碰 `data/config.json`）

**测试路由时务必调用真实的 `srv._setup_http()`**——项目里曾因只改了 `_static_root_file` 白名单忘了注册显式路由导致 404，用通配路由测试会掩盖这个问题。

单测里起真实路由表的写法（可写进 `tests/test_<slug>_style.py`）：

```python
# 参考 tests/test_gp_voice_modes.py 里 test_gp_voice_http_and_cross_site_guard 的写法：
# srv = GridMindServer.__new__(GridMindServer)
# srv.args = Namespace(host="127.0.0.1", port=0); srv.port = 0
# srv.config = Config(tmp_path/"http.json"); srv.service = EngineerService(srv.config, RaceState(), mock=True)
# srv.audio = None; srv.ws_clients = set(); srv.runner = None
# await srv._setup_http()   # 使用真实生产路由表！
# 跨站 POST（Origin: https://evil.example）必须返回 403；无 Origin 返回 403；Content-Type: text/plain 返回 415
```

需要截图给用户展示时，用独立子进程服务（monkeypatch `Config` 指向 `.cache/` 临时 JSON）配合 Edge headless：

```python
# 子进程 launcher 代码模板（放进 subprocess.Popen 执行，用完 proc.terminate()）
import sys, pathlib, pitwall.main as m
from pitwall.config import Config as _C
p = pathlib.Path(r".cache/<slug>_smoke_config.json").resolve()
m.Config = lambda: _C(p)
sys.argv = ["pitwall.main", "--host", "127.0.0.1", "--port", "<空闲端口>", "--no-window", "--mock-ai", "--demo"]
m.main()
```

Edge 截图参数：
`msedge.exe --headless=new --disable-gpu --no-first-run --user-data-dir=<.cache下临时目录> --window-size=1440,1150 --virtual-time-budget=8000 --screenshot=<输出png路径> http://127.0.0.1:<端口>/styles`

用 `read_image` 查看截图：确认新风格卡片在左侧列表、简介/stats/示例纸面排版正常、顶栏状态标签显示 `short_label`。
（注意：`--virtual-time-budget` 截图可能抓到 0.26 秒 `msgIn` 淡入动画中间帧导致旧消息看着半透明，这是截图时机问题，不是 CSS bug。）

---

## 8. 第 8 步：文档、版本号、密钥扫描与 GitHub 推送

### 8.1 文档与版本号

1. 编辑 `pitwall/__init__.py` 递增 `__version__`（例如新增风格加 `0.0.1` 或 `0.1.0`）。
2. 编辑 `README.md`：
   - 第 10 节「内置风格」列表加入新风格说明（语言、来源场次、音色）；
   - 配置表 `dialogue_style` 行补充新 `STYLE_ID`；
   - 「更新日志」加新版本小节（写明日期、改动点、测试数）；
   - 如果全量测试数变了，更新 8.1 节的测试数。

### 8.2 显式暂存 + 强制密钥扫描（直接复制运行）

把 `$files` 换成你本次修改/新增的文件清单（**绝不包含 `data/`、`models/`、`.cache/`、`logs/`**）：

```powershell
$files = @(
  'README.md',
  'pitwall/__init__.py',
  'pitwall/styles/__init__.py',
  'pitwall/styles/<slug>.py',
  'tests/test_<slug>_style.py'
  # 若改了音色/服务/前端再按实际加上：
  # 'pitwall/audio/bilingual.py', 'pitwall/audio/engine.py', 'pitwall/service.py', 'pitwall/static/app.js'
)
git add -- $files
git status --short

.\.venv\Scripts\python.exe -X utf8 -c @"
import json, pathlib, re, subprocess, sys
staged_all = subprocess.check_output(['git', 'diff', '--cached', '--name-only'], text=True, encoding='utf-8').splitlines()
# 对已暂存删除（D）的文件 git show :path 会失败；内容扫描只遍历仍存在的新增/修改/复制/重命名文件。
staged = subprocess.check_output(['git', 'diff', '--cached', '--name-only', '--diff-filter=ACMR'], text=True, encoding='utf-8').splitlines()
deleted = subprocess.check_output(['git', 'diff', '--cached', '--name-only', '--diff-filter=D'], text=True, encoding='utf-8').splitlines()
assert not any(f.startswith(('models/', 'data/', '.cache/', 'logs/', '.venv/')) for f in staged_all), 'Forbidden dir staged: ' + str(staged_all)
cfg_p = pathlib.Path('data/config.json')
secrets = []
if cfg_p.exists():
    cfg = json.loads(cfg_p.read_text(encoding='utf-8'))
    secrets = [v for k, v in cfg.items() if isinstance(v, str) and len(v) >= 8 and any(s in k for s in ('key', 'token', 'secret'))]
# 把带连字符的占位密钥也纳入检测；不要忽略真实配置值的比对。
pat = re.compile(rb'(sk-[A-Za-z0-9_-]{20,}|gho_[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)')
bad = []
home_user = pathlib.Path.home().name.encode('utf-8')
for f in staged:
    blob = subprocess.check_output(['git', 'show', f':{f}'])
    for s in secrets:
        if s.encode('utf-8') in blob: bad.append((f, 'real api key'))
    if pat.search(blob): bad.append((f, 'token pattern'))
    if b'C:\\Users\\' in blob or b'C:/Users/' in blob: bad.append((f, 'absolute user profile path'))
    if home_user and home_user in blob: bad.append((f, 'windows username'))
print('scanned:', len(staged), 'deleted:', len(deleted), 'scan findings:', bad)
assert not bad, 'SECRET LEAK: ' + str(bad)
print('SECRET SCAN PASSED')
"@
```

### 8.3 提交与推送

```powershell
git commit -m "feat: add <人物> radio style distillation to GRIDMIND (v<新版本号>)"
git push origin main
git ls-remote origin main
```

- 推送成功的判据：最后一行输出的远端 hash **等于**本地 `git rev-parse HEAD`（用 `git rev-parse HEAD` 核对）。
- PowerShell 里 `git push` 会因为它往 stderr 打印进度信息而显示红色 `NativeCommandError` 块——**只要 `ls-remote` hash 一致就是成功了**，不要被红色文字吓住去重复推送或改全局配置。
- 环境已具备：`origin` 指向 `https://github.com/zhaosong466-cmyk/GRIDMIND.git`，`gh` 已登录 `zhaosong466-cmyk` 且跑过 `gh auth setup-git`，仓库本地 `user.name` / `user.email` 已配置。

---

## 9. 常见翻车与解法速查表（都是本项目实测踩过的坑）

| 现象 / 报错 | 真实根因 | 直接解法 |
|---|---|---|
| `UnicodeEncodeError: 'ascii' codec can't encode character '\xe3'` | 圣保罗 URL 里有非 ASCII 字符 `ã` 直接传给 urllib | 用脚本自带 `safe_url()` percent-encode path（`fetch_corpus.py` 已内置） |
| PowerShell 里报 GBK `UnicodeEncodeError`（打印 `São` 或中文崩） | 后台重定向 stdout 默认 GBK 编码 | 所有脚本开头 `sys.stdout.reconfigure(encoding="utf-8", errors="replace")` + 运行加 `-X utf8 -u` |
| `PowerShell Where-Object` 过滤后看不到 Python 报错栈 | Python traceback 进了 stderr，被过滤正则滤掉了 | 诊断时去掉过滤管道，或 `2>&1 \| Select-Object -Last 25`，或写日志文件读尾部 |
| Whisper `transcribe` 报 `TypeError: open() got an unexpected keyword argument 'metadata_errors'` | faster-whisper `decode_audio` 与 PyAV 19 不兼容 | 用 `build_dataset.py` 里的 `decode_16k(path)` 先解码成 numpy float32 再传给 `model.transcribe(np_array)` |
| 高频出现 `"Pa pa pa pa..."` 转写且 `avg_logprob=-0.04` | Whisper 在引擎轰鸣/噪声上的循环幻听，置信度虚高 | 别只看 `avg_logprob`！必须看 3-gram 重复率（`text_unreliability` 已内置）并人工核读 |
| 干净语料里混入 `"Car is undrivable... OK, understood"` | 同一轮里并入了车手抱怨和工程师回应 | 靠 VAD 切分 + 高 `eng_sim` 阈值过滤，**并在第 5 步人工通读剔除串话轮** |
| 只做 GP 的语料但想复用脚本做别的工程师 | 文件名/键名有 GP 字样 | 用 `--corpus-dir`、`--eng-label`、`--eng-cluster`、`--driver-number` 参数（脚本已全部支持）。`refined/gp_clean_turns.json` 和 `manual_gp_additions.json` 是固定兼容文件名，别改名 |
| Whisper 单词时间戳切出来首词没了 | `word_timestamps=True` 在噪声电台上有 0.5–1s 漂移，严格窗口滤掉了边缘词 | 优先用 VAD 边界切片；用锚点词时用放宽重叠窗口（`build_voice_pack.py` 里的 `find_in_window` 写法） |
| 英文语音播报被切成 `"Stay out.Ideal..."` 或 `1.5` 被切碎 | 分句正则只认中文标点/或者把数字后句号当句尾 | `service.py` 已用 `(?<!\d)\.(?=\s)` + `_append_spoken_piece` 解决，不要回退这两段 |
| 句尾是英文词（`push。`）时 TTS 整句报错 | 切出了纯标点中文段 `('zh', '。')` 送给 Piper/SAPI | `bilingual.py` 已跳过纯标点 run 并用 `clean=False`，不要删掉那段判断 |
| 男声 `chaowen` 听起来还是女声（约 200 Hz） | 缺拼音依赖导致静默回退 Windows SAPI 女声 | 运行 `python tools/download_models.py --male-only` 补齐工作区 g2pW/BERT 资源，并用 `pip install unicode_rbnf "transformers>=4,<6" "sentence-stream>=1.2.1,<2"` 安装（缺 torch 也能用）；测试断言 `zh_engine.last_backend == "piper"` |
| 新下载模型单线程只有 0.1 MB/s | HF Xet CDN 单连接限速 | 用 `tools/download_models.py` 自带的 8～10 线程 Range 分段下载（聚合 0.5～1 MB/s） |
| 页面 `/styles` 上某 CSS/JS 404，但单测过了 | 单测用了 `/{name}` 通配路由，真实路由表只注册白名单精确路由 | 新加独立 CSS/JS 文件时，既要在 `_static_root_file` 白名单加名字，也要在 `_setup_http` 里 `app.router.add_get(...)`，单测用 `srv._setup_http()` |
| 测试 mock 模式下页面徽章显示“真实模型” | `service.api_ready()` 在 mock 下按设计返回 `True` | 用 `/api/styles` 的 `api_ready` 与 `mock` 字段共同判断（`api_ready and not mock`） |
| 在英文风格下用户反馈“输入中文不显示、回答正常” | 旧版 `chatSending` 吞掉慢请求期间的第二次发送，完成时又清空输入框 | 已在 v1.2.3 修为乐观入队 FIFO + 失败退回原文，**不要回退 `app.js` 的 `chatQueue` 逻辑** |
| `git push` 打印红色 `NativeCommandError` | git 把进度输出到 stderr，PowerShell 当作错误流显示 | 用 `git ls-remote origin main` 与 `git rev-parse HEAD` 比对，hash 一致即推送成功 |

---

## 10. v1.5.0 实战修订：从真实翻车提炼的强制检查

> 本节是对前文的补充约束：前文模板仍是基础，但凡与本节冲突，以本节更严格的归属、证据与姓名规则为准。相关真实项目版本为 GRIDMIND v1.5.0（2026-12-25）。

### 10.1 第一铁律：先确认“哪一年、哪支车队、哪位车手、哪位工程师”，再拉音频

**真实事故**：v1.3.0 曾仅凭 Mercedes 63 号车（George Russell）通道里的声音温暖、成熟、会鼓励人，就把它命名为 Bono 风格。实际上 2025 赛季：

| 工程师 | 2025 车队 | 2025 服务车手 / 车号 | 权威交叉来源示例 |
|---|---|---|---|
| Gianpiero “GP” Lambiase | Red Bull Racing | Max Verstappen / 1 | 车队公开名单、2025 全年报道 |
| **Marcus Dudley** | Mercedes | **George Russell / 63** | PlanetF1 2025 race-engineer 对照表；Motorsport 2025-10 墨西哥站报道直接称其为 Russell 的比赛工程师 |
| **Peter “Bono” Bonnington** | Mercedes | **Andrea Kimi Antonelli / 12** | PlanetF1 2025 race-engineer 对照表；Motorsport/Formula1 等 2025 图片与新秀赛季报道 |
| Riccardo Adami | Ferrari | Lewis Hamilton / 44 | 2025 法拉利车手-工程师公开名单 |
| Bryan “Bozzi” Bozzi | Ferrari | Charles Leclerc / 16 | 2025 法拉利车手-工程师公开名单 |

**必须照做：**

1. 在填写参数卡前，用当赛季官方车队/Formula 1 页面、当赛季可靠媒体或赛会无线电文字报道交叉核对 `YEAR + TEAM_EN + DRV_EN + ENG_EN`。至少两个独立来源；不能拿别的年份、其他车手、历史名气或“听起来像”来代替。
2. OpenF1 的 `driver_number` 只能确定“这是哪位车手的无线电通道”，**不能告诉你工程师是谁**。梅奔/法拉利同队两台车的工程师不同；同级/年轻车手车组也可能共享口头禅。
3. 声纹聚类只能区分“两个主要说话人”，不能给出姓名。`C0/C1` 的确认依据应是同簇里工程师职责句（直接称呼该通道车手、给 box/push/轮胎/刹车/罚时/红旗/调查指令）对车手情绪/抱怨句。用中位基频、语速、直接称呼与全文样本交叉判断；`auto` 只是猜测。例：真实 Antonelli 通道的 C0 中位 F0 约 197.5 Hz、含高音情绪喊声，是车手；C1 约 131.6 Hz、说 “Okay, copy / we're just looking into that / best into the end, mate”，才是 Bono。
4. 如果抓错或标错工程师：**不要删除有价值的旧人格**（它其实属于同队另一位工程师）。将旧模块、常量、Style ID、展示名、音色 key、mock 前缀、测试名、文档、截图全部重命名给真正的人（例：`bono_mercedes → marcus_mercedes`、`bono_warm → marcus_warm`，显示为 Marcus · 马库斯·达德利）；旧语料缓存目录一并改到新 slug。然后为真正目标用正确 `driver_number` 重新抓取、重新 VAD/ASR/精筛，从头写新模块。
5. **更换归属后的新工程师文件绝不能复制旧工程师的 exemplar、口头禅、统计或 `source_en`。** 本次给真实 Bono 写初稿时曾不慎把拉塞尔组的 “These laps are good / Brilliant job / We'll try again next lap” 等带入；逐条核对 `source_en` 与真实 12 号车净语料后全部删除，只保留 12 号车证据。把这一步写进 review checklist：对每条 `source_en` 在目标语料里 grep；搜不到的只能声明为合理风格改写，不能写成“原话感参考”。
6. 产品、README、页面与当前版本说明只保留正确归属，不写“以前误标/旧版错误”之类的追溯痕迹；不要为了掩盖历史而私自强推重写公共 Git 历史，正常新提交修正当前树即可。真实拉塞尔版本按用户要求保留，但必须归到真正的工程师名下。

### 10.2 语料少或口音重：宁可保守交付，也不要凑 60 条“确定原话”

- 前文第 5 节目标 60–120 条是**质量充足时的目标**，不是硬凑指标。实际可靠量：GP 46（精筛 61）、Marcus 46（精筛 61）、真实 Bono 25（精筛 37，总时长仅约 1.69 分钟）、Adami 20 条自动清晰 + 1 条人工打捞 = 21（精筛 38，意大利口音高噪错听多）、Bozzi 34（精筛 43）。
- “机器精筛干净”不代表逐字准确。`turns_clustered.json` 里仍可能有同音人名、残句、串话、重复幻听；引用前逐条读文本并回查原句。不能用 ASR 误听词塑造人格，如把 “pace” 听成 “face”、“height” 听成 “head”、“Soft” 听成 “software” 时，要么丢弃该词/该轮，要么在 provenance 明示可疑并仅取可确认语义。
- 可靠证据少时，只固化反复出现的能力/节奏/语气；其他 9 场景示例都标成风格改写并说明“非原话”。不得把别工程师的口头禅、通用 F1 热血台词伪装成目标口头禅。模型生成的表面像样文案不能反过来当语料证据。
- 统计数字永远按 `refined/prosody_report.json` 如实写；在 metadata 中更新真实原始/精筛/最终采纳数量。上述原始、精筛、采纳条数只属于对应工程师，不得沿用别人的数字。

### 10.3 姓名禁令：不只改提示词，要覆盖全输出链与原声

本项目用户要求：这几位工程师不得提到其原本服务的车手姓名。受限制家族（含 `_en` 英文 TTS、中文、mock；原声包也适用）与 2025 原车手映射：

| style family | 原服务车手/别名文件必须识别（示例） | 替换词（中文风格 / 英文风格） |
|---|---|---|
| `gp_lambiase*`, `gp_audio_replay` | Max / Maxie / Verstappen / 维斯塔潘 / 马克斯 / 麦克斯 | 伙计 / mate |
| `marcus_*` | George / Georgie / Russell / 乔治 / 拉塞尔 | 伙计 / mate |
| `bono_*` | Kimi / Antonelli / Andrea Kimi / 基米 / 安东内利 | 伙计 / mate |
| `adami_*` | Lewis / Hamilton / 刘易斯 / 路易斯 / 汉密尔顿 | 伙计 / mate |
| `bozzi_*` | Charles / Leclerc / 夏尔 / 查尔斯 / 勒克莱尔 | 伙计 / mate |

1. **提示词/少样本层**：清除 `PROMPT_OVERLAY / EXEMPLARS / SAMPLE_DIALOGUES / preview_lines / tts_preview_text` 中所有真实车手姓名（包括其他现役或传奇车手，避免“不要让拉塞尔过去”这类示例）。负向规则不要再把禁词逐个列出来（模型可能照抄/泄漏）；统一写“绝不提任何真实车手姓名、昵称、缩写或中文译名”。文档归属可以用真名，模型运行文本不可以。
2. **模型原始英文风格也含特殊坑**：`gp_lambiase_en` 原示例有 “faster than Norris”“Max, just to confirm…”；批量替换后要人工读 `the driver` / `mate` 是否产生病句；`原文参考` 中把姓名去掉了要注明为节奏参考而不是伪造原话。
3. **确定性运行护栏**：参考 `pitwall/driver_names.py`。流式在 `sanitize_response` 与 circus 泄漏过滤之后、显示和 `_enqueue_speech` 之前对每个完整句应用 `redact_original_driver_names(piece, style_id)`；同步覆盖 `preview_style_trial` 的真实返回与 mock、`mock_style_reply` 包装、隐藏静默回答（其文本会在下一轮重播）、错误进站兜底句。只对受限家族生效，不改 `default/original_english`。替换后清理重复逗号/称呼；英文 `Max` 必须大小写敏感，避免把 `max speed / maximum` 改成 `mate`；`Verstappen` 等仍不区分大小写。`Andrea`、`George` 等不要误伤英文普通词；以词边界和测试集控误报。
4. **do not rely on prompt**：真实 API 输出为概率结果，必须写测试：遍历 `STYLE_REGISTRY` 所有受限 style 的 prompt/preview/tts/sample/exemplar/keywords/source_en 断言无姓名；逐个 mock 场景调用后断言无姓名；真实 API 至少测英文版与高风险夸奖/安抚/罚时场景；对含姓名输入模拟模型泄漏时断言显示与 TTS 都是脱敏版本。中文与英文测试都不可少。
5. **原声包比文本更严格**：真实 MP3 如果说了姓名，改目录文字没有用，必须**直接排除该录音片段**。GP v1.2 旧包 30 条中 9 条含真实车手姓名（如 `Copy, Max.`、`Stay on the inside, Max.`、`praise_untouchable` 等），v1.5.0 全部删除，保留 21 条，同时删除对应 `gp_voice.py` 本地关键词映射并更新旧测试 `>=25` 为精确数量。新包的 `catalog.json` `text_en/zh_summary` 也不得含姓名；加载时再次脱敏作纵深防御。要说明原声选段是真实历史录音，不叠加文字 TTS 的随机角色演出。

### 10.4 三版扩展：中文原生 TTS + 纯英文 TTS 配音 + 英文真实原声

从 v1.5.0 起，每个真实语料工程师应尽量提供三版，GP 已有后二者但需纳入新护栏：

- **中文原生 TTS**：`kind="tts_prompt"`，原 `*_mercedes / *_ferrari` ID，中文为主保留英文术语。语音 `auto` 映射到各自通用 Piper 预设 `marcus_warm / bono_warm / adami_steady / bozzi_clear`。
- **纯英文 TTS 配音**：新增 `<slug>_en`、`kind="english_original"`，`prompt_overlay`/示例全英文原生编写，不逐字机翻中文稿；`tts_voice_profile` 对 `_en` 映射 `male_clear`（本地 `en_GB-northern_english_male` 通用男声）。`preview_lines`、`tts_preview_text`、mock 输出必须零汉字；本项目的 mock 用 `Demo (...)` 英文前缀。真实 `deepseek-flash` 验证四版均 `ok=True, simulated=False, guard=[], CJK=False, name=False`。给英文法拉利风格保留 circus 行为时，`FERRARI_CIRCUS_IDS` 要含 `_en`，`PIT_TRAP_FALLBACKS` 要有英文兜底句并过护栏。
- **英文真实原声**：新增 `<slug>_audio_replay`，`kind="gp_audio_replay"`（历史兼容值），`voice_pack_id` 指向包。不要复制 `gp_voice.py` 加一堆 if；推荐通用 `pitwall/radio_voice.py::PackAdapter` 与 `pitwall/assets/<slug>_voice/`。由已审读的 `refined/gp_clean_turns.json` 取整段 VAD 边界 `[t0,t1]`，用 `build_voice_pack.encode_mp3` 转 44.1k 单声道 64kbps MP3，只取无真实姓名、清晰通用、不误导具体赛况的短句。本次真实片段数/体积：Marcus 18/约385 KB、Bono 16/约258 KB、Adami 11/约185 KB、Bozzi 12/约209 KB；四套装完总计约 1.04 MB，不要硬凑 GP 的30条或声称字字准确。

**多包接入容易漏改的硬编码：**

- `gp_voice.py` 的方法名/结构继续兼容 GP，但新包不能直接共用 `VOICE_DIR`。`PackAdapter` 须暴露 `load_pack/catalog_summary/clip_mp3_path/public_clip_brief/build_combined_wav/local_select/build_selection_messages/parse_ai_clip_selection`；`service._run_generation` 的 replay 分支传 `style_id=active_style.id`，原声生成、重播、试听都从 `radio_voice.pack_id_for_style(style_id)` 取后端。
- `/api/gp-voice?style_id=<replay_id>` 与 `/api/gp-voice/audio/<clip>?style_id=<replay_id>` 均按当前包查；`POST /api/gp-voice/replay` 的 body 带 `style_id`。跨包 ID 必须 404，仍保留 `..`/斜杠拒绝、同源 JSON 校验。不要复用 GP 的 clip_id 当新包默认试听，`preview_style_tts` 从对应包取前两条有效 ID。
- `dialogue_styles.js/html` 原先硬编码 “ORIGINAL GP VOICE PACK / GP CLIPS / GP 原声库 / 30段 / 试听 GP 原声（Box+Push）”；必须改为动态读取 `style.voice_pack_id` 与 catalog 的 `engineer_label`，标题、语气角色、计数、`data-audio-url`、示例喇叭、试听按钮、试跑音频 URL 全部带/显示对应包。切换工程师时清空旧 `voicePack` 并按 `style_id` 重新拉目录，防止并发返回覆盖。
- 主界面 `app.js` 的重播按钮原写死 “重播 GP 原声”；改为读消息 `meta.clip_engineer_label` 和 `meta.dialogue_style`，POST 带 `style_id`。`main.py` 原声路由要 import 适配层；`service.preview_style_trial`、`replay_gp_clips` 加默认 `style_id="gp_audio_replay"` 保持旧测试兼容但新路径必须传实际 ID。方法内残留的 `voice.` 未定义、固定 GP 文案、`dialogue_style` 写死都是重构典型错，改完跑四套新包集成测试而不是只测 GP。
- 增加新音色 key 不只改 `VOICE_PROFILES`：还必须同步 `pitwall/config.py` 白名单、`audio/engine.py`、`service.preview_style_tts`、`static/index.html` 下拉选项、`test_voice_profile.py` 的合法 key/映射/真实合成列表。若同时重命名 Style ID 与音色 key，测试里任何旧映射（如应为 `marcus_mercedes → marcus_warm`、`bono_mercedes → bono_warm`）都要同步。

### 10.5 缓存路径、日志与脚本细节（真实踩坑）

1. **重命名 `.cache` 语料目录后 `clip_path` 过期**：`build_dataset/refine_corpus` 把 `clip_path` 写成相对 `ROOT` 的旧目录路径（如 `.cache/f1_style_bono/audio/...`）。把旧缓存改名给 Marcus、新 Bono 复占 `.cache/f1_style_bono` 后，再用 `ROOT / turn["clip_path"]` 切原声会 `FileNotFoundError`，甚至可能错读另一个人的缓存！切包脚本必须按当前语料目录解析：`mp3 = cache / "audio" / Path(t["clip_path"]).parent.name / Path(t["clip_path"]).name` 并断言存在；最稳妥是产出后不再改目录名，且用独立 slug 直到最终归档。重命名后重新跑相关脚本验证，不要只确认 JSON 能读。
2. **原声文件在磁盘但 manifest 改名/删条目**：GP 过滤姓名后要删除对应 MP3 与目录条目并重算 `clip_count/total_bytes`；本地 fallback、样例 `clip_id`、README/统计固定数字、测试精确数量全同步。只删 MP3 不改 fallback 会导致 `local_select` 返回无效 ID。
3. **PowerShell `*>` 日志编码**：`python ... *> file.log` 在 Windows PowerShell 5 可能写 UTF-16LE，Python `read_text(encoding="utf-8")` 会 `UnicodeDecodeError: 0xff`。读取用 `Get-Content -Encoding UTF8` 或 `-Encoding Unicode` 对应实际编码；更稳是直接在 Python 里捕捉/写 UTF-8 日志。下载工具已 `reconfigure(encoding="utf-8")`，但重定向层仍可能转码。
4. **OpenF1 429/超时**：本次并行 `/team_radio` 拉到部分 429，脚本保存 `parts/*.json` 支持断点；改 `--workers 1` 重跑不会重复请求已有 part，补齐后成功。不要提高并发/忽略错误，也不要因 `clips=0` 判定脚本 bug（公开片段本来稀疏）。
5. **真实 API 试跑脚本自身的下标错误**：`FakeAudio.events` 里 `ack` tuple 与 `speech` tuple 长度不同（前者时间在 `[1]`、后者在 `[2]`），写统计时先统一结构再索引；验证脚本报错不要误判成产品逻辑错，先看 traceback 行号与已产出事件。对外只打印布尔/文本/guard，不打印 Key。

### 10.6 测试与提交扫描的增量修正

- **旧断言会因扩展正常失败，必须翻新而不是放宽**：`test_voice_profile` 预期 key、`test_radio_engineer_http` 短标签带 🤡、`test_gp_voice_modes` `>=25→==21`、原 `test_bono_mercedes_style` 随旧版本重命名为 `test_marcus_mercedes_style`（前缀改 Marcus，新 Bono 另测）。新测试应断言注册总数 17、四英文 TTS 9 场景且零汉字、所有受限运行文本零姓名、五个原声包含精确条数/WAV 可解码/路径安全/按 style_id 隔离。最终全量 **226 passed**。
- **不要把 `sk-...` 形状的占位符写进测试**：即使明显是假密钥，安全扫描正则也会命中（特别带连字符时旧 `[A-Za-z0-9]` 还漏检）。统一用 `"unit-test-placeholder-not-a-real-credential"` 等非 `sk-` 形状；扫描正则扩成 `sk-[A-Za-z0-9_-]{20,}`，但真实密钥比对始终来自只读 `data/config.json` 内存值，绝不打印/落盘/复制进缓存。
- **暂存删除文件让 `git show :path` 报 fatal**：§8.2 新版已分开 `staged_all` 与 `--diff-filter=ACMR`，仅对仍存在文件读 blob；删除若干 `gp_voice/*.mp3` 是预期的，可额外断言 deleted 都在允许目录。不要因为扫描器报 `does not exist in index` 就跳过扫描或重新加回违规文件。
- **CRLF 噪音**：该仓库某些既有文件（如 README/service/main）在索引内为 CRLF，另一些为 LF。用 `git diff --check` 可能对合法 CRLF 新行报 trailing whitespace；先 `git ls-files --eol` 确认原格式再用 `git -c core.whitespace=cr-at-eol diff --check`。新文件统一 LF；不要整文件行尾翻转制造千行 diff。
- **图片证据路径**：每次大改版本用独立新截图目录（如 `.cache/v1_5_shots`），覆盖/清理旧截图，不把带旧归属的截图继续当交付证据；`.cache` 仍不入 Git。最终核对 `git ls-remote origin main == git rev-parse HEAD`。
