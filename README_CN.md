# Quantum RSS Radar — AI 驱动的每日学术论文追踪

从 arXiv / Nature / Science / APS / IEEE / ACM 等 RSS 源自动追踪最新论文，用 LLM 按你的研究方向评分筛选，生成每日推荐网页和邮件摘要。

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/Docker-ready-blue?logo=docker)](https://www.docker.com/)

> 因精力有限可能无法及时响应 issues 和 PR。但项目保持开放，欢迎 fork 和自由使用。

---

## ✨ 功能

| 功能 | 说明 |
|------|------|
| 📡 **RSS 初步获取** | 从配置的 RSS 源获取最新论文标题 + 摘要 |
| 🎯 **多维相关性分析** | 分别评估主题、方法、结果价值、新颖性和可迁移性，附证据与置信度 |
| 👍 **个性化反馈** | 本地/服务器 dashboard 的点赞/点踩保存到 SQLite，影响后续同类论文排序；GitHub Pages 为只读 |
| 📝 **高评分论文摘要报告** | 评分 ≥ 阈值 → 生成结构化摘要（TLDR / 动机 / 方法 / 结果 / 结论） |
| 📄 **arXiv 全文深度阅读** | 学术评分达到可配置阈值（默认 8.0）→ 下载 PDF 并生成精读分析 |
| 📧 **按源邮件推送** | 每个 feed 在 `config/rss_sources.yaml` 里独立设 `update_frequency` / `min_score` / `max_items`；相同频率的 feed 合并为一封邮件（工作日 arXiv / 周末期刊 / 月度 Nature+Science / 季度） |
| 🌐 **季度高分网页** | 网页展示最近一个季度、打分最高的文章，分为 **Preprints / Publications** 两个 Tab |
| 🔗 **确定性去重** | arXiv 的 v1/v2 等不同版本、以及 arXiv 与期刊版都视为**不同文章**（不做跨源合并）；期刊按 DOI 去重，arXiv 按带版本的 id |
| 🌐 **静态网页** | Jekyll 静态网站，可搜索、按方向筛选、统计 |
| 🎯 **按研究方向分类** | LLM 自动把论文分到 `research_directions.md` 中对应的方向 |
| 🏷️ **自动关键词标签** | LLM 提取技术关键词，自动累积、匹配、归类 |
| 🗃️ **SQLite 历史库** | 所有论文持久化，支持跨天回溯查询 |
| 🔁 **自动去重** | 同一论文跨源出现（arXiv + 期刊）自动合并 |
| 📊 **方向统计** | 每天各方向论文数量、平均评分一目了然 |
| ⚙️ **多种部署方式** | GitHub Actions 自动化（推荐）/ 本地 Python / Docker |

## 💪 优势

| 优势 | 说明 |
|------|------|
| 🌍 **全 RSS 覆盖** | 纯 RSS 无需爬虫，零法律风险，覆盖 arXiv / Nature / Science / APS / IEEE / ACM 等 |
| 🎯 **研究方向定制** | 写一个 `research_directions.md`，LLM 自动按你的兴趣打分 |
| 💰 **节省 Token** | LLM 缓存机制（`llm_cache.json`）：已分析论文跳过 API，节省 50-80% 费用 |
| 🤖 **可配置精读成本** | 只精读达到阈值的 arXiv 论文；普通候选分析依据摘要 |
| 🔒 **私人部署** | 论文数据不出你的 GitHub 仓库 / 服务器，隐私安全 |
| ♻️ **增量运行** | 每天只处理新论文，不重复分析已看过的 |
| 🔌 **模块化（可替换 LLM）** | 支持 OpenAI / DeepSeek / Azure / 本地 Ollama，切换只需改 `.env` |
| 🛠️ **零维护** | GitHub Actions 设置好后全自动运行，无需手动干预 |

---

## 🚀 快速开始

### 0. 基础配置（必做，无论哪种部署方式）

在 GitHub 上 fork 或 clone 本仓库：

```bash
git clone https://github.com/YizhengZhen/quantum-rss-radar.git && cd quantum-rss-radar
```

编辑以下两个文件：

| 文件 | 作用 | 说明 |
|------|------|------|
| `config/research_directions.md` | 写上你的研究方向，LLM 据此评分/分类 | `##` 为方向名，`-` 列表为关键词 |
| `config/rss_sources.yaml` | 添加/删除你想追踪的 RSS 源 | 扁平 per-feed 列表：`name`/`url`/`source`/`display_name`/`color`/`max_items`/`min_score`/`update_frequency` |

> 默认 `research_directions.md` 为作者的量子信息研究方向，`rss_sources.yaml` 已预置 arXiv × 4 + APS + Nature + Science 等源，按需修改即可。

### 方式一：GitHub Actions + 邮件推送（推荐）

1. **推送代码**到你自己的 GitHub 仓库

2. **设置 Secrets** — 仓库 **Settings → Secrets and variables → Actions** 添加以下变量：

   | Secret | 必需 | 说明 |
   |--------|------|------|
   | `LLM_API_KEY` | ✅ | OpenAI / DeepSeek API 密钥 |
   | `LLM_BASE_URL` | 可选 | API 端点，DeepSeek 默认 `https://api.deepseek.com` |
   | `LLM_MODEL` | 可选 | 模型名，DeepSeek 默认 `deepseek-chat` |
   | `MAX_PAPERS_PER_FEED` | 可选 | 每源最大论文数，默认 50 |
   | `MIN_RELEVANCE_SCORE` | 可选 | 最低评分，默认 5.0 |
   | `LLM_CACHE_ENABLED` | 可选 | 是否启用缓存，默认 true |
   | `DEEP_READ_ENABLED` | 可选 | 是否启用深度阅读，默认 true |
   | `EMAIL_ENABLED` | 可选 | `true` 启用邮件推送 |
   | `EMAIL_SENDER` | 可选 | 发件邮箱地址 |
   | `EMAIL_RECIPIENT` | 可选 | 收件邮箱地址 |
   | `EMAIL_SMTP_SERVER` | 可选 | SMTP 服务器，如 `smtp.gmail.com` |
   | `EMAIL_SMTP_PORT` | 可选 | SMTP 端口，默认 587 |
   | `EMAIL_SMTP_USERNAME` | 可选 | SMTP 用户名（通常是邮箱） |
   | `EMAIL_SMTP_PASSWORD` | 可选 | SMTP 密码或应用专用密码 |

   > 只需要设置 `LLM_API_KEY` 即可运行，其余按需添加。

3. **启用 GitHub Pages** — **Settings → Pages** → Source: "GitHub Actions"

4. 系统自动每日 06:00 UTC（北京时间 14:00）运行，部署到 `https://你的用户名.github.io/quantum-rss-radar/`

> 排查邮件请到 Actions 页手动运行 **Test Email — SMTP Only**：它会在运行摘要里列出缺失的 Secret、端口连通性和具体的 SMTP 错误。

### 方式二：仅 GitHub Pages（无邮件）

同上步骤，跳过所有 `EMAIL_*` Secrets 即可。

### 方式三：本地运行 / Docker

```bash
cp .env.example .env   # 填入 LLM_API_KEY
# Windows PowerShell：默认虚拟环境为 $HOME\.venvs\qrss
.\scripts\uv-qrss.ps1 sync
.\scripts\uv-qrss.ps1 run python -m src.orchestrator_jekyll --test
# 本地 dashboard/API：先构建 Jekyll，再启动
Set-Location jekyll_site; bundle exec jekyll build; Set-Location ..
& "$HOME\.venvs\qrss\Scripts\uvicorn.exe" src.api:app --host 127.0.0.1 --port 8000
```

在 Docker/服务器模式下，设置 `API_USERNAME`、`API_PASSWORD`，用
`docker compose up --build -d web` 启动 dashboard/API；由 Windows 任务计划程序或
Linux cron 定时执行 `docker compose --profile pipeline run --rm pipeline`；该命令会
采集新文章并重建与 web 容器共享的 dashboard。
服务器公网访问必须配置 TLS 反向代理。关闭邮件不影响采集、分析、反馈或精读。

**输出路径：**

| 内容 | 路径 |
|------|------|
| JSONL 全量数据 | `data/all/<source>/data_*.jsonl`（按源、按 run） |
| MD 报告（按评分排序） | `data/reports/report_*.md` |
| Jekyll 网站数据 | `jekyll_site/_data/papers.json` |
| SQLite 历史数据库 | `data/radar.db` |
| LLM 分析缓存 | `data/llm_cache.json` |

---

## 🧠 项目逻辑

Pipeline 流程、模块架构、数据模型、关键设计决策详见 **[DEVELOPMENT.md](DEVELOPMENT.md)**。

### 🔮 待实现

- 极高分论文 Note 格式自定义 — 深度阅读生成 Note 的模板配置

---

## 📄 License

MIT License，详见 [LICENSE](LICENSE)。

## 🙏 Credits

灵感来自 [dw-dengwei/daily-arXiv-ai-enhanced](https://github.com/dw-dengwei/daily-arXiv-ai-enhanced)。  
LLM 支持：DeepSeek / OpenAI。
