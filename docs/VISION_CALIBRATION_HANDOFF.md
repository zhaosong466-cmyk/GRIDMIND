# GRIDMIND 识图 / 生涯图片上传：真实参考图校准记录（v1.7.0）

> 更新时间：2026-12-27（Asia/Shanghai）  
> 当前版本：`1.7.0`  
> 本文记录首轮真实 F1 25 参考图校准；不包含 API Key、玩家名、真实截图或真实档案数据。原始参考图、人工基线只存放于被 `.gitignore` 排除的 `data/reference/vision_calibration/`，不进入公开仓库。

## 1. 校准状态总览

| 场景 | 当前状态 | 实拍依据 | 尚缺 |
|---|---|---|---|
| 年度积分榜 `standings`：R&D → STANDINGS → Standings | **正赛名次矩阵已按实拍校准**；冲刺赛独立表口径已实现但未做截图验收 | 一张真实正赛 Standings 截图，视口内完整可见 14 个车手行、24 个分站列+TOT | 同一积分榜向下滚动的下半段截图；冲刺赛独立表的实拍截图（用于确认切换后的视觉标记和列布局）；真实多模态 API 端到端输出 |
| 研发性能 `performance`：R&D → Performance → Progress History | **已按实拍校准为折线图结构化转录** | 一张真实 Progress History 截图：左栏图例、PERFORMANCE 折线、横轴数字、底部名次行 | 真实多模态 API 输出准确率；其它 R&D 子页（Performance / In Progress）未提供 |
| 分站成绩 `race_result`（按分站逐场） | **仍是预置版，未校准** | 无真实分站成绩/分类成绩页参考图 | 真实分站/冲刺成绩明细页面截图、字段规范与实测 |

v1.0.0–1.6.5 的其它迭代（工程师风格、TTS/ASR、PTT、护栏等）未改过识图；v1.7.0 是首次以真实截图校准。

## 2. 从实拍确认的 F1 25 页面事实

### 2.1 Standings：不是“车手榜+车队榜摘要”，而是赛季名次矩阵

- 页面顶部主导航 `R&D`、`STANDINGS`；二级导航有 `Standings / Season Results / Trophies / Driver Statistics`；表格上方有赛季选择框（Observed 样式为 `Season 7`）。
- 表头从左到右是各分站国旗与三字母代码，最后一列为 `TOT`。实拍样例行首为车手国旗、车手姓名、车队色条、车队名；之后是各分站名次格与 `TOT`。
- 实拍示例一共显示 24 个分站列（AUS…UAE），其中可见连续两个 `AUT` 表头；当前赛季只进行到第 17 个分站列（至 AZE），前 17 列有结果，后 7 列（SGP…UAE）表头灰色、整列空白。**空白是未进行/未显示，不是 DNF、0 或可猜测名次。**
- 车手行按当前积分排名从上往下排列，但屏幕没有单独打印“第1名”数字列；不要额外捏造排名列。
- 实拍示例中名次格是整数名次或字面 `DNF`；有金色/橙色等高亮和紫色方框，但页面无图例说明，不把这些颜色换算成积分或擅自添加字段。
- **单张截图有视口限制**：提供的图片只包含完整可见的前 14 个车手行；页面右缘有滚动条，下方还有车手，绝不能补造。以及需要两张滚动截图才能覆盖全部车手。
- **正赛 vs 冲刺赛**：Standings 正赛表只显示每站正赛名次；每场冲刺赛结果需要切换到另一张同类冲刺赛表。两张表显示的 `TOT` 都是**目前正赛+冲刺赛合计积分**（排名也是综合积分排名），只是名次分类分开显示。**不能把两表 TOT 相加，不能把 TOT 当正赛单项积分，也不能把冲刺赛表当冲刺赛单独积分榜。**

### 2.2 Progress History：不是静态评分排行，而是性能随生涯场次变化的折线图

- 顶部主导航 `R&D` 高亮；二级导航 `Performance / In Progress / Progress History` 中 `Progress History` 高亮；赛季选择框为 `Season 7`；图表主标题为 `PERFORMANCE`。
- 左栏 10 支车队图例，带颜色条；其中一支（实拍为 Red Bull）字重加粗，仅照原文记录，不推断原因。右图是对应颜色的 10 条折线。
- 纵轴为性能刻度（实拍显示 800、900、1000、1100、1200），没有逐点数值标签、单位说明或数据表；实拍红色折线在中前段明显上升后高位平稳，其余多接近平稳。模型只可做定性相对走势描述；不能把像素高度/近似刻度写成精确评分、官方性能值或每站分值。
- **横轴数字**（实拍 129…152）是生涯模式累计比赛场次编号：**第一赛季第一场为 1**，所以后续赛季从 129 等继续递增；不是赛季积分、圈数、分站排名或赛季内轮次，不能重编号。
- 横轴下有圆形国旗图标；其下是底部名次文本行（如实拍样例中的 `6th / 1st / 12th / 18th / -`），只对前 17 个已进行场次有文字，下一场为 `-`，后续无文字。该行与横轴数字一一对应，应抄原文，不改写成整数/积分，不移动刻度。实拍中同一位玩家在积分榜里某站显示 `DNF`、此图底部显示 `18th`；两处分别照抄，不互相“纠正”。
- 折线数据终点在横轴 145 的虚线附近，146 起没有曲线值；不要编造后面场次的表现。

## 3. v1.7.0 已落地的校准实现

### 3.1 提示词（`pitwall/vision_prompts.py`）

- `STANDINGS_PROMPT`（真实参考图校准版）：固定正赛表 key `race_standings`、冲刺赛表 key `sprint_standings`；列固定顺序 `driver`、`team`、分站列（正赛 `r01…rNN`，冲刺赛 `s01…sNN`，key 按位置稳定，label 照抄屏幕）以及 `total_points` (TOT)。明确 DNF 是字符串、未进行空格是 `null`、重复 AUT 按位置保留、整数名次、正赛/冲刺赛分类只录当前屏幕显示者、滚动截图只录完整可见车手行并由程序整行去重、两表 TOT 合计不可相加。
- `PERFORMANCE_PROMPT`（真实参考图校准版）：固定 `rnd_progress_teams`（`legend_order / team / line_color / trend`）与 `rnd_progress_axis`（`tick / bottom_result`）两张表。明确横轴是生涯累计比赛场次编号、折线无逐点标签不造精确值、趋势只定性、底部名次照抄、非 Progress History 页面保守标注不硬套。
- `RACE_RESULT_PROMPT` 保留 `（预置版 · 待用实际分站成绩截图校准）`，未冒充校准。
- `EXTRACTION_PROTOCOL` 固定 JSON 信封与严格校验规则未变。

### 3.2 代码口径/持久化

- `pitwall/config.py`：`LEGACY_VISION_PROMPT_HASHES` 按旧预置**精确 SHA-256** 安全升级存储的 `prompt_standings` / `prompt_performance`；用户主动改过的提示词、`prompt_race_result`、API Key、模型、思考档位、其它设置均不覆盖。新安装直接使用校准版默认。当前用户原保存的 standings/performance 提示词确为旧默认哈希，首次启动 v1.7.0 会自动升级，保留其真实 Key/配置。
- `pitwall/career.py`：校验后为校准表自动写入**确定性口径注释**（`DOMAIN_NOTES`），避免只靠模型记忆：
  - `race_standings` / `sprint_standings`：明确 TOT 为正赛+冲刺赛合计积分，两类别不可相加/重复累加；
  - `rnd_progress_teams` / `rnd_progress_axis`：明确生涯累计比赛场次编号定义；图表仅定性、不把近似像素读成精确等级；底部原文照抄。
  - 注释放在 `notes` 最前，`career_context()` 前四条会带上，供后续 AI 对话记住口径；性能文档的上下文标签更新为「研发性能」，仍保持“只引用档案、未录入不编造”的约束。
- `pitwall/static/career.js` / `career.html`：用户可见名称 `赛车性能` 改为 `研发性能`；三个 DOCMETA 加校准状态/口径提示；手动新建模板改为实际 24 分站+总积分正赛矩阵、R&D 两表折线结构；表格样式类修正为 `ld-table-el`，宽表在 `.doc-table-wrap` 内横向滚动；识图弹窗明确提示“同一轮多选积分榜滚动上下半段/正赛/冲刺赛，分次重识会整体替换”、按场景显示校准/未校准状态、默认提示词说明更新。
- `tests/test_vision_calibration.py`：新增 5 项回归测试（提示词内容/诚实预置标记、27 列矩阵/重复 AUT/DNF/空格 null、滚动去重及 race+sprint 独立表与合计不重加、Progress History 两表与口径、AI context 注释）；`tests/test_config.py` 增补旧识图提示词精确迁移/自定义保留测试。全量 288 passed。
- 本地证据（不入库）：`data/reference/vision_calibration/` 保存两张原图的只读副本（SHA-256 校验一致）、局部检查裁切，以及按可见区域人工核对的 `expected_extract/standings_season7_scroll_top.expected.json`（14 行×27列）与 `rnd_progress_history_season7.expected.json`（10 图例+24 横轴刻度）。它们含游戏内玩家名/个人内容，**只作本地基线，不要提交/公开**。

## 4. 尚未完成与下一步（交给后续 AI / 用户）

1. **补拍积分榜下半段**：保持同一分辨率/同样式，向下滚动到能完整看到剩余车手行；和上半张放同一轮多选上传（最多20张足够）。确保拼接无漏行；若上下图有重叠车手用于核对去重。补拍前不要声称全赛季车手已完整校准。
2. **补拍冲刺赛结果矩阵**：从同一 Standings 分类切换到冲刺赛表，提供完整（必要时上下两张），并说明画面里**如何判断当前是冲刺赛分类**（高亮标签/按键提示等），以便把 `STANDINGS_PROMPT` 的 `sprint_standings` 识别线索从待确认变为实测。继续遵循：两表 TOT 是综合总分、不可相加。
3. **真实多模态模型端到端**：当前用户配置的 `vision_model` 留空（沿用主模型），是否为多模态未验证。配置确认支持图像输入的模型后，用真实原图分别跑三种任务，检查原始 JSON / 校验 / `recognized` / UI 显示 / 导出导入；对照本地 expected 逐格核验并记录准确率/错误，必要时再精修提示词（尤其深浅蓝线颜色对应、趋势、文字拼写）。这是收费 API 调用，需用户知情。
4. **分站成绩 `race_result`**：提供真实分站/冲刺分类成绩页截图再校准其提示词/schema/UI；当前仍预置，不应宣称已校准。
5. 其它 R&D 子页（Performance、In Progress）若也需要归档，另提供参考图，不套用 Progress History 的 schema。
6. 若需提交/发布：确认 `data/reference/` 仍被 `.gitignore` 排除，公开仓库无截图/玩家名/Key；更新版本和发布说明。

## 5. 关键文件

- `pitwall/vision_prompts.py`（校准提示词/固定协议）
- `pitwall/vision.py`（隔离识图任务、分批、修复一次、合并提交）
- `pitwall/career.py`（严格校验、校准口径注释、附件/生涯上下文/导出备份）
- `pitwall/config.py`（精确旧提示词哈希迁移、配置持久化）
- `pitwall/static/career.js`、`career.html`（识图工作台、模板、宽表样式、状态提示）
- `tests/test_vision_calibration.py`、`tests/test_config.py`、`tests/test_vision.py`、`tests/test_career.py`
- 本地忽略：`data/reference/vision_calibration/`
