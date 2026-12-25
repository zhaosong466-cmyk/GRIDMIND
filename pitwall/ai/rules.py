"""Fixed 2025 Formula 1 rule knowledge and deterministic answer guardrails.

The LLM receives RULES_KNOWLEDGE_2025 on every request, regardless of how the
user edits the persona prompt. Because a probabilistic model can still recite
outdated rules (notably refuelling, legal until 2009), every generated sentence
also passes through a deterministic compliance guard *before* it is displayed
or sent to TTS. Known high-risk contradictions are replaced with corrections.

Scope: F1 25 / 2025 regulations baseline. In-game race-control messages and
mode settings remain authoritative for the actual session.
"""
from __future__ import annotations

import re
from typing import Any

RULES_KNOWLEDGE_2025 = """【F1 2025 强制规则基线 — 优先级高于旧印象、一般赛车常识或模型记忆；适用于 F1 25】
1. 不得建议任何形式的赛中加油。F1 自2010年起禁止正赛进站加油；2025 F1 25 赛车只能在赛前装载燃油，比赛中不能进站加油、补油、加注或让车队额外送油。遥测里的燃油余量/可跑圈数不足时，只能建议节省燃油、调整燃油混合比或 ERS 部署、滑行、改变驾驶节奏/目标或调整停站计划；不能用“进站补油/加油”解决，也不要把燃油不足说成可靠进站补油。
2. 积分：正赛前十名 25-18-15-12-10-8-6-4-2-1；冲刺赛前八名 8-7-6-5-4-3-2-1。自2025赛季起，最快圈额外1分已取消，任何名次刷最快圈都不加锦标赛积分（冲刺赛同样没有最快圈积分）。赛程因红旗等严重缩短时的积分折算按赛会规则/成绩页面，不要凭空套用全分或自创比例。
3. 轮胎：干地正赛通常要求至少使用两种不同的干胎配方（湿地/雨胎/红旗等规则豁免以赛会为准）；半雨胎、全雨胎不算两种干胎之一。冲刺赛没有强制进站，也没有强制使用两种配方的要求，只有轮胎/车损等实际需要或规则要求时才进站。不要建议干地正赛全程只用一套干胎而不核查是否已满足两配方规则。
4. 进站：只用于换胎、维修/更换部件、调整前翼、执行罚时等；不存在加油环节。停站本身没有固定最短秒数，实际用时取决于换胎与执行罚时；维修区限速、是否封闭维修区以遥测/赛会为准。不要建议在维修区限速器开启时超速，也不要建议逆行或危险释放。
5. 处罚：常见有5秒/10秒时间罚时、Drive-through（穿过维修区不停车）、Stop-go（指定位置停车10秒）、发车格罚退、取消资格等；时间罚时可在进站时加到停站作业中，或按规则加在比赛成绩上。是否执行、何时执行以赛会/游戏 HUD 与遥测中的未执行罚时为准。不要自行宣称“罚5秒一定免罚”或编造具体判罚。超级驾照罚分是另一套制度：通常12个月内累计12分将触发一场禁赛，罚分满12个月清除；它与锦标赛积分无关。遥测没有给出驾照罚分时不要编造数字。
6. 旗语与程序：黄旗/双黄旗须减速、该区域禁止超车并准备停车；蓝旗须让后方更快车通过，阻挡多次可受罚；红旗表示比赛暂停/中止并遵循赛会程序，不等于自动结束或自动夺冠；安全车/VSC 期间禁止违规超车并遵守 delta/限速，通常允许进站但维修区可能被赛会关闭，必须以指示为准；绿旗表示该区域恢复比赛。不要建议无视旗语、切弯获利或在黄旗/VSC下超车。
7. DRS 只在赛会启用的指定区域、满足规则和遥测 `DRS 允许` 时使用；黄旗、VSC、安全车或大雨等情况下可能被禁用。没有遥测依据不要声称“现在一定能开 DRS”。最终以游戏遥测的 DRS 允许/激活距离为准。
8. 2025 技术基线：1.6 升 V6 涡轮增压混合动力单元，带 MGU-K/MGU-H 与能量回收；动力单元部件有全年配额，超配额通常导致发车格罚退，但遥测只能看到磨损/故障，不能据此编造剩余配额或确定罚退。2025 是地效赛车且没有2026年的主动空气动力学/新引擎规则；不要把2026规则、其他赛事规则或旧 F1 规则套用到本作。
9. 本应用服务的是 EA SPORTS F1 25；游戏可自定义赛程、难度、规则与辅助，游戏内实际显示/赛会指令优先。先遵守会话模式与圈种：排位赛/练习赛不谈正赛策略或超车名次，出场圈/回场圈不能当飞驰圈；这是专业交流前提。数据被 Restricted 清零或不在遥测里的信息，不得当成已知事实或虚构精确值；但策略判断允许依据遥测、概率和比赛经验预测（例如出站交通、进站后位置），用“大概、大概率、很可能、预计、我倾向、约”自然表达，说明一句依据即可。不要动辄以“看不到/无法百分百确定”拒绝推断，也不要重复免责声明；只有完全无依据、数据过期或会影响规则合规时才简短说明不确定，并仍给出可执行的下一步或备选。
10. 你只能建议，不能声称已经向车队/赛会请求、已经更改设定、已经执行罚时或控制车辆；永远由车手做最终决定。
11. 【内部规则，禁止向车手复述】以上规则基线是内部合法性护栏，不是给车手的台词。日常回答、建议和主动提醒中不要主动引用或解释规则条文，不要出现“F1正赛不能进站加油/补油”“燃油只能在赛前装载”“最快圈积分已取消”“干地正赛必须两配方/冲刺赛没有强制进站”“根据2025规则”等规则复述或免责声明；需要给合规建议时直接说动作（例如“余量偏紧，用稀混合、滑行，收紧完赛目标”）。只有车手明确问“规则是什么/能不能加油/积分怎么算”等规则问题时才回答对应规则。"""


_REFUEL_STRONG = re.compile(
    r"(?:进站|停站|维修区|P房|pit[\s-]*(?:lane|stop|box))[^。！？!?；;\n]{0,10}?(?:加油|补油|加注燃油|加燃油|补充燃油|添加燃油|补加燃油|加注|油量)"
    r"|(?:补油|补加燃油|赛中加油|比赛中加油|比赛中再次加油)"
    r"|(?:加注燃油|补充燃油|添加燃油|加燃油|额外送油|额外燃油)"
    r"|(?:进站|停站|维修区|P房)[^。！？!?；;\n]{0,8}?(?:加一次油|加些油|加点油|加满油)"
    r"|\b(?:refuel\w*|refuelling|refueling|fuel\s+top[\s-]?up|top\s+up\s+(?:the\s+)?fuel|add\s+(?:more\s+|some\s+)?fuel)\b",
    re.IGNORECASE,
)
_REFUEL_NEG_BEFORE = re.compile(
    r"(?:不能|不得|不可|不准|不允许|禁止|严禁|无法|没法|不会|不再|无需|不需要|不必|不建议|不要|不应|不该|避免|杜绝|切勿|勿|并非|不是|而非|而不是|没有|取消|废除|废止|不存在|别再|别想|别去|不可能)"
    r"(?:再|通过|靠|用|试图|想着|想|进行|尝试|选择|安排|评估|考虑|接受|允许|在(?:比赛|正赛|赛中|赛程)?中?|在)?\s*$"
    r"|(?:只能|只可|仅可|仅在|只有在|必须在|需要在)?\s*(?:赛前|发车前|比赛开始前|正赛前)(?:装载|加注|补充|准备|完成)?\s*$"
    r"|\b(?:not|never|no\s+longer|prohibit(?:ed|s)|forbid(?:den)?|banned|cannot|can't|isn't|is\s+not|won't|without|instead\s+of|illegal|disallowed|no)\s*$",
    re.IGNORECASE,
)
_REFUEL_NEG_AFTER = re.compile(
    r"^\s*(?:了)?\s*(?:"
    r"(?:并)?不是(?:合法|合规|允许|可行|正确|建议|好主意|办法)"
    r"|并不(?:合法|合规|允许|可行|代表可以)"
    r"|(?:早已|已经|均|都|也)?(?:被)?(?:禁止|不允许|不准|取消|废除|不存在|违法)"
    r"|(?:是)?(?:不可能|不可行|行不通|做不到|不合法|违规|犯规|无效|受限|错误|误导|谣言|办法|可行|不可取|不行)"
    r")"
    r"|\b(?:is|are)\s+(?:not\s+allowed|prohibited|forbidden|banned|illegal|disallowed|impossible|not\s+possible|no\s+longer\s+allowed)\b"
    r"|\b(?:prohibited|forbidden|banned|illegal|disallowed)\b",
    re.IGNORECASE,
)
_FASTEST_LAP = re.compile(r"最快圈|最快单圈|最快的一圈|fastest\s+lap", re.IGNORECASE)
_FL_POINT = re.compile(
    r"(?:加|拿|得|获取|获得|赢得|奖励|赚|得到|拿到|多得|再有|有|进账|入账|奖励).{0,10}?(?:1|一|１)?\s*(?:个)?\s*(?:额外)?(?:积分|分)"
    r"|(?:积分|分).{0,6}?(?:奖励|入账|到手|进账)"
    r"|(?:extra|bonus|one|1|a)\s+point|\+\s*1\s*(?:point|pt)\b",
    re.IGNORECASE,
)
_FL_POINT_NEG = re.compile(
    r"不再|没有|取消|废除|废止|取消掉|不计|不加|不得|不能|不会|无额外|没有额外|没有最快圈积分|并非|不是|无需|无需为|不为|拿不到|得不到|别想|无法获得|\b(?:no|not|never|abolished|scrapped|removed|doesn't|does\s+not|without)\b",
    re.IGNORECASE,
)
_SPRINT = re.compile(r"冲刺赛|\bsprint\b", re.IGNORECASE)
_SPRINT_STOP = re.compile(r"(?:必须|强制|至少|一定要|硬性要求|规定).{0,12}(?:进站|停站|一停|换胎|停一次|停站一次|进站一次)|(?:必须|强制|至少).{0,5}(?:一停|进站|停站)", re.IGNORECASE)
_SPRINT_NEG = re.compile(r"没有强制|不强制|不要求|不需要|无需|不必|不用|并非必须|不是必须|没有(?:强制)?进站|no\s+mandatory|not\s+required|no\s+required", re.IGNORECASE)

_DRY_RACE_STOP = re.compile(
    r"(?:正赛|干地|干胎|race)[^。！？!?；;\n]{0,22}?(?:零进站|零停站|零停|不进站|无需进站|不用进站|不需要.{0,3}进站|不必.{0,3}进站|不换胎|一套(?:干)?胎.{0,8}(?:跑完|到底|完赛)|一停到底|全程不.{0,3}(?:进站|换胎))"
    r"|(?:零进站|零停站|一套(?:干)?胎.{0,8}跑完).{0,12}(?:正赛|干地|夺冠|完赛)",
    re.IGNORECASE,
)
_DRY_RACE_EXEMPT = re.compile(
    r"两种(?:不同)?(?:干胎|干地|配方)|两套(?:干)?胎|双配方|已经?满足|已完成(?:两种|配方)|已用(?:过)?两种|不同(?:的)?(?:干胎)?配方|冲刺赛|\bsprint\b|湿地|雨胎|雨战|雨天|半雨|全雨|下雨|降雨|红旗|赛会允许|规则豁免|特殊豁免|强制进站",
    re.IGNORECASE,
)

CORRECTIONS: dict[str, str] = {
    "refuel_forbidden": "燃油余量不够就优先用稀混合、滑行和调整节奏把油省出来，同时相应收紧完赛目标。",
    "fastest_lap_point_removed": "这一圈把重点放在圈速和轮胎管理上，不用为最快圈额外分心。",
    "sprint_no_mandatory_stop": "冲刺赛按当前轮胎状态、车损和赛道位置决定是否进站，重点看实际需要。",
    "dry_race_two_compounds": "如果接下来还要进站，提前备好与已用配方不同的干胎；决定停站前先把配方安排算清楚。",
}
# English styles must stay English even when a generated sentence is replaced
# locally. These are action-only fallbacks (same policy codes as CORRECTIONS).
CORRECTIONS_EN: dict[str, str] = {
    "refuel_forbidden": "If fuel is tight, save it with lift and coast, a leaner fuel mix and a managed pace, and adjust your finish target to match.",
    "fastest_lap_point_removed": "Keep this lap focused on lap time and tyre management; don't let anything else distract you.",
    "sprint_no_mandatory_stop": "In the Sprint, decide whether to pit on current tyre condition, damage and track position, and focus on what the car actually needs.",
    "dry_race_two_compounds": "If you are stopping again, have a different dry compound ready; make sure the compound plan is clear before you commit to the stop.",
}


def _clauses(sentence: str) -> list[str]:
    return [c.strip() for c in re.split(r"[，,；;：:]", sentence) if c.strip()]


def _negated_in_clause(clauses: list[str], index: int, neg_re: re.Pattern[str]) -> bool:
    return bool(neg_re.search(clauses[index]))


def _is_refuel_advice(clause: str) -> bool:
    previous_end: int | None = None
    previous_negated = False
    for match in _REFUEL_STRONG.finditer(clause):
        before = clause[:match.start()]
        after = clause[match.end():]
        inherited = False
        if previous_negated and previous_end is not None:
            between = clause[previous_end:match.start()].strip()
            inherited = bool(re.fullmatch(r"(?:或|或者|和|与|及|以及|、|/|来|以|以便|用于|去|or|and|to)", between, re.IGNORECASE))
        negated = inherited or bool(_REFUEL_NEG_BEFORE.search(before) or _REFUEL_NEG_AFTER.search(after))
        if not negated:
            return True
        previous_end = match.end()
        previous_negated = True
        if not inherited and previous_end is not None:
            # Only a coordinated continuation inherits the negation.
            continue
    return False


def check_sentence(sentence: str) -> list[str]:
    """Return deterministic rule-violation codes found in one sentence."""
    issues: list[str] = []
    clauses = _clauses(sentence)
    if not clauses:
        return issues
    for clause in clauses:
        if _is_refuel_advice(clause):
            issues.append("refuel_forbidden")
            break
    # Fastest-lap point: require a clause with both concepts, or adjacent clauses
    # in the same sentence where one mentions fastest lap and the other a point.
    if _FASTEST_LAP.search(sentence) and _FL_POINT.search(sentence):
        # Allow any clear negation or 2025-rule explanation in the sentence.
        if not _FL_POINT_NEG.search(sentence):
            issues.append("fastest_lap_point_removed")
    if _SPRINT.search(sentence) and _SPRINT_STOP.search(sentence) and not _SPRINT_NEG.search(sentence):
        issues.append("sprint_no_mandatory_stop")
    if _DRY_RACE_STOP.search(sentence) and not _DRY_RACE_EXEMPT.search(sentence):
        # Only flag affirmative advice, never descriptions such as "不能全程不换胎".
        if not re.search(r"不能|不得|不可|禁止|严禁|不要|不应|避免|切勿|没有|并非|不是", sentence):
            issues.append("dry_race_two_compounds")
    # Preserve canonical order and uniqueness.
    ordered = []
    for code in ("refuel_forbidden", "fastest_lap_point_removed", "sprint_no_mandatory_stop", "dry_race_two_compounds"):
        if code in issues:
            ordered.append(code)
    return ordered


def neg_re_search(pattern: re.Pattern[str], clauses: list[str], index: int) -> bool:
    return _negated_in_clause(clauses, index, pattern)


def sanitize_response(text: str, *, language: str = "zh") -> tuple[str, list[str]]:
    """Rewrite sentence-level violations; never allow unsafe text to TTS/UI.

    Returns (safe_text, issues). Sentence punctuation is retained. If no
    violation is found the original text is returned byte-for-byte unchanged.
    ``language="en"`` selects the English fallback wording for English styles.
    """
    if not text:
        return text, []
    english = str(language or "").strip().lower().startswith(("en", "english"))
    corrections = CORRECTIONS_EN if english else CORRECTIONS
    default_mark = "." if english else "。"
    punctuation_map = str.maketrans({"。": ".", "！": "!", "？": "?", "；": ";"}) if english else None
    parts = re.findall(r"[^。！？!?；;\n]+[。！？!?；;\n]*|[。！？!?；;\n]+", text)
    issues: list[str] = []
    output: list[str] = []
    for part in parts:
        found = check_sentence(part)
        if found:
            issues.extend(code for code in found if code not in issues)
            ending_match = re.search(r"[。！？!?；;\n]+$", part)
            ending = ending_match.group(0) if ending_match else ""
            prefix_match = re.match(r"^\s*(?:[-*•]|\d+[.)、])\s*", part)
            prefix = prefix_match.group(0) if prefix_match else ""
            replacement = " ".join(corrections[code].rstrip(".。！？!?；;\n") for code in found)
            final_mark = ending.strip() or default_mark
            if punctuation_map is not None:
                final_mark = final_mark.translate(punctuation_map)
            output.append(prefix + replacement + final_mark)
        else:
            output.append(part)
    safe = "".join(output)
    return safe, issues


def audit_response(text: str, *, language: str = "zh") -> dict[str, Any]:
    safe, issues = sanitize_response(text, language=language)
    return {"safe": not issues, "issues": issues, "text": safe}
