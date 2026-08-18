# 求职全流程系统 — 新阶段规格与交接文档

> 基线：`campus-job-hub` v1.0（已交付，223 项断言通过）
> 文档日期：2026-08-13
> 目标使用者画像（示例）：1 年经验的 AI 产品经理，DCIM/动环方向，在职找工作，境外硕士且在择业期内。
> 换成你自己的情况只需改 `config/profile.yaml`，代码零改动。

本文档定义把现有的「招聘信息采集分析平台」扩展为**求职全流程系统**所需的全部工作。
写给下一阶段的开发者（人或 AI）——读完这一份就能开工，不需要回看历史对话。

---

## 0. 一句话定位

**输入**：一份个人档案 + 一个项目库 + 一批目标岗位
**输出**：这个岗位该不该投、投的话简历怎么改、求职信怎么写、面试会问什么、以及把这些填进网申表单

---

## 1. 现有资产盘点

下一阶段**不要重做**这些。它们已经过验证，且大多数坑是撞出来的，重写会重新踩一遍。

### 1.1 直接复用（零改动）

| 模块 | 文件 | 价值 |
|---|---|---|
| 数据层 | `backend/db.py` | SQLite + FTS5 trigram 中文索引、去重指纹、WAL、事务 |
| 中文检索 | `backend/query.py` | **FTS5/LIKE 混合路由**——trigram 对 <3 字符查询词返回空，中文两字词全靠这层兜住 |
| 薪资归一化 | `backend/nlp/salary.py` | 十余种中式写法统一折算，21 项断言 |
| 技能抽取 | `backend/nlp/skills.py` + `config/skills.yaml` | 169 技能 / 841 别名 / 22 类别，两阶段匹配（粗筛+边界验证） |
| 字段标签 | `backend/nlp/tagging.py` | 学历、经验、城市、公司性质、校招标签（区分强弱信号） |
| **择业期识别** | `backend/nlp/graduate_window.py` | 四档判定 + 境外时间区间解析。**这是本系统最独特的能力** |
| **画像打分** | `backend/matching/scorer.py` + `config/profile.yaml` | 可解释加权和 + 六类负向扣分，规则全在配置里 |
| 岗位雷达 | `backend/matching/radar.py` | 批量扫描分档 + 招聘节点日历 |
| 采集框架 | `backend/crawler/` | 配置驱动的适配器（JSON/HTML），限速、robots、风控识别 |

### 1.2 需要扩展

| 模块 | 扩展方向 |
|---|---|
| `config/profile.yaml` | 增加项目库引用、简历模板偏好、LLM 生成偏好 |
| 采集框架 | 增加**公司情报采集器**（对象从职位变成组织，见 §5.2） |
| 前端 | 从「分析工具」变成「工作台」，见 §7 |

### 1.3 状态待确认

**岗位雷达前端页（`frontend/app.js` 的 `renderRadar` 系列）代码已写完但未验证渲染。**
后端已验证：14 条样本，择业期三档、六类扣分、地点排除全部判定正确，公司类型 8/8。
下一阶段第一件事应该是把这个页面跑一遍确认无误。

---

## 2. 目标系统总览

```
┌──────────────────────────────────────────────────────────────────┐
│ ① 岗位获取     多源采集 → 真实性校验 → 去重 → 入库               │
├──────────────────────────────────────────────────────────────────┤
│ ② 匹配打分     画像规则打分（已有） → 分档 A/B/C                 │
├──────────────────────────────────────────────────────────────────┤
│ ③ 情报补全     爬这家公司这条业务线在做什么（新）                │
├──────────────────────────────────────────────────────────────────┤
│ ④ 内容生成     项目库选材 → LLM 写简历/求职信/面试题（新）       │
├──────────────────────────────────────────────────────────────────┤
│ ⑤ 投递辅助     表单填充（不自动提交）（新，最后做）              │
├──────────────────────────────────────────────────────────────────┤
│ ⑥ 跟进         状态机 + 提醒 + 面试复盘（新）                    │
└──────────────────────────────────────────────────────────────────┘
```

---

## 3. 核心业务规则

这些规则是本系统与通用求职工具的区别，**实现时不可简化**。

### 3.1 择业期身份是最高权重信号（已实现）

依据沪人社就〔2024〕309 号：上海地方国企与在沪央企校招须向**毕业证书落款年度 2 年内**的
毕业生开放，**不对其是否有工作经历、缴纳社保作限制**。

本人毕业证落款 2025 年 → 2027 届秋招仍在窗口内，深圳社保不构成障碍。

四档判定已实现于 `graduate_window.py`，其中 **`not_covered` 档最关键**：
JD 给了境外毕业生时间区间但不覆盖本人毕业时间——它满页写着「校园招聘」，
看起来像机会，实际投了也是白投。这一档必须重罚压到能投的岗位后面（现为 −25 分）。

### 3.2 AI 不得编造事实（新增，最重要的一条）

内容生成阶段的硬约束：

- **LLM 只能重新组织和表述项目库里已有的事实，不能新增任何未发生的经历、数据、成果。**
- 所有量化数字（提升 X%、覆盖 Y 用户）必须来自项目库中已记录的字段，不允许模型自行生成。
- 生成结果必须能逐句回溯到项目库的某一条记录，提供「事实溯源」视图。
- 实现方式：prompt 中显式约束 + 生成后做**事实校验**（抽取生成文本中的数字与专有名词，
  逐一比对项目库，对不上的高亮标红要求人工确认）。

理由不只是道德问题：**简历造假在面试环节会当场穿帮，代价远大于收益。**
这条规则的目的是让系统只做「换一种说法」，而不是「换一个人」。

### 3.3 岗位必须真实存在（需求 1）

「保证真实存在」需要落到三层校验：

1. **来源可信**：优先企业官网 / 官方招聘平台，其次聚合站。来源等级记入 `source_trust`。
2. **链接存活**：入库时与每次刷新时发 HEAD/GET 校验，404 或跳转到列表页 → 标记 `status=closed`。
   连续 3 次不可达才判定下架（容错，避免站点临时故障误判）。
3. **内容一致**：详情页标题与库中标题不一致 → 标记 `changed`，重新解析。

### 3.4 合规边界（累积记录，含两次内部冲突）

**已确认的边界：**

| 做 | 不做 |
|---|---|
| 用本人 Cookie 访问公开列表页 | 验证码识别、打码平台 |
| 4–6 秒/请求的人类级速率 | 加密签名逆向、指纹伪造、代理池轮换 |
| 采集前检查 robots.txt 并告警 | 替用户登录、处理账号密码 |
| 识别风控页后立即停止并说明原因 | 自动提交投递 |
| 只抓公开的职位与公司信息 | 抓取任何求职者/员工个人信息 |

**两处与早期规格的冲突，已由使用者当面决定：**

1. **Cookie 使用**：`README.md`（tracker 规格）第 8 节写「不要复用 Cookie 抓取」，
   而 campus-job-hub 选择了「用本人 Cookie 直连三大商业站点」。
   → 现状：以 campus-job-hub 的实现为准，商业源默认关闭，需手动启用。
2. **自动投递**：tracker 规格第 1 节写「不做自动投递」，新阶段需求 3 要求填表。
   → **已确定边界：自动填充表单，绝不自动提交。** 见 §5.4。

---

## 4. 数据模型

### 4.1 个人数据库（新增，本阶段的地基）

现有 `config/profile.yaml` 只承载「匹配规则」，不足以支撑内容生成。需要新增结构化的个人数据。

**存储选择**：结构化事实入 SQLite（便于查询、版本化、被 LLM 检索），
偏好与规则继续留在 YAML（便于人工编辑）。

```sql
-- 个人档案：单行表，与 profile.yaml 互补
CREATE TABLE me (
    id                  INTEGER PRIMARY KEY CHECK (id = 1),
    name_zh             TEXT,
    name_en             TEXT,
    phone               TEXT,          -- 敏感，见 §8
    email               TEXT,
    city_current        TEXT,
    city_target         TEXT,
    diploma_year        INTEGER,
    graduation_date     TEXT,
    overseas_graduate   INTEGER,
    credential_ready    INTEGER,       -- 中留服认证状态
    updated_at          TEXT
);

-- 教育经历
CREATE TABLE education (
    id INTEGER PRIMARY KEY, degree TEXT, major TEXT, school TEXT,
    country TEXT, start_date TEXT, end_date TEXT, gpa TEXT,
    courses TEXT,              -- JSON 数组，供 LLM 按 JD 挑选相关课程
    honors TEXT
);

-- 工作/实习经历
CREATE TABLE experience (
    id INTEGER PRIMARY KEY, org TEXT, role TEXT, employment_type TEXT,
    start_date TEXT, end_date TEXT, city TEXT, domain TEXT,
    summary TEXT,              -- 一句话概括
    achievements TEXT,         -- JSON 数组，每条含 {text, metric, verifiable}
    skills TEXT                -- JSON 数组
);

-- ★ 项目库：内容生成的核心素材源
CREATE TABLE projects (
    id                INTEGER PRIMARY KEY,
    name              TEXT NOT NULL,
    role              TEXT,              -- 我在其中的角色
    org               TEXT,              -- 归属：某公司 / 课程 / 个人
    period            TEXT,
    domain            TEXT,              -- 所属领域，用于粗筛
    tech_stack        TEXT,              -- JSON 数组
    skills            TEXT,              -- JSON 数组，与技能词典对齐
    problem           TEXT,              -- 解决了什么问题
    approach          TEXT,              -- 怎么做的
    outcome           TEXT,              -- 结果（必须是事实）
    metrics           TEXT,              -- JSON：{指标名: 数值}，生成时只能引用这里的数字
    -- 三个粒度的现成描述，避免每次都让 LLM 从零写
    desc_short        TEXT,              -- 一行，用于简历项目列表
    desc_medium       TEXT,              -- 3-4 行，用于简历详述
    desc_long         TEXT,              -- 完整版，用于面试讲述与求职信
    keywords          TEXT,              -- JSON 数组，用于与 JD 做关键词匹配
    confidential      INTEGER DEFAULT 0, -- 涉密/不可外传，生成时排除
    weight            REAL DEFAULT 1.0,  -- 主观重要度，同分时优先选
    created_at        TEXT
);

-- 简历版本：每次生成存一版，可回溯可比对
CREATE TABLE resumes (
    id INTEGER PRIMARY KEY,
    job_id INTEGER,                     -- 针对哪个岗位生成，NULL = 通用版
    title TEXT,
    content_md TEXT,                    -- Markdown 正文
    content_json TEXT,                  -- 结构化版本，便于填表
    used_project_ids TEXT,              -- JSON 数组：本版选用了哪些项目
    generation_meta TEXT,               -- JSON：模型、prompt 版本、耗时、token
    fact_check TEXT,                    -- JSON：事实校验结果
    status TEXT,                        -- draft / reviewed / final
    created_at TEXT
);

-- 投递记录
CREATE TABLE applications (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL,
    resume_id INTEGER,
    cover_letter_id INTEGER,
    channel TEXT,                       -- 官网 / 邮件 / 内推 / 平台
    status TEXT,                        -- planned/applied/screening/interview/offer/rejected/closed
    applied_at TEXT,
    next_action TEXT,
    next_action_at TEXT,
    notes TEXT
);

-- 面试记录与复盘
CREATE TABLE interviews (
    id INTEGER PRIMARY KEY,
    application_id INTEGER,
    round TEXT,                         -- 一面/二面/HR面
    scheduled_at TEXT,
    questions_asked TEXT,               -- JSON 数组，实际被问到的问题
    my_answers TEXT,
    feedback TEXT,
    outcome TEXT
);
```

### 4.2 公司情报库（新增，需求 2 的关键增量）

```sql
CREATE TABLE company_intel (
    id            INTEGER PRIMARY KEY,
    company       TEXT NOT NULL,
    company_norm  TEXT NOT NULL,        -- 归一化名，复用 db.normalize_company
    business_line TEXT,                 -- 业务线/事业部
    team          TEXT,                 -- 具体的组（能拿到就填）
    what_they_do  TEXT,                 -- 这条线在做什么
    tech_stack    TEXT,                 -- JSON 数组
    recent_moves  TEXT,                 -- JSON 数组：近期动向（发布、融资、招聘扩张）
    sources       TEXT,                 -- JSON 数组：每条信息的出处 URL + 抓取时间
    confidence    TEXT,                 -- high/medium/low：信息可靠度
    collected_at  TEXT,
    UNIQUE (company_norm, business_line, team)
);
```

**`sources` 字段不是可选的。** 情报会喂进简历生成和面试准备，
一条错误情报会让你在面试里说错话。每条结论必须能点回原文。

### 4.3 生成物库

求职信、面试题、面试答案都走同一张表，用 `kind` 区分：

```sql
CREATE TABLE generations (
    id INTEGER PRIMARY KEY,
    job_id INTEGER,
    kind TEXT,          -- cover_letter / interview_questions / interview_answers / jd_analysis
    content_md TEXT,
    content_json TEXT,
    model TEXT,
    prompt_version TEXT,
    input_hash TEXT,    -- 输入指纹，用于缓存：同样的输入不重复花钱
    tokens_in INTEGER, tokens_out INTEGER, cost_estimate REAL,
    status TEXT,
    created_at TEXT
);
CREATE INDEX idx_gen_cache ON generations(kind, input_hash);
```

---

## 5. 模块设计

### 5.1 岗位获取与真实性校验（需求 1）

在现有采集框架上增加：

```
backend/crawler/
├── verifier.py        # 新增：链接存活 + 内容一致性校验
└── sources/           # 新增：按站点的官方 API 适配器
```

**「看情况调用 API」的落地方式**：优先级从高到低——

1. 企业官网的**官方招聘 API**（部分企业用 Moka / 北森 / 智联企业版，有公开 JSON 接口）
2. 招聘平台的**官方开放 API**（需申请，多数不对个人开放，能拿到就用）
3. 官方**邮件订阅**（IMAP 解析，这是登录墙站点的唯一正路）
4. 配置驱动的页面解析（现有能力）
5. 手工粘贴 URL 入库（兜底，最先能用）

第 5 条应当**最先实现**——哪怕一个爬虫都没写，手动粘 URL 也能立刻获得打分、生成、跟进的全部能力。

### 5.2 公司情报采集（需求 2 增量）

**这是本阶段合规风险最高的模块，边界必须单独划。**

采集对象从「职位」变成了「组织与团队」，很容易滑向抓取个人信息。

**允许采集：**
- 公司官网的业务介绍、产品页、技术博客
- 公司 GitHub / Gitee 组织的公开仓库与技术栈
- 该公司**其他公开职位**的 JD（同一业务线的岗位互相印证，这是最有效的信号源）
- 公开新闻、公告、财报中的业务描述
- 公开的专利、论文、技术演讲

**禁止采集：**
- 任何员工的个人信息（姓名、职位、联系方式、社交账号）
- 需登录才能看到的内容（脉脉/领英的人脉信息、内部讨论）
- 通过职位信息反推特定个人的身份

**实现要点：**
- 每条情报必须带 `sources`（URL + 抓取时间），前端可点回原文
- `confidence` 分级：官网/公告 = high，技术博客/其他 JD = medium，新闻推测 = low
- 情报有时效，超过 90 天标记为过期并提示重新采集
- 采集失败不阻塞主流程，简历生成时降级为「无情报」模式

### 5.3 AI 生成层（需求 2、5）

```
backend/generation/
├── client.py          # Anthropic API 封装：重试、超时、成本统计、并发控制
├── cache.py           # 按 input_hash 缓存，同样输入不重复花钱
├── selector.py        # 项目库选材（规则粗筛 + LLM 精选）
├── resume.py          # 简历生成
├── cover_letter.py    # 求职信生成
├── interview.py       # 面试题与参考答案生成
├── fact_check.py      # ★ 事实校验：生成内容是否都能溯源到项目库
└── prompts/           # prompt 模板，带版本号
```

**项目库选材的两段式设计**（不要一步交给 LLM）：

1. **规则粗筛**：用现有技能抽取从 JD 提技能，与 `projects.skills` / `keywords` 求交集，
   按重合度 × `weight` 排序，取 Top 8。这一步不花钱、可解释、结果稳定。
2. **LLM 精选**：把 Top 8 的 `desc_medium` + JD + 公司情报一起给模型，
   让它选 3–4 个最相关的，并说明**为什么选它**、**该突出哪一面**。
   返回结构化 JSON，不要自由文本。

这样做的好处：粗筛保证不会漏掉明显相关的项目，精选保证语义层面的贴合，
而且模型的选择理由可以展示给用户复核。

**简历生成的输入组装：**

```
个人档案 + 选中的项目（含 metrics 原始数字）
+ 目标 JD 全文 + 岗位画像打分结果（哪些维度匹配、哪些是缺口）
+ 公司情报（这条业务线在做什么、技术栈、近期动向）
+ 简历模板偏好（篇幅、语气、中英文）
→ 输出结构化 JSON（便于后续填表）+ Markdown（便于阅读导出）
```

**必须在 prompt 中硬约束的三条：**
1. 只能使用输入中给出的事实，不得新增任何经历、数字、成果；
2. 所有量化指标必须原样引用 `metrics` 中的数值，不得估算或夸大；
3. 若某段经历与 JD 无关，可以省略，但不得改写成相关的样子。

**成本控制**：每日调用上限做成配置项；缓存命中直接返回；
A/B 档岗位才调用生成，C 档只打分不生成。

**面试题生成**应同时产出三类：
- 基于 JD 的技术/业务问题
- 基于**你的简历**的追问（面试官一定会挖项目细节）
- 基于**公司情报**的针对性问题（「你了解我们这条线在做什么吗」）

### 5.4 表单填充辅助（需求 3，最后做）

**边界已确定：自动填充，不自动提交。** 生成的内容填进表单后停下，由本人核对后手动点提交。

理由有三：合规（自动投递违反几乎所有平台条款）、有效（国企网申有验证码与人工审核，
自动提交跑不通）、以及**求职信和简历本来就该在发出前被人读一遍**。

**「AI 填表」的实现思路**：网申表单千差万别，硬编码选择器必然频繁失效。改用视觉/语义驱动：

1. 浏览器扩展或本地脚本读取当前页面的表单结构（字段 label、type、options）
2. 把表单结构 + 个人档案 + 已生成的简历 JSON 一起交给模型
3. 模型输出「字段 → 填充值」的映射（结构化 JSON）
4. 脚本执行填充，**高亮所有被填写的字段**，不确定的字段留空并标注
5. 停在提交按钮前，等人工确认

**必须留空由人工填写的字段**：身份证号、银行账号、密码、验证码、任何承诺性勾选项。

### 5.5 跟进状态机（需求 4）

状态流转：`planned → applied → screening → interview → offer / rejected / closed`

- 每次状态变更写入 `applications` 并生成 `next_action` 与 `next_action_at`
- 超过 14 天无进展自动提示跟进或归档
- 面试前 1 天推送该岗位的面试题与公司情报
- 招聘节点日历（已实现于 `radar.py`）继续复用

---

## 6. 前端 UI

### 6.1 定位转变

现有前端是**分析工具**（看图表、看统计）；新阶段是**工作台**（每天在这里干活）。
核心变化：从「浏览数据」变成「推进任务」。

### 6.2 页面规划

| 页面 | 作用 | 状态 |
|---|---|---|
| **今日待办** | 首屏。今天该投哪几个、哪几个该跟进、哪个面试要准备 | 新建 |
| 岗位雷达 | A/B/C 分档 + 评分拆解 + 择业期证据 | 已写，待验证 |
| 岗位详情 | JD 全文 + 打分拆解 + 公司情报 + 生成入口 | 扩展 |
| **生成工作台** | 左 JD / 中生成结果 / 右事实溯源，三栏对照编辑 | 新建 |
| **项目库** | 增删改查项目，三个粒度的描述编辑 | 新建 |
| **投递看板** | Kanban，按状态列展示 | 新建 |
| 面试准备 | 题目 + 参考答案 + 复盘记录 | 新建 |
| 市场分析 / 技能图谱 | 保留现有 | 已有 |
| 采集控制台 | 增加公司情报采集入口 | 扩展 |

### 6.3 技术选型：是否上框架

**现状**：零依赖原生 JS + 手绘 SVG，约 1700 行，断网可用。

**判断**：**继续用原生，但做模块化拆分。** 理由——

- 新增页面里真正复杂的只有「生成工作台」（三栏联动编辑），其余是列表与表单
- 引入构建工具会牺牲现有的「双击 index.html 就能跑」和断网可用性
- 但 `app.js` 已近 1200 行，继续堆会失控

**建议做法**：
- 拆成 ES Modules（`views/radar.js`、`views/workbench.js`…），用原生 `<script type="module">`，无需构建
- 抽一个极简的状态管理（一个 store 对象 + 订阅回调，约 50 行）
- 表单与列表用模板函数复用，不引入组件框架

**若「生成工作台」的交互复杂度超出预期**（富文本编辑、拖拽排序、实时 diff），
再单独为该页引入轻量库（如 CodeMirror），仍保持其余页面零依赖。

---

## 7. 权限分层

### 7.1 先回答一个前置问题

**这套系统是「本人自用」还是「对外提供服务」？** 这决定的不只是技术方案，还有法律性质：

- **自用**：采集公开岗位数据做个人分析，风险可控。
- **对外服务**：把采集来的岗位数据提供给他人访问，性质变成「数据服务」，
  可能涉及侵权与不正当竞争，风险显著上升。

**建议：默认按自用设计，权限分层只作为「多设备访问」与「误操作防护」，不做多租户。**
如果确实要开放给他人使用，需要重新评估数据来源的合规性（届时应只保留官方 API 与手工录入的数据）。

### 7.2 角色设计（自用前提下）

| 角色 | 权限 |
|---|---|
| `owner` | 全部。唯一能查看/修改个人档案、API Key、Cookie，能执行采集与生成 |
| `viewer` | 只读岗位库与分析页。**看不到**个人档案、简历、投递记录、API Key |
| `guest` | 只读脱敏后的市场分析（薪资分布、技能图谱），无岗位明细 |

### 7.3 实现要点

- 认证：本地部署用单一 owner token（环境变量），无需账号体系
- 若需远程访问：加一层反向代理 + Basic Auth 或 OAuth，**不要自己实现密码存储**
- 敏感接口（`/api/me`、`/api/radar/profile`、`/api/generate/*`、`/api/crawl`）强制 owner
- 前端按角色隐藏入口，但**后端必须独立鉴权**——前端隐藏不是安全措施
- 审计日志：所有生成调用、采集任务、档案修改记录到 `audit_log` 表

---

## 8. 敏感信息管理

这套系统会同时持有：个人身份信息、登录 Cookie、LLM API Key、投递记录。
**任何一项泄露都是实际损失**，必须在仓库层面杜绝。

| 类别 | 存放位置 | 保护措施 |
|---|---|---|
| 个人档案（姓名、手机、邮箱） | SQLite `me` 表 | `data/` 已 gitignore |
| 匹配规则与画像 | `config/profile.yaml` | 已 gitignore，提供 `.example` 模板 |
| 登录 Cookie | `config/cookies/*.txt` | 已 gitignore |
| **LLM API Key** | `.env` | **新增**，必须 gitignore；代码中只从环境变量读取 |
| 简历与投递记录 | SQLite | `data/` 已 gitignore |

**额外措施：**
- 加 `pre-commit` 钩子扫描待提交内容中的 `sk-ant-`、手机号、身份证号模式
- 首次运行时自检：若发现 `.env` 或 `profile.yaml` 被 git 跟踪，直接报错退出
- 导出简历/报告时提供「脱敏模式」（隐去手机号邮箱），便于分享给他人看格式

---

## 9. GitHub 维护

### 9.1 仓库策略

**建议：私有仓库。** 该仓库包含个人求职策略、目标公司清单、简历内容，
即使敏感文件已 gitignore，历史提交与 issue 讨论仍可能泄露意图。

若确实要开源，应拆成两个仓库：
- `job-hub-core`（公开）：采集框架、NLP、打分引擎，不含任何个人数据
- `job-hub-private`（私有）：profile、项目库、简历、投递记录

### 9.2 分支与提交

- `main`：始终可运行。每次合并前必须跑通 `tests/`
- `feat/*`：单个功能一条分支，例如 `feat/company-intel`
- 提交信息用中文，说明**为什么改**而不只是改了什么
- 单次提交不跨模块——采集层与生成层的改动不要混在一起

### 9.3 CI（GitHub Actions）

最小可用配置：

```yaml
# .github/workflows/test.yml
on: [push, pull_request]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: '3.12' }
      - run: pip install -r requirements.txt
      - run: python -m tests.test_nlp
      - run: python -m tests.test_adapters      # 全 mock，不发真实请求
      - run: python -m tests.test_crawl
      - run: python -m tests.test_analysis
```

注意：**CI 中不要跑任何真实站点采集**，也不要注入真实 Cookie 或 API Key。
生成层的测试必须 mock LLM 响应，否则每次 push 都在花钱。

### 9.4 秘密扫描

启用 GitHub 的 Secret Scanning 与 Push Protection。
本地补一道 `pre-commit`：

```bash
# .git/hooks/pre-commit
if git diff --cached | grep -qE 'sk-ant-[A-Za-z0-9]|1[3-9]\d{9}'; then
  echo "检测到疑似 API Key 或手机号，已阻止提交"
  exit 1
fi
```

---

## 10. 分期计划

| 期 | 内容 | 产出判据 |
|---|---|---|
| **0** | 验证岗位雷达前端；建个人数据库表；项目库录入界面 | 项目库能增删改查，雷达页渲染正确 |
| **1** | 手工粘 URL 入库 + 链接存活校验 + LLM 简历/求职信生成 + 事实校验 | 粘一个 JD 链接，能拿到一份可用简历草稿 |
| **2** | 公司情报采集 + 情报注入生成 + 面试题生成 | 简历中能体现对该业务线的了解，且每条情报可溯源 |
| **3** | 投递看板 + 跟进状态机 + 面试复盘 | 完整走通一次「投递→面试→复盘」 |
| **4** | 官方 API / 邮件订阅接入，扩大岗位来源 | 每日自动新增岗位，无需手工粘贴 |
| **5** | 表单填充辅助（不自动提交） | 网申页面能一键填充并停在提交前 |

**第 1 期做完系统就已经可用了**——后面每一期都是增量，不影响已有能力。

---

## 11. 开放决策点

以下问题需要使用者拍板，实现前不要自行假设：

1. **简历输出格式**：Markdown / Word / PDF / 还是直接对接某个简历模板？
   （现有项目已验证 Word 生成链路：docx-js 生成 → Word COM 转 PDF → pymupdf 渲染校验）
2. **中英文简历**：是否需要双语版本？外企岗位是否自动切英文？
3. **LLM 预算上限**：每日/每月的调用成本上限设多少？超限后是排队还是拒绝？
4. **模型选择**：全部用同一个模型，还是选材用小模型、终稿用大模型以控制成本？
5. **公司情报的时效**：90 天过期是否合适？是否需要在面试前强制刷新？
6. **是否需要远程访问**：只在本机用，还是要能从手机看？后者需要 §7.3 的额外工作。

---

## 12. 踩过的坑（避免重犯）

这些是 v1.0 开发过程中**实际撞出来的**，不是理论风险。新阶段涉及相同模块时请先读这一节。

| 坑 | 症状 | 根因与对策 |
|---|---|---|
| JD 里「有实习经历者优先」 | **全部岗位被判成实习岗**（实习占比 100%） | 每份 JD 都有这句话。必须区分强弱信号：标题与工作性质字段算强信号，正文算弱信号且要先剔除描述求职者背景的片段 |
| FTS5 trigram 对短查询词 | 搜「后端」「算法」「实习」全部返回 0 条 | trigram 按 3 字符滑窗建索引，<3 字符查询必空。中文两字词最常用，必须加 LIKE 混合路由 |
| 技能榜被软技能霸榜 | 前五全是「沟通能力」「抗压能力」 | 每份 JD 都写。软技能与出现率 >85% 的通用要求单独归类，不占主榜 |
| 技能共现网络糊成一团 | 所有节点两两相连 | 软技能与所有硬技能共现。构图前必须过滤，连边从 115 降到 52 |
| 筛「只看实习」时薪资空白 | 统计结果全是「—」 | 代码硬编码「排除实习岗」与用户筛选条件互斥。口径必须随筛选动态切换 |
| 公司类型判定漏判 | 中电科 32 所判成 other，少拿 8 分 | 关键词只写了缩写「中电科」，公司全称是「中国电子科技集团公司」。必须覆盖全称 |
| 公司类型过度匹配 | 卫宁健康（民企）判成地方国企 | 关键词放了「集团股份有限公司」这类泛化词，民企同样这么起名。只放国资标识与具体企业名 |
| Windows 编码 | 中文 JD 读入即乱码 | `open()` 在 Windows 默认 GBK，所有文件读写必须显式 `encoding="utf-8"` |
| docx 内容静默丢失 | 整节渲染成空白 | 把 `['字符串']` 当 children 传给 docx-js 会被静默丢弃，必须转成 TextRun |
| docx 列表编号累加 | 第二章的「1.」变成「6.」 | 编号在同一 instance 内跨章节累加，每组列表必须开新 instance |

---

## 13. 快速上手

```bash
cd campus-job-hub && pip install -r requirements.txt
```

```bash
python run.py --seed
```

```bash
python -m tests.test_nlp && python -m tests.test_adapters
```

关键文件：
- `config/profile.yaml` — 你的画像与打分规则（改这个不用改代码）
- `config/skills.yaml` — 技能词典（169 条，可自由扩充）
- `config/sources.yaml` — 数据源配置（接口变了改这里）
- `backend/matching/scorer.py` — 打分引擎，读懂它就懂了整套匹配逻辑
- `backend/nlp/graduate_window.py` — 择业期识别，本系统最独特的部分
