# Quantum RSS Radar — 本地开发 & 部署说明

> 本文档说明如何在本地运行、配置，以及如何通过 Docker 或 GitHub Actions 部署。

---

## 1. 快速开始

```bash
# 1. 克隆并安装依赖
git clone https://github.com/YizhengZhen/quantum-rss-radar.git
cd quantum-rss-radar

# Windows PowerShell：默认环境放在用户目录 C:\Users\<you>\.venvs\qrss
.\scripts\uv-qrss.ps1 sync
# Linux/macOS：先在当前 shell 中设置用户目录环境，此后 uv 命令沿用它
export UV_PROJECT_ENVIRONMENT="$HOME/.venvs/qrss"
uv sync

# 2. 配置环境变量
cp .env.example .env
# 编辑 .env，至少填入 LLM_API_KEY

# 3. 测试运行（10 篇论文快速验证）
# Windows PowerShell:
.\scripts\uv-qrss.ps1 run python -m src.orchestrator_jekyll --test
# Linux/macOS:
uv run python -m src.orchestrator_jekyll --test

# 4. 全量运行
.\scripts\uv-qrss.ps1 run python -m src.orchestrator_jekyll
# Linux/macOS: uv run python -m src.orchestrator_jekyll

# 5. 查看日志
Get-Content quantum_rss_radar_jekyll.log -Wait   # Windows PowerShell
# 或
tail -f quantum_rss_radar_jekyll.log              # Linux/macOS
```

### 本地推荐服务

```powershell
# PowerShell：安装依赖时会自动使用 $HOME\.venvs\qrss
.\scripts\uv-qrss.ps1 sync
.\scripts\uv-qrss.ps1 run python -m src.orchestrator_jekyll --format all
# 先构建 Jekyll 页面（需 Ruby + Bundler），再启动同源 API/网站
Set-Location jekyll_site
bundle install
bundle exec jekyll build
Set-Location ..
& "$HOME\.venvs\qrss\Scripts\uvicorn.exe" src.api:app --host 127.0.0.1 --port 8000
```

打开 `http://127.0.0.1:8000/`。本地服务仅监听回环地址；不需要配置邮件。`.env` 中设置 LLM API 和 `DEEP_READ_MIN_SCORE`（默认 8.0），精读仅针对 arXiv 全文。

---

## 2. 关键配置变量

所有配置通过 `.env` 或 GitHub Actions Secrets 传入：

```bash
# ===== 必需 =====
LLM_API_KEY="sk-..."              # OpenAI / DeepSeek API 密钥

# ===== LLM 可选（默认 DeepSeek）=====
LLM_PROVIDER="deepseek"           # openai | deepseek | azure | local
LLM_BASE_URL="https://api.deepseek.com"
LLM_MODEL="deepseek-chat"
# LLM_REASONING_EFFORT（可选，默认 low）：
#   deepseek-v4-flash 等推理模型会持续"思考"直到撞上 max_tokens，既拖慢每次调用，
#   又可能在长思维链时返回空正文（score=0 的根因之一）。
#   - "low"   ：限制思考，速度快且对"从摘要判相关性"这类简单任务足够（推荐）
#   - "high"  ：允许更深入思考（更慢，适合复杂任务）
#   - ""      ：不传该参数（用模型默认行为）
#   说明：本地写 .env；CI 无需在 Secrets 里额外配置——未设置时自动回退 "low"。
LLM_REASONING_EFFORT="low"
LLM_MAX_TOKENS=2500               # 可选：单次输出上限（思考+正文），默认 2500

# ===== 处理控制 =====
MAX_PAPERS_PER_FEED=50            # 每源最大论文数
MIN_RELEVANCE_SCORE=5.0           # 最低评分（低于此不推荐）
DEEP_READ_MIN_SCORE=8.0           # arXiv 全文精读门槛，独立于推荐分数
DATABASE_PATH=data/radar.db       # SQLite 论文与反馈数据库
LLM_CACHE_ENABLED=true            # 是否启用缓存

# ===== 邮件推送 =====
EMAIL_ENABLED=false
EMAIL_SMTP_SERVER="smtp.gmail.com"
EMAIL_SMTP_PORT=587
EMAIL_SMTP_USERNAME="your-email@gmail.com"
EMAIL_SMTP_PASSWORD="your-app-password"
EMAIL_SENDER="your-email@gmail.com"
EMAIL_RECIPIENT="your-email@gmail.com"

# ===== GitHub / 部署 =====
GITHUB_TOKEN="ghp_..."            # 用于 deploy_to_public_repo.py
PUBLIC_WEBSITE_URL="https://yizhengzhen.github.io/quantum-rss-radar/"

# ===== API / Docker / 服务器 =====
API_USERNAME=""                   # 本机 loopback API 可留空；Docker/服务器需配置
API_PASSWORD=""                   # 服务器外网访问必须使用 HTTPS/TLS
WEB_BIND="127.0.0.1"              # Compose 本机默认绑定回环地址
```

本机 API 默认仅监听 `127.0.0.1`。Docker/服务器使用 `API_USERNAME`、
`API_PASSWORD` 启用单用户登录；服务器外网访问必须经 TLS 反向代理，并对登录
请求设置限速。配置登录凭据后，整个 dashboard（不只是数据 API）都会要求登录；
登录页面由本服务提供。

---

## 3. 本地调试脚本

Windows PowerShell 使用 wrapper，确保 `uv` 不会在项目目录重新创建 `.venv`：

```powershell
.\scripts\uv-qrss.ps1 run python scripts/inspect_results.py
.\scripts\uv-qrss.ps1 run python scripts/rerun_analysis.py --sample 20
.\scripts\uv-qrss.ps1 run python scripts/rerun_analysis.py data/all/aps/data_2026-06-05_084953.jsonl --sample 50
.\scripts\uv-qrss.ps1 run python scripts/rerun_analysis.py --dry-run
```

Linux/macOS 使用以下命令：

```bash
export UV_PROJECT_ENVIRONMENT="$HOME/.venvs/qrss"
# 查看历史评分分布（按来源/期刊）
uv run python scripts/inspect_results.py

# A/B 对比：当前 research_directions.md vs 历史数据
uv run python scripts/rerun_analysis.py --sample 20

# 对指定 JSONL 文件运行分析
uv run python scripts/rerun_analysis.py data/all/aps/data_2026-06-05_084953.jsonl --sample 50

# 仅查看统计（不调用 LLM）
uv run python scripts/rerun_analysis.py --dry-run
```

---

## 4. Docker 部署

```bash
# 1. 复制 .env.example 为 .env，填入 LLM_API_KEY 和 API_USERNAME/API_PASSWORD
# 2. 启动网站/API
docker compose up --build -d web

# 定时抓取任务由宿主机 Windows Task Scheduler / Linux cron 触发：
docker compose --profile pipeline run --rm pipeline

# 方式 2：手动构建
docker build -t quantum-rss-radar .
docker run --env-file .env quantum-rss-radar
```

`docker-compose.yaml` 将 `data/` 与生成的 Jekyll 数据/页面挂载为持久化共享目录。Docker 模式必须为 API 设置 `API_USERNAME` 和 `API_PASSWORD`；服务器公网访问还必须经 TLS 反向代理。容器本身不内置定时器，按需在宿主机计划任务中运行 `docker compose --profile pipeline run --rm pipeline`；该命令会重跑 pipeline 并重建共享 dashboard。不要将 `.env`、SQLite 数据库或用户反馈提交到 Git。

---

## 5. GitHub Actions 自动化

`.github/workflows/daily-pipeline.yaml` 每日北京时间 14:00（UTC 06:00）自动执行完整 pipeline——在 arXiv 每日美国午夜刷新（约北京 12:00）之后运行，确保中国大陆当天即可抓到当天数据。

`.github/workflows/test.yaml` 会在代码 push、针对 `master` 的 PR 或手动触发时运行
Python 测试、前端语法检查和 Jekyll 构建。GitHub Pages 仍是只读静态发布；需要反馈
持久化时，请使用本地服务或带持久化 `data/` 的 Docker/服务器部署。

所需 Secrets（在 GitHub repo → Settings → Secrets → Actions 中配置）：

| Secret | 说明 |
|--------|------|
| `LLM_API_KEY` | LLM 服务商 API 密钥 |
| `EMAIL_SMTP_PASSWORD` | 邮件 App 密码 |
| `EMAIL_SENDER` / `EMAIL_RECIPIENT` | 发件人 / 收件人 |
| `GITHUB_TOKEN` | 自动创建（Actions 内置）|

**非必需 Secrets（不设置也能正常运行，代码有默认值）：** `LLM_BASE_URL`、`LLM_MODEL`、`EMAIL_ENABLED`、`EMAIL_SMTP_SERVER` / `PORT` / `USERNAME`、`ARCHIVE_DIR`、`QUARTER_WINDOW_DAYS`、`QUARTERLY_TOP_N`、`ARXIV_DOI_ENRICH`、`LLM_REASONING_EFFORT`。这些都在 `src/config_loader.py` 里用 `os.getenv("X") or 默认值` 处理——即使 secret 未设置（GitHub 展开为空字符串），也会回退到默认值。例如 `LLM_REASONING_EFFORT` 默认 `low`，只有想改成 `high` 或关闭时才需在 Secrets 里配置。

---

## 6. RSS 源配置

修改 `config/rss_sources.yaml` 添加/删除 RSS 源。每个 feed 独立声明全部字段（扁平结构）：

```yaml
feeds:
  - name: "arXiv Physics"
    url: "https://rss.arxiv.org/rss/quant-ph"
    source: "arxiv"              # PaperSource 枚举有效值
    display_name: "arXiv"        # 邮件/网站标签显示名
    color: "#B31B1B"             # 标签色块
    max_items: 10                 # 每次最多推荐几篇（-1 = 不限制）
    min_score: 7.0                # 最低推荐分数 0-10
    update_frequency: weekday     # daily | weekday | weekly | monthly | season

  - name: "Nature Physics"
    url: "https://www.nature.com/nphys.rss"
    source: "nature"
    display_name: "Nature Physics"
    color: "#009688"
    max_items: 5
    min_score: 7.5
    update_frequency: monthly
```

`update_frequency` 同时决定触发日期与邮件分组——相同频率的 feed 合并为一封邮件：

| 值 | 触发 | 邮件 |
|----|------|------|
| `daily` | 每天 | Daily Digest |
| `weekday` | 周一~周五 | Weekday Digest（例：arXiv 组） |
| `weekly` | 每周日 | Weekly Digest（例：PRL / npj 等期刊组） |
| `monthly` | 每月 1 号 | Monthly Digest（例：Nature / Science 组） |
| `season` | 季度首日 | Seasonal Digest |

`source` 必须是 `PaperSource` 枚举的有效值：
`arxiv` | `nature` | `science` | `aps` | `ieee` | `acm` | `springer` | `other`

---

## 7. Jekyll 网站本地预览

```bash
cd jekyll_site
bundle install
bundle exec jekyll serve
# 打开 http://localhost:4000
```

网站数据 `jekyll_site/_data/papers.json` 由 pipeline 自动生成。
