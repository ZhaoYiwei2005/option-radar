# Options Radar — 美股期权开盘候选与自动止损追踪系统

一个前后端分离、可持续云端运行的美股期权波段辅助与模拟追踪系统：

- **前端（GitHub Pages 静态暗色交易台）**：零构建 SPA（`frontend/`），电脑 / 手机随时访问，通过 HTTPS + Bearer Token 安全连接后端；**不硬编码任何密钥**。
- **后端（AWS EC2 + Docker + Caddy 自动 HTTPS）**：FastAPI + APScheduler（美东 `America/New_York` 自动感知夏冬令时）+ SQLite WAL（EBS 持久卷）+ 每日热备上传 AWS S3。
- **核心交易纪律**：
  - 模拟账户初始本金 **`$100,000`**，默认单笔风险预算 **`2%`（`$2,000`）**、组合总风险上限（Portfolio Heat）**`20%`**、单腿流动性上限 `5% OI`，**自动换算推荐组数（Contracts）**；
  - 多空双扫：自动筛选相对 `QQQ/SPY` 明显走强（**Call Debit Spread**）与走弱（**Put Debit Spread**）的高流动性标的，剔除 7 天内财报雷区；无达标机会时明确提示 **「今日空仓」**；
  - 人工拍板（**Execute / Skip**）+ **影子追踪（Shadow Pool）**：跳过单同样在后台按相同止损/止盈规则自动跟踪，在复盘统计页以双资金曲线检验人工过滤是否产生正 Alpha；
  - 5 级全自动出场风控：正股失效止损（`STOCK_STOP`）→ 期权硬止损 `-40%`（`OPTION_STOP`）→ 自动止盈 `60%` 最大盈利（`TAKE_PROFIT`）→ 临期保护 `DTE ≤ 14`（`DTE_STOP`）→ 时间止损 `≥ 10` 交易日（`TIME_STOP`）；
  - 内置脏报价防误杀机制（盘口缺失 bid/ask 时降级沿用最近有效估值并标注 stale，不误触发止损）。

> **安全边界声明**：本系统**不接入、不保存任何 Robinhood 账号密码或交易 API Key**，不自动执行实盘下单。所有交易均为模拟追踪 + 人工复核清单。

---

## 仓库结构

```text
.
├── .github/workflows/deploy-pages.yml   # 推送 main 分支自动部署 frontend/ 至 GitHub Pages
├── backend/
│   ├── pyproject.toml                   # Python 3.13 + uv 依赖定义
│   ├── Dockerfile                       # 单 worker Python 3.13 容器镜像
│   ├── docker-compose.yml               # FastAPI + Caddy (自动 Let's Encrypt HTTPS)
│   ├── Caddyfile                        # HTTPS 反向代理配置（读取 DOMAIN 环境变量）
│   ├── .env.example                     # 环境变量模板（切勿提交真实 .env）
│   ├── app/
│   │   ├── main.py / api.py / db.py / config.py / models.py
│   │   ├── providers/                   # MarketDataProvider 抽象 + yfinance + mock
│   │   └── engine/                      # market_calendar / sizer / scanner / tracker / scheduler
│   ├── deploy/
│   │   ├── ec2-setup.sh                 # Ubuntu 24.04 / Amazon Linux 2023 一键初始化
│   │   └── backup_db.sh                 # SQLite 在线 .backup 热备 + S3 上传脚本
│   └── tests/                           # 4 组完整单元与 API 闭环测试
└── frontend/
    ├── index.html                       # 暗色交易台 SPA（Tailwind CDN + Chart.js）
    ├── styles.css                       # 金融等宽数字 & 响应式暗色样式
    ├── api.js                           # HTTPS + Bearer Token 客户端（localStorage）
    └── app.js                           # 4 大 Tab、网页内通知中心、Robinhood 清单与推演面板
```

---

## 本地开发与快速体验

### 1. 启动后端（推荐先用 `mock` 模式体验完整闭环）

```bash
cd backend
uv sync --dev

# 运行全部自动化测试
uv run pytest -v

# 启动本地 API（示例 Token 仅用于本机测试）
RADAR_API_TOKEN=local-dev-token \
DATA_PROVIDER=mock \
ALLOWED_ORIGINS=http://127.0.0.1:5173,http://localhost:5173 \
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

如需切回 Yahoo Finance 免费真实行情（约 15 分钟延迟），可在启动时设置 `DATA_PROVIDER=yfinance`，或直接在网页「4. 设置与仿真」Tab 中一键切换。

### 2. 启动静态前端

另开一个终端窗口：

```bash
python3 -m http.server 5173 -d frontend
```

浏览器打开 `http://127.0.0.1:5173/`，在弹窗中填入：
- **API Base URL**：`http://127.0.0.1:8000`
- **Bearer Token**：`local-dev-token`

点击 **「测试连接」→「保存并连接」** 即可进入暗色交易台。

---

## 生产部署指南：AWS EC2 (HTTPS) + GitHub Pages

> **重要提醒（Mixed Content 限制）**：GitHub Pages 强制走 `https://`，浏览器会拦截向 `http://<ec2-ip>:8000` 发出的请求。因此 AWS 后端必须配置域名并通过内置 **Caddy** 自动签发 Let's Encrypt HTTPS 证书。

### 第一步：准备域名并指向 AWS EC2 Elastic IP

- **方式 A（自有域名）**：在 DNS 服务商添加 `A` 记录，如 `radar-api.yourdomain.com -> <EC2 Elastic IP>`。
- **方式 B（免费二级域名 DuckDNS）**：
  1. 前往 [duckdns.org](https://www.duckdns.org/) 创建免费域名，例如 `my-options-radar.duckdns.org`；
  2. 将其 IPv4 指向你的 AWS EC2 公网 Elastic IP。

### 第二步：启动 AWS EC2 并配置安全组

1. 创建一台轻量实例：**`t4g.micro`（ARM64）或 `t3.micro`（x86_64）**，挂载 10–20 GB EBS 卷，系统选择 **Ubuntu 24.04 LTS** 或 **Amazon Linux 2023**，并绑定 **Elastic IP**。
2. 配置 **Security Group（安全组）入站规则**：
   - `TCP 22`（SSH，建议仅限你自己的公网 IP）
   - `TCP 80`（HTTP，Let's Encrypt 自动签发 TLS 证书所需）
   - `TCP 443`（HTTPS，Caddy 加密入口）
   - **切勿对外暴露 `TCP 8000`！**
3. SSH 登录 EC2，初始化 Docker 环境并启动后端：

```bash
# 克隆仓库
git clone https://github.com/<your-username>/<your-repo>.git /opt/options-radar
cd /opt/options-radar

# 一键安装 Docker + Compose 插件 + sqlite3 + awscli
bash backend/deploy/ec2-setup.sh

# 重新 SSH 登录使 docker 用户组生效后：
cd /opt/options-radar/backend
cp .env.example .env

# 生成高强度 64 位十六进制 Bearer Token
openssl rand -hex 32
```

编辑 `backend/.env`：

```dotenv
RADAR_API_TOKEN=<上面生成的随机 Token>
DOMAIN=my-options-radar.duckdns.org
ALLOWED_ORIGINS=https://<your-github-username>.github.io
DATA_PROVIDER=yfinance
ENABLE_SCHEDULER=true
DB_PATH=/data/options_radar.db
S3_BACKUP_BUCKET=your-private-backup-bucket
LOG_LEVEL=INFO
```

启动单 worker FastAPI + Caddy HTTPS 服务：

```bash
docker compose up -d --build
docker compose logs -f caddy api
```

验证 HTTPS 证书与健康检查：

```bash
curl -fsS https://my-options-radar.duckdns.org/health
```

### 第三步：配置每日 SQLite 热备到 AWS S3（推荐）

给 EC2 绑定具有 `s3:PutObject` 权限的 IAM Role（指向你的私有 `S3_BACKUP_BUCKET`），再添加 `crontab -e`（美东盘后每日备份）：

```cron
15 21 * * 1-5 /opt/options-radar/backend/deploy/backup_db.sh >> /var/log/options-radar-backup.log 2>&1
```

该脚本调用 SQLite 在线 `.backup` 接口（绝不直接 `cp` 正在写入的 WAL 文件），压缩后上传 S3 并自动清理超过 30 天的本地备份。

### 第四步：启用 GitHub Pages 自动发布前端

1. 将本仓库推送到 GitHub（`main` 分支）。
2. 进入 GitHub 仓库 **Settings → Pages → Build and deployment → Source**，选择 **GitHub Actions**。
3. 之后每次推送到 `main` 且修改了 `frontend/**`（或手动点击 Actions → **Deploy Frontend to GitHub Pages** → **Run workflow**），都会自动构建并发布到：
   `https://<your-github-username>.github.io/<your-repo>/`
4. 首次打开该网址，在右上角 **「连接设置」** 中填入：
   - **API Base URL**：`https://my-options-radar.duckdns.org`
   - **Bearer Token**：你在 EC2 `.env` 中设置的 `RADAR_API_TOKEN`
5. 保存后即可随时在手机或电脑上安全使用（凭据仅存储在当前浏览器 `localStorage` 中）。

---

## 扩展实时期权数据源

所有市场数据访问均通过 `backend/app/providers/base.py` 中的 `MarketDataProvider` 抽象接口解耦：
- 默认内置 `YFinanceMarketDataProvider`（免费、零 API Key、约 15 分钟期权延迟）与 `MockMarketDataProvider`（支持步进交易日与涨跌冲击仿真）；
- 后续如需毫秒级 NBBO 报价，只需新增 `tradier_provider.py` / `alpaca_provider.py` / `polygon_provider.py` 实现 `get_stock_quote`、`get_expirations`、`get_option_chain` 三个方法即可无缝切换。
