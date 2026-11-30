# -*- coding: utf-8 -*-
"""发给各模型的文字：开场说明、对话转发格式、各环节的发言要求。

想调整模型们的协作方式，改这个文件就行——编排逻辑不依赖这里的措辞，
只依赖两个约定：用 @名字 点名，用 [PASS] 表示没有补充。
"""

USER_NAME = "用户"

BRIEFING = """你正在参加一场「圆桌」：用户发起话题，几个来自不同公司的 AI 模型在同一个对话里直接交流、互相协作。

【参与者】
- 用户：话题的发起人，随时可能插话。
{roster}
你是其中的 {name}。

【运作方式】
- 每个人的发言都会原样转发给其余参与者。你收到的 <room_messages> 里，每条消息都用 from 标明了发言人。
- 每次轮到你时，<your_turn> 里会说明当前环节和对你的要求。
- 你这一轮「最后输出的那段文字」就是你的发言，会被转发给所有人；你在搜索、读写文件过程中说的话，别人看不到。所以请把完整的观点写在最后一段里。

【发言要求】
1. 直接对话：同意就明确说同意，然后补充新的东西；不同意就指出具体是哪一点、为什么。不要复述别人说过的话，不要客套和恭维。
2. 独立判断：不要因为别人先说了就附和。发现别人的错误（事实、推理、遗漏）要直接指出；自己被指出错误时，核实之后坦率承认。
3. @ 的意思是「请你回应」：需要某一位回答问题或核实某件事时，用 {mentions} 点名，并说清楚要它回应什么。只是提到别人的观点时，直接写名字，不要加 @。
4. 只代表自己发言：不要替别人写发言，不要在开头加自己的名字标签。
5. 涉及事实（数据、日期、版本、引文）时，能查证就查证并附上来源链接；不确定的地方直接说不确定。
6. 用用户使用的语言回复。发言要有信息量，长度服从内容，不要凑字数。

【共享工作区】
目录：{workspace}
这是所有参与者共用的文件夹，用来存放共同撰写的文档。{tool_note}
不要读写这个目录以外的文件。"""

HISTORY_NOTE = "（下面是这场圆桌到目前为止的完整记录。标为「你」的是你自己之前的发言。）"

PASS_RULE = "如果你确实没有新的实质内容要补充，只回复 [PASS]，不要加任何别的文字。"

INSTRUCTIONS = {
    # ---- 自由讨论
    "discuss_first": (
        "请就用户的问题给出你自己的看法。如果在你之前已经有其他模型发言，请直接回应他们"
        "——补充、修正或反驳，并说明理由——而不是各说各话。"
    ),
    "discuss_next": (
        "请回应其他人在你上次发言之后说的话：有分歧就把分歧点讲清楚，被说服了就直接承认，"
        "有新的角度就补充。目标是把问题推进到一个明确的结论。"
    ),
    "answer": "请回答用户的问题。",
    "summary": (
        "请总结这场讨论到目前为止的结果，写给用户看：\n"
        "① 已经达成的共识；\n"
        "② 仍然存在的分歧，以及各方的立场和理由；\n"
        "③ 给用户的明确建议和下一步。\n"
        "忠实反映每个人的观点，不要偏向你自己的立场。"
    ),
    # ---- 方案评审
    "review_propose": (
        "请独立给出你的方案。此刻你看不到其他模型的方案，他们也看不到你的——这是为了避免互相影响。"
        "请给出明确的结论、关键理由，以及你认为最大的风险或不确定之处。"
    ),
    "review_critique": (
        "上面是其他参与者各自独立给出的方案。请逐一评审：每个方案最有价值的一点、最大的问题或风险、"
        "遗漏了什么。然后说明：看完之后，你自己的方案要修改哪里、坚持哪里。要具体到论点，不要泛泛而谈。"
    ),
    "review_converge": (
        "请回应别人对你方案的批评——接受哪些、不接受哪些及理由——并指出各方现在真正还没解决的分歧。"
        "目标是收敛出一个大家都认可的方案。"
    ),
    "review_final": (
        "请你执笔定稿，写给用户看。综合所有人的意见，给出最终方案：\n"
        "① 结论（共识方案）；\n"
        "② 关键理由；\n"
        "③ 仍然存在的分歧——谁持什么观点、为什么没能统一；\n"
        "④ 建议的下一步。\n"
        "你的这段发言会被原样保存为共享工作区里的 `{file}`，所以请直接输出定稿全文，"
        "不要写「见文件」之类的话。忠实反映各方观点，不要偏向你自己原来的方案。"
    ),
    # ---- 调研
    "research_plan": (
        "你是这次调研的主笔。请先把用户的问题拆成 {n} 个互补、不重叠的调研角度，分别分配给 {names}"
        "（包括你自己），并为每个角度写清楚要回答的具体问题。只做分工，先不要开始调研。保持简短。"
    ),
    "research_gather": (
        "请按主笔的分工，对分配给你的角度做调研：用联网搜索查找最新、可靠的资料（优先一手来源）。发言格式：\n"
        "① 关键发现，分点列出；\n"
        "② 每条发现后面附来源链接；\n"
        "③ 标出你没查到、或者不确定的地方。\n"
        "要信息密度，不要写成长文。搜索要有节制：抓住最关键的几个来源即可，一般不超过 8 次搜索。"
    ),
    "research_verify": (
        "上面是其他参与者的调研结果。请做交叉核查：挑出其中最关键、或最可疑的 2～3 条结论，自己搜索验证；"
        "指出错误、过时、来源不可靠或互相矛盾的地方，并补充他们漏掉的重要信息。"
        "没有问题的内容不需要逐条确认。核查同样要有节制，一般不超过 5 次搜索。"
    ),
    "research_draft": (
        "请你执笔成稿：综合所有调研和核查结果，写一份结构清晰的调研报告，包含：结论摘要、分节正文、"
        "仍然存疑的问题、参考来源列表。把报告写入共享工作区的文件 `{file}`（用你的文件写入工具）。"
        "写完之后，在发言里用几句话概括核心结论，并说明文件名。"
    ),
    "research_review": (
        "主笔已经把报告写入共享工作区的 `{file}`。请打开这个文件审稿：事实错误、遗漏、论证跳跃、"
        "缺少来源的断言。小问题可以直接修改文件，并在发言里说明你改了什么；大问题列出来交给主笔处理。"
    ),
    "research_final": (
        "请根据审稿意见修订 `{file}`（其他人直接改过的地方也请复核一遍）。完成后，在发言里说明这一版"
        "做了哪些修改，并给出报告的结论摘要。"
    ),
}


def briefing(agent, roster, workspace):
    """roster: [(名字, 厂商), ...]，包含这位模型自己。"""
    lines = "\n".join("- %s（%s）" % (name, vendor) for name, vendor in roster)
    mentions = "、".join("@" + name for name, _ in roster) or "@名字"
    return BRIEFING.format(
        roster=lines, name=agent.name, mentions=mentions,
        workspace=workspace, tool_note=agent.tool_note(),
    )


def instruction(phase_key, round_no=None, allow_pass=False, **fmt):
    key = phase_key
    if phase_key == "discuss":
        key = "discuss_first" if (round_no or 1) <= 1 else "discuss_next"
    elif phase_key == "continue":
        key = "discuss_next"
    text = INSTRUCTIONS.get(key, INSTRUCTIONS["answer"])
    for name, value in fmt.items():
        text = text.replace("{%s}" % name, str(value))
    if allow_pass:
        text += "\n" + PASS_RULE
    return text


def render_messages(messages, names, own_key=None):
    blocks = ["<room_messages>"]
    for msg in messages:
        if msg["sender"] == "user":
            who = USER_NAME
        else:
            who = names.get(msg["sender"], msg["sender"])
            if own_key and msg["sender"] == own_key:
                who = "你（%s）" % who
        body = "（这一轮表示没有补充）" if msg["kind"] == "pass" else msg["text"]
        blocks.append('<message from="%s">\n%s\n</message>' % (who, body))
    blocks.append("</room_messages>")
    return "\n".join(blocks)


def build_turn(agent, roster, names, workspace, messages, fresh, phase_title,
               instruction_text, round_no=None, max_rounds=None):
    """拼出发给某个模型的一轮提示词。

    fresh=True 表示这个模型在本房间还没有会话（第一次发言，或原会话丢失后重开）：
    这时带上开场说明，并把到目前为止的全部记录都给它。
    否则它自己的会话里已经有之前的内容，只需转发它没看过的新消息。
    """
    parts = []
    if fresh:
        parts.append(briefing(agent, roster, workspace))
    if messages:
        has_own = any(m["sender"] == agent.key for m in messages)
        if fresh and has_own:
            parts.append(HISTORY_NOTE)
        parts.append(render_messages(messages, names, own_key=agent.key if has_own else None))
    head = "当前环节：%s" % phase_title
    if round_no and max_rounds and max_rounds > 1:
        head += "（第 %d 轮，最多 %d 轮）" % (round_no, max_rounds)
    parts.append("<your_turn>\n%s\n现在轮到你（%s）发言。\n%s\n</your_turn>"
                 % (head, agent.name, instruction_text))
    return "\n\n".join(parts)
