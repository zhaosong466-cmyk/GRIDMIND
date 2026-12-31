# 交接文档：GRIDMIND 历史会话模块 + 比赛策略模块（交给模块 AI）

> 你可以直接按本文档开工，不需要读之前的对话。  
> 工作目录：`E:\F125 aitr`。基线版本：v1.7.11。  
> 主 AI 正在并行修改会话引擎；你只做两套全新模块，不改现有软件文件。主 AI 最后负责接入。

## 0. 硬性约束（先读）

1. **只新增文件，不修改任何现有软件、配置、数据、测试。**
   - 允许新增：`pitwall/history.py`、`pitwall/strategy.py`、`pitwall/static/history.{html,css,js}`、`pitwall/static/strategy.{html,css,js}`、`tests/test_history_module.py`、`tests/test_strategy_module.py`、`docs/COMPANION_AI_REPORT.md`。
   - 禁止修改：`pitwall/main.py`、`service.py`、`config.py`、`ai/*`、`audio/*`、`telemetry/*`、`static/index.html`、`static/app.js`、`static/hub.js`、`static/hub.css`、`README.md`、任何已有测试，以及 `.venv/`、`data/`、`.cache/`、Git 配置。
   - 禁止 `git add/commit/push/tag`，禁止重启/停止用户正在运行的应用，禁止改真实 `data/`。
   - 只用项目 `.venv` 已有依赖（Python 3.12、aiohttp、标准库，前端原生 HTML/CSS/JS，无构建、无外部 CDN/字体/图片）。单测数据全部用 `tmp_path`。
2. 可读现有代码了解风格（如 `pitwall/career.py` 的原子 JSON、`static/career.*` 的页面风格），但不得改它们。
3. 先做历史会话模块，再做比赛策略模块；每个模块自行写纯单测并通过，最后写 `docs/COMPANION_AI_REPORT.md` 列出导出接口、文件、测试结果和任何假设。
4. 代码注释/用户可见文案用中文；标识符英文。所有用户/遥测文本只经 `textContent` 写入 DOM，不用 `innerHTML` 渲染不可信内容。JSON 原子写入（临时文件 + `os.replace`）并线程安全。

---

# 模块 H：历史会话（`pitwall/history.py` + `static/history.*`）

## H1. 功能目标

- GRIDMIND 当前对话不再因关闭软件/刷新而丢失；位于本地的**只读历史页面**可以按“所有对话”或“按车手”回顾。
- **归档以会话类别为单位**：

| 会话类别（group） | F1 25 `m_sessionType` | 显示 |
|---|---|---|
| practice | 1,2,3,4 | 练习赛 |
| qualifying | 5,6,7,8,9 | 排位赛 |
| sprint_qualifying | 10,11,12,13,14 | 冲刺排位赛 |
| race | 15,16,17 | 正赛（保留实际类型标签如“正赛 R2”） |
| time_trial | 18 | 计时赛 |
| unknown | 0/其他 | 未知会话 |

- **Q1/Q2/Q3 合并为一条“排位赛”记录**；SQ1/SQ2/SQ3 合并为一条“冲刺排位赛”；练习阶段（P1/P2/P3/短练习）合并到一条“练习赛”。同类别内不因阶段类型改变而归档。
- 每个最终归档记录包含：开始/结束本地日期时间、车手名、赛道名（可映射时）或赛道 ID、会话类别、实际最后阶段标签、归档原因。
- 当前正在进行的对话是唯一的 **active 草稿**：关闭软件、刷新、短暂断线都**不归档**、不清空；主 AI 负责把 active 恢复到实时聊天。
- 归档时机：真正切换类别/新 `session_uid`/收到 `SEND`/用户明确“重置对话”。退出程序本身永远不触发归档。
- 用户在比赛未结束时点“重置对话”：旧对话归档，原因必须是 `manual_reset`，并在历史页显示 **“手动重置对话”**，与正常比赛结束区分；随后主 AI 新建当前对话。

## H2. 数据模型与导出接口

`pitwall/history.py` 至少导出：

```python
DEFAULT_HISTORY_DIR  # project_root/data/history
CATEGORY_LABELS      # group -> 中文类别
ARCHIVE_REASON_LABELS # session_ended/category_changed/new_session/manual_reset -> 中文原因

class ConversationStore:
    def __init__(self, root: pathlib.Path | None = None) -> None: ...
    def snapshot_active(self) -> dict | None: ...
    def restore_active(self) -> dict | None: ...
    def observe_telemetry(self, meta: dict) -> dict | None: ...
    def append_message(self, message: dict) -> None: ...
    def update_message(self, message_id: str, **fields) -> None: ...
    def mark_session_end(self) -> dict | None: ...
    def rotate_for_reset(self, now: float | None = None) -> dict | None: ...
    def list_sessions(self) -> list[dict]: ...
    def get_session(self, record_id: str) -> dict | None: ...
```

另导出模块级函数 `register_history_routes(app: web.Application, store: ConversationStore) -> None`（见 H3）。内部用 JSON 文件即可；记录结构建议：

```json
{
  "schema": 1,
  "id": "his_20261231_231500_ab12cd",
  "status": "active",
  "group": "qualifying",
  "category_label": "排位赛",
  "phase_type_id": 6,
  "phase_label": "排位赛 Q2",
  "phases": ["排位赛 Q1", "排位赛 Q2"],
  "session_uid": "…",
  "track_id": 10,
  "track_name": "上海国际赛车场",
  "driver_name": "Player One",
  "team_name": "Ferrari",
  "car_number": 11,
  "started_at": 1798720000.0,
  "updated_at": 1798720300.0,
  "ended_at": null,
  "archive_reason": null,
  "archive_reason_label": null,
  "messages": [
    {"id":"…","role":"user","kind":"reply","source":"voice","text":"…","created_at":1798720010.0,"time":"2026-12-31 23:06:50","meta":{"gear":"standard","interrupted":false}}
  ]
}
```

- `observe_telemetry(meta)`：`meta` 可含 `session_uid`、`session_type_id`、`phase_label`、`track_id`、`track_name`、`driver_name`、`team_name`、`car_number`、`total_laps`、`now`。返回变化信息（是否新记录/归档旧记录/元数据更新）。`session_uid=None` 时只更新元数据不切换会话。
  - 若没有 active：新建。
  - 同 `session_uid` 同 group：继续同一记录，追加新 `phase_label`，更新非空元数据。
  - 同 `session_uid` 不同 group：归档旧记录（`category_changed`），新建 active。
  - 不同 `session_uid`：归档旧记录（`new_session`），新建 active。
  - 若 active 是 `manual_reset` 新开、尚未绑定 session，第一次 `observe_telemetry` 可绑定它并更新类别，但**不要清掉已有消息**。
- `mark_session_end()`：主 AI 收到真实 `SEND` 时调用；归档当前 active（`session_ended`），返回被归档记录。空记录可选择归档或忽略，但要文档说明。
- `rotate_for_reset()`：主 AI 调 `clear_chat` 时调用；把当前 active（若有任意消息，哪怕尚未绑定遥测）归档为 `manual_reset`，并创建新的空白 active（不立即归档）。若当前没有消息，可只重置不写历史。
- `append_message/update_message`：主 AI 在消息创建/流式结束/被打断时调用。实现必须**跳过** `hidden_from_player=True`、`role` 非 `user/assistant/system` 或文本为空的隐藏项；去掉任何原始控制标记（调用方也会过滤，双保险）；不得直接信任并持久化 `llm_api_key` 等字段。`update_message` 找不到 id 可忽略；支持 `text/pending/interrupted/finished_at/meta`。持久化每条消息，**不要依赖实时聊天列表的 160 条裁剪**。
- `get_session` 只返回已归档记录；active 不出现在 `list_sessions()`。返回副本防止外部修改。
- 所有读写线程安全；应用启动工具 `restore_active()` 返回含 `messages` 的记录副本。
- 从磁盘恢复时处理缺失/损坏文件：跳过坏记录不影响其余，不得抛异常导致应用无法启动。

## H3. 路由与页面

在模块里提供 `register_history_routes(app: web.Application, store: ConversationStore)`（可直接在 `history.py`）：

- `GET /api/history/sessions` → `{"ok": true, "sessions": [摘要...]}`；只含 archived，按 `ended_at` 倒序。摘要含 id、group、category_label、phase_label、session_uid、track_id、track_name、driver_name、team_name、started_at、ended_at、message_count、archive_reason、archive_reason_label。
- `GET /api/history/sessions/{id}` → `{"ok": true, "session": {...完整 messages...}}`；404/400 用 JSON `{"ok":false,"message":"…"}`。
- 路径/ID 校验，不能路径穿越；GET 只读。主 AI 会把这些路由加进现有 aiohttp 应用（现有本地请求中间件负责同源）。

页面 `static/history.html`（可被主 AI 路由到 `/history` 与 `/history.html`，资源用绝对路径 `/history.css`、`/history.js`；返回 `/` 的链接）：

1. 标题“历史会话”，整体沿用主界面石墨黑台面 + 暖白纸面 + 信号橙的视觉语言，桌面 1460×920 可用、窄屏可纵向滚动。右上/顶部有“返回赛控台”。
2. 视图切换：**所有对话** / **按车手**。
   - 所有对话：按时间倒序列表，每条醒目标出车手名、赛道（未知则“赛道 #id”或“未知赛道”）、类别、起止日期时间。
   - 按车手：按 `driver_name` 分组/筛选（`未知车手` 一组）；可提供下拉选择，默认能直观看到每组记录。
3. 点击一条记录打开只读对话：消息按时间顺序，区分玩家/工程师/系统；显示每条时间与来源（文字/语音/主动/固定播报）；空消息/空会话显示空状态。
4. 归档原因徽章：手动重置对话、比赛结束、切换比赛阶段、新会话。`manual_reset` 用明显不同的琥珀/橙色标记。
5. 明确提示“关闭软件或刷新不会归档当前对话；点击重置对话会归档并标记为手动重置”。
6. 空态“暂无归档会话”；加载失败重试；不显示任何 API Key/设置；不允许编辑/删除/发送。

## H4. 必须测试（`tests/test_history_module.py`，自建临时目录）

- fresh store → `restore_active() is None`，`list_sessions()==[]`。
- 创建 active、追加消息、更新流式回答、模拟重新实例化 Store（新实例指向同目录）仍恢复完整 active 与消息；退出语义不归档。
- 同一 UID：类型5→6→7 排位赛仍同一 active，`phases` 增加，`list_sessions` 不出现记录。
- 同一 UID：类型6排位赛→类型15正赛：旧记录归档 `category_changed`，新 active 为新记录；10→11→12→15 冲刺排位→正赛类似。
- 不同 UID 同类别：旧记录 `new_session` 归档，新 active。
- `mark_session_end()` → `session_ended`；`rotate_for_reset()` → `manual_reset` 且新 active 独立；hidden 消息和带控制标记文本被拒绝/清洗。
- 超过 160 条后通过 `append_message` 追加的历史记录仍完整（store 不裁剪）。
- 所有对话汇总/按车手字段完整（未知车手/未知赛道不编造）；`get_session` active 返回 None/不可读；损坏 JSON 不使整个 store 崩溃。
- 模块路由用 `aiohttp.test_utils.TestServer` 冒烟 GET 列表/详情/404。
- `node --check pitwall/static/history.js`。

---

# 模块 S：比赛策略 / 赛前会议（`pitwall/strategy.py` + `static/strategy.*`）

## S1. 产品规则（已与用户确认）

1. 页面标题必须叫 **“比赛策略”**（不是转播图的 POSSIBLE RACE STRATEGIES）。
2. 一份草稿包含 1–4 个计划，按顺序自动命名 Plan A、B、C、D；少于 4 个时只存在实际数量。可新增/删除（最少 1、最多 4）。
3. 每个计划停站数 **1–4 停**；stint 数 = 停站数+1；每个 stint 至少 1 圈。
4. 五种干/雨胎：`SOFT` 红、`MEDIUM` 黄、`HARD` 白、`INTERMEDIATE`（半雨）绿、`WET`（全雨）蓝。点击 stint 色块循环切换 `SOFT→MEDIUM→HARD→INTERMEDIATE→WET→SOFT`。不限制雨胎与干胎混用；不要附加“干地两配方”规则。
5. 停站边界语义：`pit_laps=[k1,…,kn]` 表示第 k 圈结束后进站。`1 ≤ k1 < k2 < … < kn ≤ total_laps-1`。区间 `[1..k1] [k1+1..k2] … [kn+1..total_laps]` 分别为各 stint。
6. 每段宽按圈数比例（可设合理最小像素/最小宽度避免字看不清），颜色块显示 `SOFT/MEDIUM/HARD/INTERMEDIATE/WET` 和圈数。
7. **进站用蓝色短粗竖线/标记**，不要转播图里的弯钩连接形状。半雨胎绿、全雨胎蓝，所以蓝进站标记必须加深色/白色描边或突出端头，夹在两条 WET 蓝段之间也清晰可点可拖。
8. 交互：
   - 点击色块切胎（不能误触成拖动）。
   - 每个计划右侧停站数 stepper `− n +` 调 1–4。增加/减少时生成合法默认边界；保持所有不变量。
   - 拖边界/蓝色停站标记：吸附整数圈，`k_i` 被相邻 `k_{i-1}+1` 与 `k_{i+1}-1` 约束；首尾约束至少留 1 圈。整条蓝线约 28–36px 的透明命中范围（视觉保持短粗），鼠标/触控都好点。
   - 点击选中蓝线后在右侧显示精确圈数输入框（number + `−/+` 或回车/失焦提交均可）；输入必须校验，非法值不提交且给出清楚提示/恢复最近合法值。
   - 键盘可达：按钮有 aria-label/focus；色块可用 Enter/Space 切换，边界可用方向键微调（至少基本可用）。
9. **保存并锁定**：整份计划校验通过后原子持久化并锁定；本场已保存后前端只读、所有编辑按钮/拖动/键盘都停用，仍可查看计划列表、颜色/圈数/当前激活计划。后端也必须拒绝修改（409/400），不能只靠前端。
10. 只有保存锁定后的计划才对 AI 有效；草稿永不暴露。此模块不调用 AI；主 AI 负责“保存后的提示音与可选 AI 确认”。

## S2. 遥测门禁与强制设置

- 模块提供一个由主 AI 注入的 `live_provider()` 回调，返回 `None` 或：
  `{"session_uid": "…", "total_laps": 58, "track_id": 10, "track_name": "上海国际赛车场"}`（仅当正赛/冲刺赛遥测 live、非 stale、总圈数有效时主 AI 才返回）。
- **无有效正赛遥测**时：页面仍渲染完整策略 UI，但上面覆盖一层灰色半透明遮罩，下层控制不可操作、不可聚焦；中间提示“目前尚未检测到正在进行正赛，请进入正赛”，下方按钮 **“强制设置模式”**。
- 点击强制设置：出现输入框让玩家手动输入总圈数（整数 2–999；不接受零/负/非整数/超大）；确认后解除遮罩进入手动来源可编辑状态，并继续正常增删停站/切胎/调圈数流程。可取消回遮罩。
- 有真实正赛遥测时：直接解除遮罩，且 `total_laps` 初始/约束用遥测值，不允许手改成别的数字（显示为只读当前圈数）。
- 遥测/手动来源及总圈数需要在状态中明确保存。

## S3. 保存、冲突与修订状态机

存储路径默认 `project_root/data/strategy/`（测试传入 tmp_path）；不得保存 API Key。

**状态**（建议内部结构，导出 snapshot 给前端）：

```json
{
  "schema": 1,
  "scene": {
    "source": "telemetry|manual|none",
    "session_uid": "live uid or null",
    "track_id": 10,
    "track_name": "上海国际赛车场",
    "observed_total_laps": 58,
    "manual_total_laps": null,
    "has_live_race": true
  },
  "saved": {
    "strategy_id": "str_…",
    "revision": 1,
    "total_laps": 58,
    "source": "telemetry",
    "plans": [{"id":"A","compounds":["SOFT","MEDIUM"],"pit_laps":[26]}],
    "active_plan": "A",
    "saved_at": 1798720000.0,
    "locked": true
  },
  "draft": {
    "source": "telemetry|manual|revision",
    "total_laps": 58,
    "plans": [{"id":"A","compounds":["SOFT","MEDIUM"],"pit_laps":[26]}],
    "revision_of": null,
    "updated_at": 1798720000.0
  },
  "conflict": null
}
```

规则：

1. **编辑草稿不发送给 AI**：草稿只存本地磁盘，`GET /api/strategy` 返回给页面；主 AI 只从 `saved` 读取有效策略。
2. **保存**：校验 `draft`（1–4 个计划、连续 Plan A..、每计划 1–4 停、五种胎、边界严格递增、每段≥1圈、总圈数合法）→ 写入 `saved`，`locked=true`，`draft` 可置空/与 saved 镜像；`active_plan` 初始 `"A"`（修订时若旧 active 仍存在则保留有效者）。保存后普通编辑/保存 API 返回 409 “本场策略已保存并锁定，不能再次编辑”。
3. **保存后的真实遥测冲突**（强制手动保存最常见）：
   - 条件：`saved` 已存在且 `saved.source=="manual"`（或保存时总圈数为手动输入），之后有效实时正赛遥测出现且 `live.total_laps != saved.total_laps`（例如手动输入 58、实时读 60）。UI 必须显示明显冲突：两个圈数、来源、提示，不自动改动 `saved.plans`/`total_laps`/`locked`。
   - `conflict = {"id":"cf_…","saved_total_laps":58,"live_total_laps":60,"live_session_uid":"…","detected_at":…,"notified":true}`；只在新冲突出现时返回一次事件 `conflict_started=true`，供主 AI 播放**一次**本地固定 TTS（“检测到比赛圈数与已保存策略不一致，现在可以进入软件重新设置策略；如果不修改，将继续按照原本策略执行。” 主 AI 负责实际 TTS，模块不合成音频）。同一冲突不要每次 GET 重复触发。
   - 手动保存但尚未有实时遥测：不冲突；等实时遥测到达时再比较/绑定。若实时总圈数等于已保存手动总圈数，无冲突，保持锁定。
   - 若 active 已绑定同一 live UID 且 live.total_laps 与已保存（遥测来源）总圈数改变，同样按冲突处理，不自动改。
   - 冲突期间 `saved` 仍是唯一生效策略；若遥测值恢复/变化回一致，可清除 conflict，仍不改 saved。
4. **显式修订流程**（只有冲突才允许）：
   - `request_revision()`：存在 conflict 且 saved 锁定时，创建可编辑的 `draft` 作为旧策略副本（`source="revision"`, `revision_of=saved.strategy_id`），把编辑总圈数设为当前 `live_total_laps`（用于约束/UI；旧边界如超出新总圈数保持原值但不合法，保存前必须由玩家调成合法）。saved 仍保持锁定并生效。
   - 修订保存：用实时合法总圈数/玩家编辑后的 plans 校验通过 → 新 revision `saved.revision+1`、新 strategy_id 或同 id 加修订号、`source="telemetry"`/effective、locked、active保留或A、清 conflict、清修订 draft。旧 saved 可存到 `data/strategy/history/` 或文件内 revisions 列表防丢，但不留给 AI 用。新成功保存前旧策略绝不被替换。
   - 玩家不点修订/取消修订：保留原策略和冲突提示（不再重复 TTS）；旧计划继续生效。
5. **新场次**：有效 live 的 `session_uid` 变化且不是当前绑定的场次 → 旧 saved/draft/conflict 留档不用于新场；新场为未锁定新草稿（total_laps=实测）。旧手动未绑定策略被新 live 绑定时按上面冲突规则；如果已有明确绑定不同 UID 的 saved，不再拿旧策略污染新场。该部分行为要有文档和单测。
6. **AI 切换计划接口**（主 AI 调用）：`store.set_active_plan(plan_id: str) -> dict`；只允许 `saved` 存在、locked、plan_id 在 saved.plans（大小写规范为 A–D）；更新并持久化 `active_plan`，返回新 snapshot；非法抛 `StrategyError(code,message)`，原值不变。主 AI 用隐藏控制协议调用，本模块不接 AI。
7. 首次打开无任何草稿且无 live：UI 在遮罩下显示一个默认草稿模板（Plan A，1 停，SOFT+MEDIUM，边界合理占位，例如总圈数占位值仅用于显示、在强制输入或遥测到达前不可保存/不可改）；也可空模板但遮罩下需保持完整可见的示意。强制模式确认总圈数后生成合法默认边界（例如按圈数大致一半），5 种颜色都可选。无 live 无手动时直接保存必须失败。

## S4. 导出与路由契约

`pitwall/strategy.py` 至少导出：

```python
COMPOUNDS = ("SOFT","MEDIUM","HARD","INTERMEDIATE","WET")
MIN_PLANS = 1
MAX_PLANS = 4
MIN_STOPS = 1
MAX_STOPS = 4
class StrategyError(Exception):
    def __init__(self, message: str, code: str = "invalid", status: int = 400): ...
class StrategyStore:
    def __init__(self, root: pathlib.Path | None = None,
                 event_sink: Callable[[dict], Any] | None = None) -> None: ...
    def observe_live(self, live: dict | None, *, now: float | None = None) -> dict:
        # 返回最新 snapshot；内部检测新场/冲突，并在“新冲突第一次出现”时调用一次 event_sink
        # event_sink 收到 {"type":"conflict_started","conflict":{...}}，同一次冲突只发一次
    def snapshot(self) -> dict: ...
    def update_draft(self, total_laps: int, plans: list[dict]) -> dict: ...
    def begin_manual(self, total_laps: int) -> dict: ...
    def save(self, total_laps: int | None = None, plans: list[dict] | None = None) -> dict: ...
    def request_revision(self) -> dict: ...
    def cancel_revision(self) -> dict: ...
    def set_active_plan(self, plan_id: str) -> dict: ...

def register_strategy_routes(app: web.Application, store: StrategyStore,
                             live_provider: Callable[[], dict | None]) -> None: ...
```

`plans` 输入与存储形状：`[{"id":"A","compounds":["SOFT","MEDIUM"],"pit_laps":[26]}]`（不存 start/end 派生值；渲染时按累计圈数算长度，避免不一致）。

`register_strategy_routes` 自己注册处理函数（模块内实现响应 JSON，统一 `{"ok":bool,"message":str,...}`；错误 status 400/404/409；不要依赖主 AI 的 `_jok/_jerr`）：

- `GET /api/strategy` → 调用 `store.observe_live(live_provider())`，返回 `{"ok":true,"state":snapshot}`。主 AI 构造 `StrategyStore(root, event_sink=主AI处理器)`，也会在自己的后台 tick 调 `store.observe_live(...)`；无论谁先发现新冲突，`event_sink` 只被调用一次，主 AI 在回调里播放一次本地固定 TTS。**要求：同一次冲突只产生一次 `conflict_started` 事件；重复 GET/observe 不再触发。**
- `POST /api/strategy/draft` body `{"total_laps":58,"plans":[...]}` → `store.update_draft(...)` 成功 `{"ok":true,"state":...}`；锁定时409。
- `POST /api/strategy/manual` body `{"total_laps":N}` → `begin_manual(N)`；非法400。
- `POST /api/strategy/save` body 可选 `{"total_laps":N,"plans":[...]}`；无 body 就保存已有草稿；成功 `{"ok":true,"state":...,"saved":true}`。
- `POST /api/strategy/revision` → conflict 才允许，返回更新 snapshot；否则409/400。
- `POST /api/strategy/revision/cancel` → 丢弃修订草稿保留原 saved/冲突状态；成功 snapshot。
- 主 AI 也可直接调用 `store` 方法；本模块不调用任何模型、不处理任何 AI 指令、不播音频。保存提示音/可选 AI 确认/切换计划/进站提示都在主 AI 集成层。
- 前端 JS 页面 `strategy.html/css/js` 使用上述路由；静态资源绝对路径 `/strategy.css`、`/strategy.js`，返回 `/` 链接。HTML/CSS/JS 全由你自包含设计。

## S5. 页面视觉/交互要求（UI 验收）

- 与主界面统一：深色石墨底 + 信号橙/暖白字体，标题“比赛策略”，可读的 Plan A–D 卡片。不要照搬转播截图弯钩和 “POSSIBLE RACE STRATEGIES”。
- 每个 plan 一行/卡：左侧 `PLAN A` + 条，右侧停站 stepper 和选中蓝线的精确输入。
- 条内：
  - 色块宽度按该 stint 圈数比例（且小段不能缩到点不到，可设 min-width；整体保持比例直观）；色块内显示轮胎全称/中文 + 圈数，对比度达标（黄底黑字、白底深字、绿/蓝底白/深字清晰）。
  - 蓝线是独立可聚焦 drag handle/按钮，与色块不混淆；宽 hit area；有 hover/active/selected 和 disabled 样式；触屏用 pointer events + pointer capture。
  - 拖动虚线/实时显示目标进站圈，松手提交合法整数；冲突边界夹紧；不能出现重叠/负宽/0圈段。
  - 输入框错误显示在对应 plan 附近；保存时若有任何不合法，不请求成功、指出哪条计划哪处。
- 遮罩态：整片编辑器可见但被灰色半透明层盖住，无法点击/键盘操作，遮罩中间显示提示与强制按钮。强制输入对话框/浮层可键盘 Enter 确认/Esc 取消；错误输入有说明。
- 已锁定：明显“已保存并锁定”徽章、保存/编辑全部禁用、核心信息仍清晰可读；“当前计划”徽章显示 active（可能由主 AI 后续通过状态更新）。
- 冲突态：明显警告条显示“手动策略总圈数 X / 实时遥测 Y 不一致”，说明不修改将按原策略；主按钮“重新修改策略”进入修订编辑，另有“取消修订/保持原策略”。普通编辑入口在非冲突锁定态不可用。
- 无外部资源、无 `eval`、不用 `innerHTML` 写服务端/用户数据。

## S6. 必须测试（`tests/test_strategy_module.py`，自建 tmp_path）

- 校验全矩阵：计划数 0/1/4/5；停站数 0/1/4/5；每种胎包括半雨/全雨；边界为0、负数、非整数、重复、乱序、等于总圈、超过总圈；stint为0圈；总圈数非法。合法边界通过，非法抛 `StrategyError` 且有中文消息。
- 增加/减少停站不会产生非法值（若模块导出默认生成 helper，测试之；UI JS 逻辑由 Node 语法和浏览器手测）。
- 草稿持久化：update_draft → 新 Store 同目录恢复；saved 为空时帧不暴露；保存后 `saved.locked=True`；draft 后续 update/save 普通路径409；磁盘原子写/损坏文件降级有测试或明确行为。
- 手动模式：begin_manual 圈数校验、保存锁定、无 live 时 GET snapshot source=manual、无保存时 update_draft 拒绝或需要有效手动/live（按契约测试）。
- 冲突：手动保存58 → live.total_laps=60 → `conflict` 字段正确、`saved.plans/total_laps` 完全不变、`event_sink` 的 `conflict_started` 事件只出现一次（多次 observe/GET不重复）；值一致无冲突；值恢复清冲突但不改saved。
- 修订：无冲突 request_revision 拒绝；有冲突后旧策略仍 saved active；修订草稿保存非法边界失败且旧策略不变；合法新计划保存后 revision 增加/新总圈生效/冲突清除/active保留有效；取消修订保留旧策略；旧修订可留档最好。
- 新场 UID：旧的绑定 saved 不污染新 live 草稿；旧策略留档/不用于新场。
- `set_active_plan`：未保存/不存在/非法/大小写/锁定有效计划；成功只改 active，不泄露/不改 plans。
- 路由用 aiohttp TestServer 冒烟：GET /api/strategy、POST draft/manual/save/revision/cancel，409 状态、非法 JSON/越界返回 ok false。
- `node --check pitwall/static/strategy.js`。有浏览器截图/手动测试更好（不强制自动化）；至少用 JS 纯函数测试校验/布局算法（若分离）或人工检查关键路径。

---

# 交付报告模板（写入 `docs/COMPANION_AI_REPORT.md`）

```markdown
# Companion AI 交付报告
## 新增文件
…
## 模块 H 导出与数据位置
…
## 模块 S 导出与数据位置
…
## 测试命令与结果
…
## 已知假设/未完成项
…
```

不要修改 `docs/EXECUTION_PLAN_v1.8.md` 或本交接文档。完成两个模块并自测通过后向主 AI 汇报即可，后续接入由主 AI 完成。
