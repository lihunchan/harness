# -*- coding: utf-8 -*-
"""协作模式：每种模式是一串「环节」，编排引擎按顺序执行。

环节的四种形态（kind）：
    rounds    轮流发言若干轮，可以用 [PASS] 表示没有补充；所有人都没话说就提前结束
    parallel  几个模型同时、互不可见地各写各的（避免互相影响）
    sequence  指定的几个模型依次各发言一次
    single    只有一个模型发言（通常是主笔）
"""

MODE_LABELS = {
    "discuss": "讨论",
    "review": "评审",
    "research": "调研",
    "summary": "总结",
    "continue": "继续讨论",
}


class Phase(object):
    def __init__(self, key, title, kind, who="all", rounds=1, allow_pass=False,
                 pass_from_start=False, save_as=False, ensure_file=False, needs=None,
                 announce=True, hint=""):
        self.key = key
        self.title = title
        self.kind = kind                    # rounds / parallel / sequence / single
        self.who = who                      # all / lead / others
        self.rounds = rounds
        self.allow_pass = allow_pass
        self.pass_from_start = pass_from_start   # 第一轮就允许 [PASS]
        self.save_as = save_as              # 把这一环节的发言原样保存为本次的文档
        self.ensure_file = ensure_file      # 模型应当自己写出文档；没写的话用发言内容兜底
        self.needs = needs                  # 只有当指定的前序环节里有人实际发言时才执行
        self.announce = announce            # 是否在时间线上显示环节分隔
        self.hint = hint                    # 给用户看的一句话说明


class Plan(object):
    def __init__(self, mode, phases, participants, lead, file=None):
        self.mode = mode
        self.label = MODE_LABELS.get(mode, mode)
        self.phases = phases
        self.participants = participants    # 本次参与的席位（按发言顺序）
        self.available = list(participants) # 当前所有可用的席位（被 @ 到时可以加入）
        self.lead = lead                    # 主笔
        self.file = file                    # 本次产出的文档文件名
        self.chats = {}                     # 环节 key -> 实际发言条数
        self.rounds_done = 0
        self.ended_quiet = False            # 是否因为「没人再有补充」而结束
        self.failed = False                 # 是否因为模型报错而提前结束


def build(mode, participants, lead, rounds, room):
    participants = list(participants)
    if lead not in participants:
        lead = participants[0]

    if mode == "summary":
        return Plan(mode, [Phase("summary", "总结", "single", who="lead", announce=False)],
                    participants, lead)

    if mode == "continue":
        return Plan(mode, [Phase("continue", "继续讨论", "rounds", rounds=1, allow_pass=True,
                                 pass_from_start=True, announce=False)],
                    participants, lead)

    if mode == "review" and len(participants) >= 2:
        name = room.next_file_name("评审结论")
        phases = [
            Phase("review_propose", "独立方案", "parallel",
                  hint="各自独立作答，互相看不到，避免先入为主"),
            Phase("review_critique", "交叉评审", "parallel",
                  hint="互相评审对方的方案，并说明自己要改哪里"),
            Phase("review_converge", "收敛分歧", "rounds", rounds=max(1, min(rounds, 3)),
                  allow_pass=True, pass_from_start=True,
                  hint="回应批评，把还没解决的分歧谈清楚"),
            Phase("review_final", "定稿", "single", who="lead", save_as=True,
                  hint="主笔综合各方意见写出最终方案"),
        ]
        return Plan(mode, phases, participants, lead, file=name)

    if mode == "research" and len(participants) >= 2:
        name = room.next_file_name("调研报告")
        phases = [
            Phase("research_plan", "分工", "single", who="lead",
                  hint="主笔把问题拆成几个角度，分给每个人"),
            Phase("research_gather", "分头调研", "parallel",
                  hint="各自联网查资料，带来源"),
            Phase("research_verify", "交叉核查", "parallel",
                  hint="互相抽查对方最关键的结论"),
            Phase("research_draft", "成稿", "single", who="lead", ensure_file=True,
                  hint="主笔把报告写进共享工作区"),
            Phase("research_review", "审稿", "sequence", who="others", allow_pass=True,
                  hint="其他人读报告，直接修改或提出意见"),
            Phase("research_final", "修订定稿", "single", who="lead", needs="research_review",
                  hint="主笔根据审稿意见修订"),
        ]
        return Plan(mode, phases, participants, lead, file=name)

    if mode in ("review", "research"):
        # 只有一个模型可用时，结构化流程没有意义，退化成直接回答
        return Plan(mode, [Phase("answer", "回答", "single", who="lead", announce=False)],
                    participants, lead)

    return Plan("discuss", [Phase("discuss", "自由讨论", "rounds", rounds=rounds,
                                  allow_pass=True, announce=False)],
                participants, lead)
