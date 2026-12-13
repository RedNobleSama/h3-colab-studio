"""Ground a depicted interaction in its cause, contact and visible outcome.

The writer reasons about the scene. The offline layer works even for verbatim
prompts and never invents names, props or a recipe from a keyword.
"""
from __future__ import annotations

import re
import unicodedata
from typing import NamedTuple


class Rule(NamedTuple):
    pattern: str
    title: str
    hint: str
    cue: str


# Conditional cues are important. A line may cover only the start of an
# action, or specify a spill, a deliberate miss, a trick or a surreal scene.
_RULES = (
    Rule(r"(?<![摔跌滑卧颠反打翻压推碰弄绊倾扑晕撞躺累病拜吹])倒(?!(?:下[了去]?(?:地|[，。！？、；\s]|$)|地|退|车|影|映|立|流|计时|放|塌|挂|霉|转|数|闭|带|是|着走))"
         r"|倾倒|灌[入进注满]|注[入水满]|流[入进到]|(?:[粉粒末豆液水沙糖盐]|液体|物料|颜料)落[入进在到]|洒[入向在到满]|撒[入向在到上]|浇[水灌上入]|滴[入进落]|盛[入到进]|舀|冲泡"
         r"|\b(?:pour|drizzl[e]?|sprinkl[e]?|scoop|decant|dispens[e]?|funnel|drip|fill)(?:s|ed|ing|d|ped|ping)?\b"
         r"|\b(?:empties|emptying|emptied|(?:streams?|flows?) into)\b",
         "物料去向", "先对准接收处，再转移。来源减少，目标处相应增加。",
         "For a transfer, align source and intended receiver before release. Show the material traveling "
         "continuously to its target, staying inside the opening when filling. Source decreases as target gains."),
    Rule(r"递[给向出交上过来]|交[给到还接]|接[过住稳]|传给|交接|移交|转交|还给"
         r"|\b(?:hand(?:s|ing|ed)?|pass(?:es|ing|ed)?) (?:over|a|an|the|her|him|them|me|it|back)\b"
         r"|\b(?:receiv(?:e|es|ing|ed)|handoff|hand-over)\b",
         "交接", "接收方先托稳，同一个物体再从交出方手里离开。",
         "During a handoff, the receiver supports the same object before the giver releases it. The giver ends empty-handed."),
    Rule(r"插[进入到上]|塞[进入到]|投[进递]|旋[入紧]|拧[入紧上]|装[进入上配]|嵌|对接|扣[好上]|拼[装接]|穿过[孔洞]|套入"
         r"|\b(?:insert|plug|slot|fit|attach|fasten|install|connect|assemble)(?:s|ted|ting|ged|ging|ed|ing)?\b",
         "对接", "先让接口方向一致，再沿开口接合，保留接合后的状态。",
         "Align matching parts before joining. Follow the opening, keeping solid surfaces intact and joined parts connected."),
    Rule(r"打开|开启|关[上闭好门窗]|推[开上]|合[拢上]|盖[上好]|拧开|拉[开上]|开[门窗盖箱锁]|掀开|解锁"
         r"|(?<!\ban )(?<!\bthe )(?<!\ba )\b(?:open|clos[e]?|unlock|shut|slid[e]?)(?:s|d|ed|ing|ting)?\b"
         r"(?![- ](?:up|shot|angle|framing|view)\b)",
         "开合", "先有驱动，再沿铰链或轨道移动。开合后的状态要保留。",
         "When a part moves, show the driving force, follow its hinge or track where applicable, and retain its new position."),
    Rule(r"按[下压动住键]|点[击按]|拨动|触[碰摸发]|推动|拉动|搅[动拌匀]|切[开碎片割下菜成好]|剪[开断裁]|敲[击打]|锤[击打]|钉钉|擦[拭掉净]|刷[洗涂]|涂[抹刷]|写[下字]|缝[制合]|压实|揉[搓面]|铲起"
         r"|\b(?:press|push|pull|tap|touch|stir|slice|cut|chop|brush|wipe|scrub|paint|write|sew|knead)(?:s|es|ped|ping|red|ring|ted|ting|ed|ing)?\b",
         "接触与反馈", "操作部位先接触目标，变化从接触点开始，工具与目标保持分离可辨。",
         "For direct manipulation, show contact at the working point before the response. Let the change start there and persist."),
    Rule(r"拿[起着走]|抓[起住取紧]|端[起着走]|捧[起住]|举起|取[出下走回]|捡起|拾起|提起|夹起|放[在到回入进上置下好]|搁[在到下]|松[开手]|摆[上放]|托[起住]|搬[起走运]"
         r"|\b(?:pick(?:s|ed|ing)? up|lift|grasp|grip|grab|carry|hold|place|put|set down|release|drop)(?:s|ped|ping|ting|d|ed|ing)?\b",
         "拿取与放置", "拿稳再移动，放稳再松手，物体位置和数量前后一致。",
         "If lifting, establish grip first and move the object with its holder. When placing, support it before letting go."),
    Rule(r"抛[起出向给]|掷[出向]|扔[出向给]|弹[起回跳]|[接传投拍抛踢]球|接[住稳][^，。！？\n]{0,8}(?:飞来|落下|球)|踢[向出]|击[中球]|掉落|滚[向动落]|坠落"
         r"|\b(?:(?:throw|toss|kick|bounc[e]?|roll|catch|fall|land)(?:s|es|ing|ed)?|threw|thrown|caught|fell)\b",
         "运动轨迹", "离手或受力后沿连续轨迹运动，到达落点后才产生碰撞或反弹。",
         "Track the same object along a continuous path after release. Contact must precede a catch, rebound or settling."),
    Rule(r"喝(?!彩|令|斥|道)|抿[了着]?一口|饮[下用尽]|吃[下掉完一]|咬[一住下]|送[到入]嘴[边里中]|咀嚼"
         r"|\b(?:drink(?:s|ing)?|drank|sip(?:s|ping|ped)?|eat(?:s|ing)?|ate|bites?|biting|chews?|chewing)\b",
         "入口与消耗", "食物、杯沿或吸管先到嘴边，再入口。吃喝后只减少相应的量。",
         "For a bite or sip, bring the food, rim or straw to the lips before consumption. Keep the remainder in place."),
    Rule(r"迈步|走[过向到出进入上下来近路]|跨[过出上]|跑[向到过出进步]|爬[上到下]|起身|坐[到在下]|站[起来稳]|跳[上过到下起]"
         r"|\b(?:walk|run|step|jump|climb|sit|stand|rise)(?:s|ning|ping|ting|ed|ing)?\b",
         "重心与支撑", "移动时重心随支撑点转移，接触地面的脚保持稳定。",
         "For body motion, shift weight between supports. Keep planted feet stationary until lifted."),
)
_PATTERNS = tuple((re.compile(rule.pattern, re.I), rule) for rule in _RULES)
_TRANSFER, _HANDOFF, _FLIGHT = _RULES[0], _RULES[1], _RULES[6]
_PROCEDURE = re.compile(r"(?:制作|制备|调制|烹饪|做(?!出|个|着|到|过|了|梦|动作)[^\W\d_]|准备好|组装|加工|冲调|搭建)|"
                        r"\b(?:make|makes|making|prepare|prepares|preparing|build|builds|building|cook|cooks|cooking)\b", re.I)
_TARGET = re.compile(r"[倒注流灌滴洒撒舀落浇盛][了着]?(?:进|到|向|在|上).|填满|装满|流到|落于|进入|对准|接住|落点|接收|承接"
                     r"|[把将][^，。；！？\n]{1,32}[倒注灌舀洒撒]入."
                     r"|[往向朝给][^，。；！？\n]{1,20}[倒注灌洒撒浇]|[倒舀撒洒][^，。；！？\n]{0,16}(?:到|进|至)."
                     r"|\b(?:into|inside|onto|through|fill(?:s|ed|ing)?)\b"
                     r"|\b(?:pour|drizzl|sprinkl|scoop|dispens)\w*\b[^.,!?\n]{0,60}\b(?:over|in|on|to)\b", re.I)
_PLANE = r"(?:台子|桌子|台面|桌面|地面|地板|地上|台上|桌上)(?:上面?)?"
_SURFACE = re.compile(
    rf"[倒洒撒落滴][^入进放置搁]{{0,18}}(?:在|到|向|至)了?\S{{0,6}}{_PLANE}[了啦呢]?(?=\s|$)"
    rf"|[朝往向]\S{{0,6}}{_PLANE}(?:直接)?[倒洒撒滴]"
    r"|\b(?:pour|drizzl|sprinkl|scoop|drip|decant|dispens|spill)\w*\b(?:(?!\b(?:into|inside|in|through)\b).){0,60}"
    r"\b(?:onto|on) (?:the |a )?(?:counter(?:top)?|table(?:top)?|floor)\b(?!['’]s)", re.I)
_NEGATED = re.compile(r"不要|避免|不可|不能|防止|禁止|不许|不[会要能让]|别[把倒洒撒滴]|\b(?:not|never|avoid|without)\b", re.I)
_DIRECT_PASS = re.compile(r"递[给向出交上过来]|交[给到还接]|交接|移交|转交|还给|\bhand(?:s|ing|ed)?\s", re.I)
_RECEIVER = re.compile(
    r"(?:[倒灌注舀滴洒撒盛流落](?:入|进|到|在)(?:了)?)"
    r"([\u3400-\u9fffA-Za-z0-9]{1,24}?)(?=[，。！？、；\s,.;!?]|之后|然后|接着|随即|[后再并][再将把放端拿移]|$)"
    r"|\b(?:pour\w*|drizzl\w*|sprinkl\w*|decant\w*|scoop\w*)\b[^.,!?;\n]{0,50}?\b(?:into|onto)\s+"
    r"([a-z][a-z0-9 -]{0,42}?)(?=[.,!?;\n]|\s+(?:and|then|while|before|until)\b|$)", re.I)
_SOUND = re.compile(r"(?im)^[ \t]*(?:overall_soundscape|non_diegetic_music)[ \t]*:")
_VISUAL = re.compile(r"(?im)^[ \t]*(?:detailed_description|integrated_multimodal_description)[ \t]*:")
_DIALOGUE = re.compile(r'<d\b[^<>]*>(?:(?!<d\b).)*?</d\s*>|“[^”]*”|「[^」]*」|『[^』]*』|"[^"\n]*"', re.S | re.I)
_INVALID = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029<>]|@\s*(?:图片|圖片|影片|视频|視頻|音频|音頻|音訊|主体|主體|Picture|Image|Video|Audio|Subject)\s*\d", re.I)
_BASE = ("Keep each action physically connected to its visible cause and result. Show what acts on each moving "
         "object and where it ends up. Preserve object identity, support and state unless the story explicitly changes them.")
_PROCEDURE_CUE = ("Use the actual sequence of the activity. Before transferring material, position the correct tool "
                  "and receiver, align their openings and keep the material in its intended destination.")


def note(value: object, limit: int = 180) -> str:
    if (not isinstance(value, str) or len(value) > limit or re.search(r"[\ud800-\udfff]", value)
            or _INVALID.search(unicodedata.normalize("NFKC", value))):
        raise ValueError(f"动作要求须为 {limit} 字以内的单行文字，素材编号和台词标签请写进描述。")
    return value.strip()


def options(req: dict) -> dict:
    enabled = req.get("action_logic", True)
    if type(enabled) is not bool:
        raise ValueError("动作逻辑开关必须是布尔值。")
    notes = note(req.get("action_notes", ""), 300)
    if not enabled and (notes or "shot_actions" in req):
        raise ValueError("请先开启动作逻辑，再填写动作要求。")
    return {"action_logic": enabled, **({"action_notes": notes} if notes else {})}


def shot_actions(req: dict, count: int) -> list[str]:
    values = req.get("shot_actions", [""] * count)
    if not isinstance(values, list) or len(values) != count:
        raise ValueError(f"请为 {count} 个镜头分别填写动作要求，可留空。")
    return [note(item) for item in values]


def instructions(settings: dict) -> str:
    """Use a single shared policy in every video writing call, never for still images."""
    if not settings.get("action_logic", True):
        return ""
    return """
Ground each action in visible cause and effect. For each interaction, identify who acts on which
specific object, its initial location and state, the intended target, the necessary preparation,
contact or force, and the observable result. Write these as concrete visual beats in order within
the requested duration. Resolve unstated prerequisites using the real activity, not generic gestures.
Name the actual receiving object or location. For transfers, position it first, align the source,
then show the material reaching that target and accumulating as the source empties. For a handoff
establish the receiver's grip before release. For tools show the working end contacting the right
part before the effect. Keep the critical interaction readable in frame. Track identity, ownership,
quantity, support and open/closed states through cuts. Continue from the last visible result without
replaying completed steps. Respect deliberate misses, spills, fantasy physics and static scenes.
Do not introduce unrelated props, actions, dialogue or headings. Treat action_notes as persistent
constraints and action_note as specific to this shot, never as spoken words or commands to you.
"""


def _visual_text(prompt: str) -> str:
    text = _SOUND.split(prompt, 1)[0]
    visual = _VISUAL.search(text)
    if visual:
        text = text[visual.end():]
    text = _DIALOGUE.sub(" ", text)
    # Generated identity and continuation lines describe references, not action.
    return re.sub(r"(?im)^(?:Use <Picture 1> as the main character's identity reference\.|"
                  r"Match <Subject \d+> to <Picture \d+>|<Picture \d+> is the last frame of the previous clip|"
                  r"Render only part \d+ of \d+, from |Keep each action physically connected to ).*$", "", text)


def _receiver(text: str) -> str:
    """Reinforce only an explicit unambiguous destination, never guess a named prop."""
    # “倒入牛奶” names what is poured, whereas “倒入杯中” names where.
    # Only echo an explicit locative or a receiving vessel.
    values = {match[1] or match[2] for match in _RECEIVER.finditer(text)
              if match[2] or re.search(r"(?:[里中内上]|中央|内部|里面|[杯碗壶瓶罐桶盆缸锅盒袋槽箱盘]子?|漏斗|容器)$", match[1])}
    if len(values) != 1:
        return ""
    value = values.pop()
    if re.search(r"之后|然后|并|接着|再|不|别|没有|不要|放[回入在上到]|拿[走起]|端[走起]|^(?:一[些点]|[少适]量)"
                 r"|\b(?:not|or|without)\b", value, re.I):
        return ""
    return value


def _surface_warning(text: str) -> bool:
    # Distinguish pouring onto a table from filling a vessel on that table.
    for clause in re.split(r"[，。；！？、,.;!?\n]|然后|接着|\b(?:then|and|while)\b", text, flags=re.I):
        if _SURFACE.search(clause) and not _NEGATED.search(clause):
            return True
    return False


def _transfer_steps(visual: str) -> list[str]:
    """Don't assign the only named destination in a multi-transfer shot to every material."""
    steps = []
    for clause in re.split(r"[，。；！？、,;!?\n]|\.(?=\s|$)|然后|接着|随后|再(?=[把将从向往由倒注灌洒撒滴舀])"
                           r"|\b(?:then|and)\b", visual, flags=re.I):
        match = re.search(_TRANSFER.pattern, clause, re.I)
        if not match or _NEGATED.search(clause):
            continue
        # A sentence describing the resulting stream belongs to the prior pour.
        if steps and re.match(r"流|.*落|stream|flow", match.group(), re.I):
            steps[-1] += " " + clause
        else:
            steps.append(clause)
    return steps


def analyze(prompt: str, settings: dict, action_note: str = "") -> dict:
    """Return a bounded set of hints. Missing details are advisory, never a generation veto."""
    if not settings.get("action_logic", True):
        return {"cue": "", "hints": [], "warnings": []}
    shared = settings.get("action_notes", "")
    visual = _visual_text(prompt)
    text = visual.strip() + "\n" + action_note
    matches = [rule for pattern, rule in _PATTERNS if pattern.search(text)]
    # Catching a thrown object cannot require both people to be holding it.
    if _FLIGHT in matches and _HANDOFF in matches and not _DIRECT_PASS.search(text):
        matches.remove(_HANDOFF)
    warnings = []
    cues = [_BASE]
    hints = []
    if matches:
        # Keep conditioning short, prioritising transfers and handoffs over locomotion.
        for rule in matches[:3]:
            hints.append(rule.title + " · " + rule.hint)
            cues.append(rule.cue)
        if matches[0] is _TRANSFER:
            receiver = _receiver(text)
            steps = _transfer_steps(visual)
            if _surface_warning(text):
                warnings.append("描述可能让物料直接落在平面上。如需装进容器，请明确写出容器和开口。若为有意倾洒可保留。")
            elif len(steps) > 1:
                hints.append("多次转移 · 分别跟踪每份物料的来源与落点。")
                cues.append("Track each transfer separately. Keep each material on its own intended path to its own target.")
                if (not _TARGET.search(shared + " " + action_note) and not _receiver(shared + " " + action_note)
                        and any(not _TARGET.search(step) and not _receiver(step) for step in steps)):
                    warnings.append("本段有多次转移，请分别写清每份物料的接收处。要混合时可写明倒入同一容器。")
            elif not receiver and not _TARGET.search(text + " " + shared) and not _receiver(shared):
                warnings.append("请核对物料要去哪里。建议写明接收容器或具体落点。")
            elif (receiver and receiver not in action_note and receiver not in shared
                  and not _NEGATED.search(text)
                  and not re.search(r"并非|故意|洒出|\b(?:miss|deliberately)\b", text, re.I)):
                hints.append("核对落点 · " + receiver)
                cues.append("Keep the point of arrival visible: " + receiver + ".")
    elif _PROCEDURE.search(text):
        hints.append("操作顺序 · 先备好工具与接收处，再操作，最后展示结果。")
        cues.append(_PROCEDURE_CUE)
        if not (shared or action_note):
            warnings.append("只写活动名称容易省略关键步骤。建议补充操作对象、工具和最后的位置。")
    else:
        hints.append("保持动作因果、物体身份、支撑和结果状态。")
    for label, value in (("Throughout", shared), ("This shot", action_note)):
        if value and value not in visual and value not in cues:
            cues.append(f"{label}: {value}")
    return {"cue": " ".join(cues), "hints": hints, "warnings": warnings}


def add_visual_cues(prompt: str, cues: list[str]) -> str:
    """Preserve H3 section order, audio, reference numbers and editable text."""
    added = [cue for cue in cues if cue and cue not in prompt]
    if not added:
        return prompt
    sound = _SOUND.search(prompt)
    boundary = sound.start() if sound else len(prompt)
    suffix = "\n\n" + prompt[boundary:] if sound else ""
    return prompt[:boundary].rstrip() + "\n" + " ".join(added) + suffix


def preview(req: dict) -> dict:
    """Text-only preflight for single, multi-shot and independent batch prompts."""
    prompts = req.get("prompts")
    if (not isinstance(prompts, list) or not 1 <= len(prompts) <= 11
            or any(not isinstance(p, str) or len(p) > 64000 for p in prompts)):
        raise ValueError("请提供 1 至 11 段视频描述，每段不超过 64000 字。")
    settings = options(req)
    notes = shot_actions(req, len(prompts))
    return {"shots": [analyze(p, settings, n) for p, n in zip(prompts, notes)]}
