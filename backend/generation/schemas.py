"""生成层的结构化输出契约。

用 Pydantic 而不是自由文本，有两个实际好处：
  * `messages.parse()` 在 API 层强制模型返回合法结构，省掉一整套解析与重试代码；
  * 离线规则实现返回同一套模型，上层完全不用关心结果是 AI 生成还是规则生成。
"""
from __future__ import annotations

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------
# 项目选材
# --------------------------------------------------------------------------
class ProjectPick(BaseModel):
    project_id: int = Field(description="被选中项目的 id")
    reason: str = Field(description="为什么这个项目与该岗位相关，一句话")
    emphasize: str = Field(description="写进简历时应该突出哪一面")


class SelectionResult(BaseModel):
    picks: list[ProjectPick] = Field(description="选中的项目，按相关度从高到低，3-4 个")
    strategy: str = Field(description="整体选材思路，一句话")


# --------------------------------------------------------------------------
# 简历
# --------------------------------------------------------------------------
class ResumeProject(BaseModel):
    name: str
    role: str = ""
    period: str = ""
    bullets: list[str] = Field(
        description="2-4 条要点。每条以动词开头，写清做了什么、怎么做的、结果如何。"
                    "数字必须来自输入中给出的 metrics，不得新增或估算。"
    )


class ResumeExperience(BaseModel):
    org: str
    role: str = ""
    period: str = ""
    bullets: list[str] = Field(description="2-3 条职责与成果")


class GeneratedResume(BaseModel):
    headline: str = Field(description="一句话定位，如「AI产品经理 · DCIM/数据中心方向」")
    summary: str = Field(description="3-4 句个人简介，针对目标岗位组织")
    highlights: list[str] = Field(description="3-5 条核心亮点，最能打动这个岗位的")
    experiences: list[ResumeExperience] = Field(default_factory=list)
    projects: list[ResumeProject] = Field(default_factory=list)
    skills: list[str] = Field(description="按与岗位的相关度排序的技能列表")
    tailoring_notes: list[str] = Field(
        description="针对这份 JD 做了哪些调整，供本人复核，2-4 条"
    )


# --------------------------------------------------------------------------
# 求职信
# --------------------------------------------------------------------------
class CoverLetter(BaseModel):
    salutation: str = Field(description="称呼，如「尊敬的招聘负责人」")
    opening: str = Field(description="开头段：为什么投这个岗位，2-3 句")
    body: list[str] = Field(description="正文 2-3 段，每段一个论点并用事实支撑")
    closing: str = Field(description="结尾段，含明确的下一步意愿")
    signature: str = Field(description="署名行")


# --------------------------------------------------------------------------
# 面试题
# --------------------------------------------------------------------------
class InterviewQuestion(BaseModel):
    question: str
    category: str = Field(description="jd / resume / company 三者之一")
    why_asked: str = Field(description="面试官问这个想考察什么")
    answer_outline: list[str] = Field(description="回答要点，2-4 条")


class InterviewPrep(BaseModel):
    questions: list[InterviewQuestion] = Field(description="8-12 道题，三类混合")
    questions_to_ask: list[str] = Field(description="反问面试官的问题，3 个")
    weak_spots: list[str] = Field(description="简历里可能被追问的薄弱处，2-3 条")


# --------------------------------------------------------------------------
# JD 分析
# --------------------------------------------------------------------------
class JDAnalysis(BaseModel):
    real_requirements: list[str] = Field(description="JD 背后真正要找的能力，去掉套话")
    my_strengths: list[str] = Field(description="我的背景中最对口的部分")
    my_gaps: list[str] = Field(description="明显的差距，诚实列出")
    worth_applying: bool
    verdict: str = Field(description="一句话结论：值不值得投，为什么")


# --------------------------------------------------------------------------
# 开场语（BOSS 直聘等平台的第一条消息）
#
# 和求职信是两个东西：求职信是正式文书，开场语是 100 字以内的一句话，
# 决定 HR 到底会不会点开你的简历。中国的招聘平台上后者的实际权重更大。
# --------------------------------------------------------------------------
class Greeting(BaseModel):
    message: str = Field(description="开场语正文，80-120 字，能直接粘进聊天框")
    hook: str = Field(description="这条开场语的抓手是什么，一句话说明")
    why_it_works: list[str] = Field(description="为什么这样写有效，2-3 条")
    variants: list[str] = Field(description="另外 2 条不同角度的写法，供替换")
    avoid: list[str] = Field(description="这个岗位上不该提的点，1-3 条")


# --------------------------------------------------------------------------
# 补齐项目提案
#
# 这是「技能缺口 → 可执行动作」的那一步。它的产出不是"建议你学 K8s"，
# 而是一个具体到能立刻开工的项目：技术栈、里程碑、验收标准，以及一段
# 可以直接粘进编码 Agent 的启动指令。
#
# **提案是待做事项，不是既有事实。** 它单独存表，不进项目库、不进简历，
# 直到你真的把它做完并回填了真实数据。
# --------------------------------------------------------------------------
class ProjectProposal(BaseModel):
    name: str = Field(description="项目名，具体、像个真项目，不要叫「学习 Demo」")
    pitch: str = Field(description="一句话说清它是什么、解决谁的什么问题")
    gap_skills: list[str] = Field(description="这个项目能补上的缺口技能，来自缺口清单")
    why_this_jd: str = Field(description="为什么这个项目对该岗位有说服力")
    effort: str = Field(description="工作量：半天 / 2-3 天 / 1 周 之一")
    tech_stack: list[str] = Field(description="技术栈，要和目标岗位的栈对齐")
    milestones: list[str] = Field(description="里程碑拆解，3-5 步，每步都可独立验收")
    acceptance: list[str] = Field(description="验收标准：怎样算做完了，要可验证")
    agent_prompt: str = Field(
        description="可直接粘进编码 Agent 的启动指令，包含目标、技术栈、"
                    "约束、第一步该做什么。写成完整段落，不要占位符。")
    resume_bullet: str = Field(description="做完后简历上怎么写这一条，一行")
    risks: list[str] = Field(description="可能卡住的地方，1-3 条")


class ProposalSet(BaseModel):
    gaps: list[str] = Field(description="识别出的技能缺口，按重要性排序")
    proposals: list[ProjectProposal] = Field(description="2-4 个提案，从轻到重")
    strategy: str = Field(description="整体思路：为什么选这几个方向")
