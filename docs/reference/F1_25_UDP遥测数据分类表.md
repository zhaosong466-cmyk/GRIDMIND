# EA SPORTS F1 25 遥测（UDP Telemetry · format 2025）数据分类表

> 第三方软件通过 UDP 接收游戏主动推送的遥测流。**共 16 种数据包（Packet ID 0–15），每包固定 29 字节包头，最多 22 辆车；15 个定长包按最大容量展开合计 8,031 个标量值（不含 Event 与包头），事件包覆盖 21 种事件。**

## 一、按类别总览

| 序号 | 类别 | 数据包 | Packet ID | 发送频率 | 包大小（字节） | 单包最大数值个数 * | 能读到的核心数据 | 生效条件 / 备注 |
|---:|---|---|---:|---|---:|---:|---|---|
| 1 | 车辆运动学 | Motion | 0 | 随发送频率设置（sendRate） | 1,349 | 396 | 每辆车的世界坐标（X/Y/Z）、世界速度（X/Y/Z）、前进/右方向向量、三轴 G 值、偏航/俯仰/滚转角 | 仅玩家在操控车辆时发送；最多 22 辆车 |
| 2 | 赛事与环境信息 | Session | 1 | 2 次/秒 | 753 | 640 | 天气、赛道/气温、赛道与总圈数、会话类型与剩余时间、安全车/红旗/VSC 次数、规则与所有辅助设置、AI 难度、周末结构与赛段距离等 | 每个会话固定推送；含 21 个裁判区旗语样本与最多 64 条天气预报 |
| 3 | 圈速、名次与计时 | Lap Data | 2 | 随发送频率设置（sendRate） | 1,285 | 728 | 每辆车的上一圈/当前圈用时、三个计时段、距前车与距领跑者差距、名次、圈数、位置与里程、进站次数与各段停站计时、罚时/警告、发车位、车手状态、测速点最快速度 | 最多 22 辆车；另含计时赛个人最佳/对手车辆索引 |
| 4 | 赛事事件通知 | Event | 3 | 事件发生时立即发送 | 45 | 1 个事件码 + 最多 7 个明细值 | 4 字符事件码 + 事件明细。可读 21 种事件：会话开始/结束、最快圈、退赛及原因、DRS 启用/禁用、队友进站、格子旗、胜者、处罚、测速点、起跑灯/熄灯、Drive Through/Stop-Go 已执行、闪回、按键状态、红旗、超车、安全车、碰撞 | 离散事件；每包只是一个事件，明细字段按事件码解释（联合体，最长明细为 Penalty 7 个字段） |
| 5 | 参赛者 / 车手资料 | Participants | 4 | 每 5 秒 1 次 | 1,284 | 551 | 活跃车辆数；每位参赛者是否 AI、车手 ID、网络 ID、车队、是否 My Team、车号、国籍、姓名、遥测公开设置、在线名显示、平台、F1 World 技术等级，以及 2025 新增的 4 色涂装 RGB | 最多 22 人；按车辆索引对应；联机玩家名可能显示为平台 ID 或受 Show online names 控制 |
| 6 | 车辆调校 | Car Setups | 5 | 2 次/秒 | 1,133 | 507 | 每辆车的完整调校：前/后翼、油门/收油差速、前后外倾角与束角、前后悬挂、防倾杆、车身高度、刹车压力与偏置、发动机制动、四轮胎压、配重、载油量；玩家下次进站后的前翼值 | 多人对局中只能看到自己的调校，其他玩家车辆为空；观众看不到任何车调校 |
| 7 | 驾驶输入与车体遥测 | Car Telemetry | 6 | 随发送频率设置（sendRate） | 1,352 | 685 | 每辆车：速度、油门、转向、刹车、离合、挡位、引擎转速、DRS、换挡指示灯；四轮刹车温度、轮胎表面温度、轮胎内部温度、胎压、接触路面类型、引擎温度；玩家 MFD 面板与建议挡位 | 最多 22 辆车；不受 Your Telemetry 隐身限制 |
| 8 | 赛车状态 / 动力与策略 | Car Status | 7 | 随发送频率设置（sendRate） | 1,239 | 550 | 每辆车：TC/ABS、燃油混合比、前刹车偏置、维修区限速器、油量/油箱容量/剩余可跑圈数、最高与怠速转速、挡位数、DRS 允许与激活距离、轮胎实际/视觉配方与胎龄、赛会旗语、ICE 与 MGU-K 功率、ERS 储能/模式/本圈回收与部署、网络暂停 | 最多 22 辆车；解限字段在他人遥测受限（Restricted）时被置 0 |
| 9 | 最终成绩与排名 | Final Classification | 8 | 赛后结果屏每 5 秒 1 次 | 1,042 | 793 | 正式完赛结果：每辆车最终名次、完成圈数、发车位、积分、进站次数、成绩状态与 2025 新增的 resultReason、最快单圈、总比赛用时（不含罚时）、累计罚时与处罚次数、轮胎段数以及最多 8 段的实际配方/视觉配方/结束圈号 | 正赛结束后的结果界面发送；最多 22 辆车；适合网络延迟导致最终帧丢数据的多人赛 |
| 10 | 多人游戏房间信息 | Lobby Info | 9 | 身处多人游戏大厅时 2 次/秒 | 954 | 221 | 大厅人数与每位玩家：是否 AI、所选车队、国籍、平台、名称、车号、遥测公开设置、是否显示在线名、F1 World 技术等级、准备/观战状态 | 仅多人游戏大厅有意义；最多 22 人；比赛中不一定更新 |
| 11 | 车损、磨损与故障 | Car Damage | 10 | 10 次/秒（见备注） | 1,041 | 748 | 每辆车：四轮轮胎磨损%、轮胎损伤%、刹车损伤%、2025 新增四轮起泡%；前左/前右翼、后翼、底板、扩散器、侧箱、变速箱、引擎损伤%；DRS/ERS 故障、引擎爆缸/抱死；MGU-H、ES、CE、ICE、MGU-K、TC 六项引擎部件磨损% | 最多 22 辆车；标★字段在他人遥测受限时被置 0；规范正文标 10 次/秒，FAQ 的 60Hz 示例写成 2 次/秒，实际以抓包为准 |
| 12 | 单圈历史与轮胎使用历史 | Session History | 11 | 20 次/秒，但按车辆轮转（每包只有一台车） | 1,460 | 831 | 指定车辆整场的历史：最多 100 圈，每圈单圈时间、三段各自的毫秒与分钟部分、圈与三赛段有效位；最多 8 段轮胎使用的结束圈号、实际配方与视觉配方；以及本车最佳圈/最佳各赛段所在圈号 | 每个包只含 m_carIdx 指定的一台车（20 车时每车约每秒更新 1 次）；正赛结束后在最终排名包之后对全部车辆一次性补发；不是 22 车同包 |
| 13 | 轮胎套组明细 | Tyre Sets | 12 | 20 次/秒，按车辆轮转（每包只有一台车） | 231 | 182 | 指定车辆在本场可用的 20 套轮胎（13 套干胎 + 7 套雨胎）逐套明细：实际/视觉配方、磨损%、是否可用、推荐会话、剩余寿命、推荐最大圈数、相对当前胎的圈速差、是否正在装配；以及当前装配的索引 | 每包只含 m_carIdx 一台车；最多 20 套；在多人对局中其他玩家的 Tyre Sets 整包数据被清零（Your Telemetry=Restricted） |
| 14 | 扩展运动 / 物理（车架与悬挂） | Motion Ex | 13 | 随发送频率设置（sendRate） | 273 | 61 | 仅玩家车的高精度物理：四轮悬挂位置/速度/加速度、轮速、滑移率、滑移角、侧向力、纵向力、垂直力；重心高度；本地坐标速度、角速度、角加速度；前轮转角；前后木板气动高度、前后悬挂侧倾角、底盘偏航与 2025 新增俯仰角、四轮外倾角及外倾增益 | 只包含玩家自己驾驶的车（面向运动平台/模拟器）；不受 Your Telemetry 限制影响 |
| 15 | 计时赛专属数据 | Time Trial | 14 | 1 次/秒（仅计时赛模式） | 101 | 36 | 三套成绩数据（玩家本场最佳、个人最佳、对手）：车辆索引、车队、单圈时间、三段各自时间（毫秒）、TC/换挡辅助/ABS 设定、性能是否平衡、是否自定义调校、该圈是否有效 | 只在计时赛（Time Trial）模式发送，其他模式没有此包 |
| 16 | 每圈起始位置（名次变化图） | Lap Positions | 15 | 1 次/秒 | 1,131 | 1,102 | 2025 新增。每圈发车/开始时每辆车所处名次，可直接画全场名次变化图：本包有效圈数、起始圈下标、每圈每车的位置（0 表示无记录）。最多 50 圈×22 车/包，超过 50 圈分多包发送 | F1 25 新增；数组 [50][22]；m_lapStart 区分不同分片，合并后可还原整场 |
| | **合计** | **15 个定长包** | | | | **8,031** | **不含 Event，不含 29 字节包头** | Event 单事件多态，另计 |

\* **单包最大数值个数**：把一个包的全部定长数组、每车/每人数组按协议最大容量展开后的标量值个数（四轮胎压算 4 个、22 车遥测算 22 份、100 圈历史算 100 份）；字符串按 1 个文本值计，不含 29 B 包头（12 个字段）。

## 二、关键结论

- **按类别从多到少**：Lap Positions 1,102 ｜ Session History 831 ｜ Final Classification 793 ｜ Car Damage 748 ｜ Lap Data 728 ｜ Car Telemetry 685 ｜ Session 640 ｜ Participants 551 ｜ Car Status 550 ｜ Car Setups 507 ｜ Motion 396 ｜ Lobby Info 221 ｜ Tyre Sets 182 ｜ Motion Ex 61 ｜ Time Trial 36。
- **不是一局只发一次**：整场是持续 UDP 流。Motion、Lap Data、Car Telemetry、Car Status、Motion Ex 等按游戏里设置的 sendRate 推送；Session、Car Setups 每秒 2 次；Participants 每 5 秒；Car Damage 规范正文写每秒 10 次（FAQ 示例写 2 次，存在矛盾）；Final Classification 仅赛后结果屏每 5 秒；Session History、Tyre Sets 每秒 20 次但按车轮流。**整场累计量取决于时长、频率与丢包，协议不封顶。**
- **每包另带 29 B 公共包头**：m_packetFormat、m_gameYear、游戏版本、m_packetVersion、m_packetId、m_sessionUID、m_sessionTime、m_frameIdentifier、m_overallFrameIdentifier、m_playerCarIndex、m_secondaryPlayerCarIndex。
- **联机看对方设置**：对方 Your Telemetry = Restricted（默认）时，其 Car Status 的油量/燃油混合/ERS/功率等字段、Car Damage 的损伤/磨损等字段、整包 Tyre Sets 都被置 0；Car Setups 永远只能看自己的；Motion Ex 只有自己的车。
- **条件发送**：Time Trial 仅计时赛；Lobby Info 仅多人车库；Final Classification 仅赛后；Event 仅事件发生；Session History/Tyre Sets 每包只有一台车；Motion 仅玩家驾驶时。

## 三、事件包 Event（Packet ID 3，45 B）可读到的 21 种事件

| 事件码 | 事件 | 中文含义 | 明细字段数 | 明细字段 |
|---|---|---|---:|---|
| `SSTA` | Session Started | 会话开始 | 0 | —（无附加明细） |
| `SEND` | Session Ended | 会话结束 | 0 | —（无附加明细） |
| `FTLP` | Fastest Lap | 有人创造最快圈 | 2 | vehicleIdx (uint8)：创造最快圈的车辆索引；lapTime (float)：该圈用时（秒） |
| `RTMT` | Retirement | 有车退赛 | 2 | vehicleIdx (uint8)：退赛车辆索引；reason (uint8)：退赛原因：0 无效，1 退赛，2 完赛，3 终极大伤，4 不活跃，5 圈数不足，6 黑旗，7 红旗，8 机械故障，9 跳过，10 模拟（reason 为 2025 新增） |
| `DRSE` | DRS Enabled | 赛会启用 DRS | 0 | —（无附加明细） |
| `DRSD` | DRS Disabled | 赛会禁用 DRS | 1 | reason (uint8)：禁用原因：0 湿滑赛道，1 安全车出动，2 红旗，3 未达最低圈数 |
| `TMPT` | Team Mate In Pits | 队友进入维修区 | 1 | vehicleIdx (uint8)：队友车辆索引 |
| `CHQF` | Chequered Flag | 格子旗挥动 | 0 | —（无附加明细） |
| `RCWN` | Race Winner | 比赛胜者产生 | 1 | vehicleIdx (uint8)：胜者车辆索引 |
| `PENA` | Penalty Issued | 赛会发出处罚 | 7 | penaltyType (uint8)：处罚类型（见官方附录）；infringementType (uint8)：违规类型（见官方附录）；vehicleIdx (uint8)：被罚车辆索引；otherVehicleIdx (uint8)：相关另一辆车索引；time (uint8)：获益/执行时间（秒）；lapNum (uint8)：违规发生圈；placesGained (uint8)：因此获得/失去的名次 |
| `SPTP` | Speed Trap Triggered | 测速点被触发 | 6 | vehicleIdx (uint8)：触发车辆索引；speed (float)：最高速度（km/h）；isOverallFastestInSession (uint8)：是否本场全场最快（1 是）；isDriverFastestInSession (uint8)：是否该车手本场最快（1 是）；fastestVehicleIdxInSession (uint8)：本场最快车辆索引；fastestSpeedInSession (float)：本场最快速度（km/h） |
| `STLG` | Start Lights | 起跑灯亮起/数量变化 | 1 | numLights (uint8)：当前亮起的灯数 |
| `LGOT` | Lights Out | 起跑灯熄灭（发车） | 0 | —（无附加明细） |
| `DTSV` | Drive Through Penalty Served | Drive Through 罚时已执行 | 1 | vehicleIdx (uint8)：被执行处罚的车辆索引 |
| `SGSV` | Stop-Go Penalty Served | Stop-Go 罚时已执行 | 2 | vehicleIdx (uint8)：被执行处罚的车辆索引；stopTime (float)：本次停站耗时（秒；2025 新增） |
| `FLBK` | Flashback | 触发闪回 | 2 | flashbackFrameIdentifier (uint32)：闪回到的帧号；flashbackSessionTime (float)：闪回到的会话时间（秒） |
| `BUTN` | Button Status | 按键状态变化 | 1 | buttonStatus (uint32)：按键位掩码（bit0 到 bit30，见官方附录 Button flags） |
| `RDFL` | Red Flag | 红旗出示 | 0 | —（无附加明细） |
| `OVTK` | Overtake | 发生超车 | 2 | overtakingVehicleIdx (uint8)：超车车辆索引；beingOvertakenVehicleIdx (uint8)：被超车辆索引 |
| `SCAR` | Safety Car | 安全车事件 | 2 | safetyCarType (uint8)：安全车类型：0 无，1 实体，2 虚拟，3 编队圈；eventType (uint8)：事件：0 出动，1 返回中，2 已返回，3 恢复比赛 |
| `COLL` | Collision | 两车发生碰撞 | 2 | vehicle1Idx (uint8)：碰撞车辆 1 索引；vehicle2Idx (uint8)：碰撞车辆 2 索引 |

> Event 每包只有 1 个事件码，明细按事件码解释为不同的联合体分支；15 种带明细（最少 1 个、最多 7 个，PENA 最多），6 种无明细。

## 四、口径、来源与校验

- **口径**：标量按线上基本类型逐个计；数组按元素展开、对象数组按最大份数展开；`m_name`（char[32]）按 1 个文本值计。按最大容量统计，不代表所有模式都填满；实际活跃车辆数看 Participants 的 `m_numActiveCars`（F1 正赛通常 20 辆，结构槽位最大 22）。
- **编码**：全部 little-endian、packed 无填充；四轮顺序 `[0]`左后 RL、`[1]`右后 RR、`[2]`左前 FL、`[3]`右前 FR。
- **校验**：对每个包按字段类型字节数 × 数组长度 × 份数 + 29 B 包头求和，15 个定长包全部与规范包长逐一相等。
- **来源**：EA SPORTS F1 25 UDP Specification（format 2025，官方论坛 F1 Games Info Hub：https://forums.ea.com/blog/f1-games-game-info-hub-en/ea-sports-f1-25-udp-specification/12187347）；对照 [MacManley/f1-25-udp](https://github.com/MacManley/f1-25-udp)（README 转载规范结构体、包大小与受限字段清单）及 [ashwin-nat/pits-n-giggles 的 lib/f1_types](https://github.com/ashwin-nat/pits-n-giggles/tree/main/lib/f1_types) 各包 2025 格式定义交叉核对。整理日期：2026-12-22。
- **F1 26 区分**：2026 格式才有 Car Telemetry 2、ERS 每圈回收上限、Active Aero 等新增，本表只列 F1 25。

完整 356 行字段明细（英文 wire 字段名、类型、数组长度、中文含义、受限标记）与逐包校验见同目录 Excel 工作簿《F1_25_UDP遥测数据分类表.xlsx》的“02 字段明细”“05 校验对照”。
