# 个性化论文推荐实施计划

## 目标

把当前的 RSS 定时分析升级为可持续学习研究者偏好的论文推荐工具。读者可以对推荐论文点赞或点踩；反馈保存后用于调整后续文章的个性化排序，同时保留原始 LLM 相关性评分，便于解释和纠偏。高分论文进入独立配置的精读流程，默认只对可获取全文的 arXiv 论文执行。整套功能使用同一份代码和 SQLite 数据模型，支持在本机运行，也支持部署到有持久化存储的服务器；邮件不是运行前提。

## 仓库现状与约束

- 论文采集、分析、导出由 `src/orchestrator_jekyll.py` 驱动；现有 Jekyll 站点是静态页面。
- 站点目前只把书签存入浏览器 `localStorage`，没有提交点赞/点踩的服务端 API。
- `src/database.py` 已有 SQLite 论文表和 `data/radar.db`，适合作为个人使用的反馈持久层；数据写入使用 `INSERT OR REPLACE`，需确保后续迁移不会因论文重写而丢失反馈。
- `config/research_directions.md` 与 `config/curated_papers.yaml` 已提供研究描述和精选论文 few-shot 校准；应继续作为推荐依据，而非另建互不兼容的兴趣体系。
- 当前精读开关为 `DEEP_READ_ENABLED`，但门槛复用了普通推荐的 `MIN_RELEVANCE_SCORE`。新增单独精读门槛，避免推荐阈值变化造成深读调用量意外增长。
- 现有 GitHub Actions 只生成静态产物，不能安全地接收用户投票。个性化版本应由本地或用户控制的服务器运行 API 与数据存储；GitHub Pages 可继续作为只读归档，不应承载可写反馈。

## 范围与默认行为

### 功能需求

1. 在推荐卡片和论文详情中提供点赞、点踩、撤销/切换反馈；反馈按论文和个人 profile 持久化，刷新页面或重新运行后仍保留。
2. 相关性分析拆成多个可解释维度，分别保留维度分数、简短理由和证据置信度，再计算学术匹配基线分；避免单一总分掩盖“主题相关但方法不适用”等情况。
3. 反馈用于后续论文的个性化排名。保留各维度分数和 `academic_score`，另行计算 `personalized_score`，避免把用户偏好误写成论文客观相关性或 few-shot 训练标签。
4. 评分排序综合多维学术分析和用户对历史论文的反馈；新 profile 无反馈时退化为学术基线排序。每个 profile 的加减分设上限，防止少量反馈造成排序剧烈漂移。
5. 每篇论文清楚显示各维度分、学术基线分、个性化分、摘要证据置信度及反馈状态；排序默认按个性化分，可切换回学术基线排序。
5. 精读门槛使用独立配置 `DEEP_READ_MIN_SCORE`，默认 `8.0`；仅对达到门槛且支持获取全文的 arXiv 论文执行。精读结果和状态继续写入论文记录，失败明确记录，不应静默伪装成完成。
6. 同一程序支持本机和服务器两种部署。研究描述、精选论文、LLM 凭据和精读阈值由部署环境的 `.env` 与 `config/` 提供；SQLite 数据目录必须持久化。
7. 关闭邮件推送时，采集、分析、反馈、推荐和精读功能仍可完整工作。

### 非目标（第一版）

- 多研究者共享/协作、公开注册与复杂角色权限。
- 用用户反馈自动修改 `research_directions.md` 或覆写人工精选论文。
- 承诺对需要订阅或机构登录的出版商 PDF 进行下载；先支持合法可访问的 arXiv 全文。
- 将 GitHub Pages 作为反馈数据库或在静态页面中暴露服务端/API/LLM 密钥。

## 技术实施方案

### 系统架构

新增轻量 FastAPI 服务用于同源提供现有静态站点和反馈 API；继续使用现有 Python pipeline、数据模型与 SQLite。API 和一次性 pipeline 共用同一持久数据库。采集任务由本机 Windows 任务计划程序或服务器 cron 定时触发，避免在 Web 请求中运行耗时 LLM/PDF 工作。

```mermaid
flowchart TD
  subgraph UI["前端：现有 Jekyll / Alpine.js"]
    Page["论文列表与详情"]
    Vote["点赞 / 点踩 / 撤销"]
    Rank["原始分 / 个性化排序"]
    Page --> Vote
    Page --> Rank
  end

  subgraph API["应用 API：新增 FastAPI"]
    Papers["GET /api/papers"]
    Feedback["PUT /api/papers/{id}/feedback"]
    Auth["本机访问限制 / 服务器单用户认证"]
    Papers --> Auth
    Feedback --> Auth
  end

  subgraph Logic["业务逻辑：Python"]
    Personalizer["个性化排序服务"]
    Pipeline["现有 RSS + LLM pipeline"]
    DeepRead["arXiv 全文精读"]
    Config["research_directions.md + curated_papers.yaml + .env"]
    Pipeline --> Config
    Pipeline --> DeepRead
    Papers --> Personalizer
    Feedback --> Personalizer
  end

  subgraph Data["数据层：SQLite"]
    PaperDB["papers（原始分、分析与精读）"]
    VoteDB["paper_feedback（用户反馈）"]
    Runs["pipeline_runs"]
    Personalizer --> PaperDB
    Personalizer --> VoteDB
    Pipeline --> PaperDB
    Pipeline --> Runs
  end

  subgraph Infra["部署"]
    Local["本机：FastAPI + Windows 任务计划程序"]
    Server["服务器：Docker Compose + 持久化卷 + cron"]
    Backup["SQLite 定期备份"]
    Local --> API
    Server --> API
    Data --> Backup
  end

  UI <-->|同源 JSON 请求 / 响应| API
```

#### 边界与部署

- API 第一版只服务单个研究者 profile。服务器模式必须要求认证、TLS 和受限来源；本地模式默认只绑定 `127.0.0.1`。不要把写入 token 放进静态前端代码。
- FastAPI 负责提供 Jekyll 构建产物和 `/api`，尽量保持同源，避免公开 CORS 和浏览器持久化令牌。服务器反向代理负责 TLS。
- 本机计划任务直接调用现有 pipeline 命令；服务器由 cron 调用同一个一次性容器任务。API/Web 与 pipeline 共用持久化数据卷，计划任务避免并发重叠。
- MVP 使用单机 SQLite，不做多副本水平扩容。服务器部署必须使用持久化卷并设置备份/恢复流程；如未来出现多人并发或高可用需求，再迁移 PostgreSQL。
- GitHub Actions 现有数据归档可以保留，但与可写个人反馈库分离；不能把每次反馈经由浏览器直接提交到 GitHub。

#### 技术栈选择

| 层 | 选择 | 理由 |
|---|---|---|
| UI | 现有 Jekyll、Alpine.js、原生 `fetch` | 复用论文卡片、筛选与详情，不引入前端构建链 |
| API | FastAPI、Pydantic | Python 项目内新增薄 API；输入校验明确，能复用数据库和领域模型 |
| 业务逻辑 | Python 服务模块 | 评分公式可独立测试，pipeline/API 使用同一实现 |
| 持久化 | SQLite，增量 schema migration | 已有 `RadarDatabase`、`papers` 和 `pipeline_runs`；个人场景足够 |
| 调度 | Windows Task Scheduler / Linux cron | 复用现有 CLI，避免长任务阻塞 API，也避免新引入常驻调度器 |
| 服务器封装 | Docker Compose + 数据卷 | 让服务器版与本地容器版使用同一套环境变量与启动入口 |

### 个性化评分

建立独立 `PersonalizationService`，不改写 `PaperAnalysis.relevance_score`：

1. 先计算维度化的学术分析，再形成 `academic_score`。研究方向和 `curated_papers.yaml` 继续通过现有分析 prompt 生效。
2. 从历史投票形成平滑的特征偏好：先使用论文 direction、LLM keywords 和 feed/source；只使用用户明确投票过的论文，不把未投票视为负反馈。
3. 对候选文章的特征偏好求和，得到有上下界的 `feedback_adjustment`；`personalized_score = clamp(academic_score + feedback_adjustment, 0, 10)`。加权系数和每个 profile 的最大调整值放在应用配置中并给出保守默认值。
4. 展示维度分、学术基线分、调整量和个性化分；排序优先个性化分。无历史反馈时 `feedback_adjustment = 0`，行为与学术基线排序一致。
5. 第一版的调整理由只显示可解释特征（例如“与你点赞过的论文共享方向/关键词”），不宣称因果或模型置信度。
6. 点踩只表示“这类推荐对我不感兴趣”，不删除论文、不直接降低论文的学术基线分，也不把它当作研究内容质量评价。

#### 学术相关性分析维度

在现有 `direction`、`relevance_score`、摘要和关键词基础上，将 LLM 输出扩展为结构化 rubric。每个维度均输出 `score`（0–10）、简短 `reason` 和 `evidence`（摘要/全文中支持判断的依据）；不要只生成没有证据的数字。

| 维度 | 衡量内容 | 建议初始权重 |
|---|---|---:|
| 研究问题/主题匹配 | 论文研究问题是否直接对应 `research_directions.md` 中的兴趣，而非只出现相同术语 | 30% |
| 方法与理论工具匹配 | 证明技术、模型、实验方法是否对研究方向有用，例如熵方法、DI 安全证明、热力学界限 | 20% |
| 结果与研究价值 | 主要结论是否推进目标问题、提供新界限/定理/实验结果，而非泛泛相关 | 20% |
| 新颖性与贡献强度 | 相对论文自述的已有工作，贡献是否明确且有实质性；仅凭摘要时保守评分 | 15% |
| 可迁移性/可用性 | 结果、方法或工具能否启发研究者当前方向；不等同于应用价值或发表声望 | 15% |

- 权重配置总和必须为 1；首版使用上述默认值并做配置校验。`academic_score` 为加权平均，采用 0.1 精度；保留所有分项，前端可查看公式和理由。
- “方向归属”继续是分类结果，不额外当作独立加分项，避免和主题匹配重复计分。
- 证据置信度单独表达（例如 `high/medium/low`），不混入论文分数。RSS 摘要信息不足时标记低置信度并给出“需全文确认”，不能把猜测包装成精确评估。
- 每个维度允许 `not_enough_evidence`；此时不将缺证据当成 0 分，而是对其余可评维度重新归一化权重，并降低整体置信度。
- 对用户最关心的特征，反馈仍用于独立的个性化调整：点赞/点踩表达总体兴趣，不自动推断用户偏好的是新颖性、方法还是应用性。后续可在 UI 增加可选反馈原因（如“主题不符”“方法有用”“缺乏新意”），有足够样本后再学习维度偏好，避免第一版复杂过度。
- prompt、数据模型、API 响应均保留 schema 版本号；LLM JSON 解析失败时显式记录并重试/标为分析失败，不能静默回退到单一总分。

初始系数应通过单元测试和少量历史投票手工验证；上线后记录基线分和最终排序，不自动训练或在线更新 LLM。

### 数据模型

```mermaid
erDiagram
  PAPERS ||--o{ PAPER_FEEDBACK : receives
  PAPERS {
    text id PK
    text title
    real score "legacy/base compatibility"
    real academic_score
    text dimension_scores "JSON"
    text dimension_reasons "JSON"
    text evidence_confidence
    text direction
    text keywords
    text deep_read
  }
  PAPER_FEEDBACK {
    text profile_id PK
    text paper_id PK,FK
    integer vote "1 like, -1 dislike"
    text created_at
    text updated_at
  }
```

#### 表与索引

- 复用 `papers`：`score` 保持原始 LLM 分；第一版个性化分实时计算，不冗余写回论文行。
- 新增 `paper_feedback`：
  - `profile_id TEXT NOT NULL`：第一版默认为 `default`，为未来多 profile 留出隔离键。
  - `paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE`。
  - `vote INTEGER NOT NULL CHECK (vote IN (-1, 1))`。
  - `created_at TEXT NOT NULL`、`updated_at TEXT NOT NULL`。
  - 主键 `(profile_id, paper_id)`；重复 PUT 更新 vote，确保每篇论文每个 profile 只有一个当前反馈。
- 索引 `(profile_id, vote)` 及 `paper_id`（后者若未被 SQLite 主键/外键访问计划有效覆盖时保留），供兴趣聚合和论文详情查询使用。
- 方向、关键词来自已有论文数据；第一版不建重复 feature 表。精读结果沿用 `papers.deep_read`，精读状态如需区分“未尝试/不支持/失败/成功”，在 migration 中增加明确状态列或状态表，不靠空字符串猜测。

#### Migration 与数据安全

- 在 `RadarDatabase` 采用幂等增量 migration 创建新表/列，不重建 `papers` 表。
- 修复或规避 `INSERT OR REPLACE` 对有外键子表的删除重插语义：保存论文时改用 `INSERT ... ON CONFLICT(id) DO UPDATE`，避免每日重复分析清除既有反馈。
- 先为旧数据库做迁移测试，再备份后升级；SQLite 外键保持启用。备份包含数据库和 `-wal` 状态（优先使用 SQLite backup API）。

### API 设计

所有响应为 JSON；由同源前端调用。错误响应统一为 `{"detail": "...", "code": "..."}`。

| 方法 | 路径 | 用途 | 输入/输出 |
|---|---|---|---|
| `GET` | `/api/papers` | 列出可筛选论文 | query: `limit`, `offset`, `direction`, `sort=personalized\|academic`, `recommended_only`; 返回维度分/理由、学术基线分、个性化分、证据置信度、当前 vote、精读状态 |
| `GET` | `/api/papers/{paper_id}` | 论文详情 | 返回摘要、维度化 LLM 分析、证据、精读结果和当前 feedback |
| `PUT` | `/api/papers/{paper_id}/feedback` | 创建或替换反馈 | body `{"vote": 1 \| -1}`；返回保存后的 vote、学术基线分和个性化分 |
| `DELETE` | `/api/papers/{paper_id}/feedback` | 撤销反馈 | 幂等删除；返回 `{"vote": null}` |
| `GET` | `/api/profile/summary` | 展示个人兴趣反馈摘要 | 返回投票数及主要正/负向特征，不泄漏其他 profile |

- Pydantic 校验 paper id、vote 值、分页上限；未知论文返回 `404`，无效 vote 返回 `422`，未认证返回 `401`，未授权来源返回 `403`。
- 写接口用事务；profile 身份由服务器端会话确定，不能信任客户端提交的 `profile_id`。
- API 使用合理分页和上限；静态页面与 API 同源部署。初期无缓存，反馈写入后立即使该 profile 的排名结果生效。

### 前端与交互

- 在现有 paper card 和 modal 增加可访问的点赞/点踩按钮，使用文本/ARIA 标签和键盘可操作状态；选中后明确高亮，再次点击撤销，点击另一方向则切换。
- 论文卡片展示简洁的学术基线分和个性化分；详情展开显示各维度分、理由、摘要证据及整体证据置信度，不用单一分数替代解释。
- 页面初始化通过 API 加载论文和 feedback；网络错误显示可见重试提示，不静默落回浏览器本地状态。
- 保留书签功能及既有 `localStorage` key；点赞/点踩与书签分开，不把浏览器书签迁移成投票。
- 增加“个性化排序 / 原始评分排序”切换，并在列表和详情中展示两种分数和调整理由。保留现有方向、来源、日期、关键词筛选。
- 前端不保存 LLM API key、管理员 token 或服务器口令；服务器用安全 cookie/session 或反向代理认证保护 API。

### 高分论文精读

- 新增 `DEEP_READ_MIN_SCORE=8.0`，在 `.env.example`、`config_loader.py`、`Config`、GitHub Actions 环境说明和部署文档中保持同名同义。
- `deep_read_high_score_papers` 仅以该门槛筛选，不再复用 `MIN_RELEVANCE_SCORE`；精读条件使用原始 LLM 分，个性化分只改变列表优先级，避免因单个点赞意外增加昂贵的精读请求。
- 精读先限于 arXiv 全文，按现有缓存键去重；对不支持的来源标记“暂不支持全文”，对下载/LLM 错误记录失败状态与日志，允许后续重试。
- 提供 `DEEP_READ_ENABLED=false` 总开关；支持阈值配置，不在第一版加入每天精读 N 篇的隐式限流。若运行成本需要上限，再新增明确的 `DEEP_READ_MAX_PAPERS_PER_RUN` 配置。

## 分阶段实施

### 阶段 1：数据与偏好服务

1. 为 SQLite 增加反馈 migration 与 CRUD，修正论文 upsert，确保 pipeline 重跑保留 votes。
2. 实现纯函数/服务层个性化分、平滑特征统计和可解释理由；加入无反馈及正负反馈测试。
3. 增加阈值配置，并让深读筛选使用独立原始分门槛。

**完成门槛：** 数据迁移幂等；pipeline 重跑不丢反馈；`DEEP_READ_MIN_SCORE=8.0` 时低于 8.0 不触发精读。

### 阶段 2：反馈 API 与 UI

1. 新增 FastAPI 应用、同源静态资源挂载、论文查询和 feedback endpoints。
2. 用现有 Alpine.js 页面接入 API，完成点赞、点踩、撤销、状态同步、双分数显示和错误提示。
3. 增加本地启动命令；绑定 loopback，关闭邮件时验证主流程仍可运行。

**完成门槛：** 点击后数据库持久化；重启 API/浏览器后显示一致；空白/非法 vote 被拒绝；已有搜索、筛选、书签功能无回归。

### 阶段 3：服务器与日常调度

1. 提供 Docker Compose API/Web 服务、只读配置挂载、持久化 SQLite 数据卷和健康检查。
2. 服务器配置要求 TLS 反向代理和单用户认证；本地模式保持 loopback 默认安全。
3. 文档分别说明 Windows 任务计划程序和 Linux cron 如何触发现有 pipeline CLI，配置如何放在 `.env`/`config/`，如何备份与恢复。
4. 将 GitHub Pages 定位为只读归档；提醒在多环境运行时指定唯一反馈数据库，不自动同步私有反馈到公开仓库。

**完成门槛：** 新机器可按文档启动；容器重建后 votes 和 deep-read 数据仍存在；未经认证的服务器写请求失败；定时任务输出可追踪日志。

## 验证计划

- 单元测试：vote 校验/切换/撤销；方向/关键词偏好平滑；调整上下限；无反馈基线排序不变；深读分数边界和禁用开关。
- 相关性 rubric 测试：维度 schema 完整、分项及权重边界、缺证据时权重重归一化、低证据置信度提示、相同总分但不同维度可正确呈现；LLM 输出解析失败必须可观察且不得静默降级。
- 数据库测试：旧版 DB migration、重复 migration、外键、并发读写、论文 upsert 保留 feedback、备份恢复。
- API 测试：成功读写、未认证/未授权、论文不存在、非法 vote、分页边界、反馈后分数立即变化。
- UI 测试：选中态、键盘和屏幕阅读器标签、网络错误、刷新恢复、书签回归、原始/个性化排序切换。
- 集成测试：RSS pipeline → LLM 分析 → 达阈值 arXiv 精读 → SQLite 持久化 → API 显示/投票 → 下一批新论文个性化排序。
- 部署验收：本机 Windows 与 Linux Docker 两条路径；关闭邮件；数据库持久化、备份恢复及日志检查。

## 风险与控制

| 风险 | 控制措施 |
|---|---|
| 点踩被误解成论文质量标签 | UI 文案标明是“对我是否感兴趣”；只改变个人排名 |
| 多维分数看似客观但实际由摘要推断 | 为每个维度提供证据与置信度；证据不足显式标记，精读后允许补充全文分析 |
| 少量投票导致推荐偏移过大 | 平滑统计、每特征最少样本保护、全局调整上限、保留原始分 |
| pipeline upsert 删除反馈 | 在引入外键反馈表前改为 `ON CONFLICT DO UPDATE` 并测试重跑 |
| 服务器公开 API 接收垃圾写入 | TLS、服务端认证、同源部署、请求校验、日志与限速 |
| 精读令 LLM/PDF 费用增长 | 独立 8.0 默认阈值、仅 arXiv、缓存、全局开关、报告精读数量 |
| 静态 GitHub Pages 不支持持久化投票 | 可写 UI/API 部署在本机或用户控制服务器；Pages 保持只读 |
| 单机 SQLite 不适合多副本 | 第一版限定单实例；未来多人/高并发需求再迁移 PostgreSQL |
