# 电商 Agent 智能客服系统

围绕「**用户咨询 → 意图识别 → 知识检索 / 工具调用 → 结果返回 → 人工兜底**」闭环构建的智能客服系统。
把 LLM、RAG、Function Calling 与业务系统（订单 / 物流 / 退款）、工单系统串联起来，7×24 小时在线服务，并通过高质量对话持续沉淀知识，越用越智能。

```
用户端(Web / 小程序 / 电话)  →  消息调度(意图识别·路由)  →  知识库(FAQ·产品·历史对话) / 工具(检索·计算·业务API)
                                                              │
                                                              └─→ 超出能力范围 → 工单(创建→流转→跟踪→关闭) → 人工客服
```

---

## 1. 技术栈

| 层 | 技术 |
|---|---|
| 后端 | Python 3.10+ · FastAPI · Uvicorn（自带 Swagger） |
| Agent 编排 | LangGraph 状态图（意图 → 路由 → 检索 / 工具 → 回答 / 兜底） |
| 大模型 | 任意 OpenAI 兼容接口，当前用百炼 qwen4-max；`.env` 可切 |
| 向量库 | Chroma（本地持久化，三个独立 collection） |
| Embedding | OpenAI 兼容接口（qwen3.7-text-embedding）/ 本地 sentence-transformers / 离线哈希（Mock） |
| 数据库 | SQLAlchemy 2.0，默认 SQLite，可切 MySQL 8（附完整 DDL） |
| 前端 | 原生 HTML/CSS/JS（无构建，iOS 26 液态玻璃）：客户页 + 客服工作台，均由 FastAPI 托管 |
| 测试 | pytest（284 个用例） |

**离线可运行**：`LLM_MODE=mock` 时不调用任何外部模型，用规则分类 + 哈希向量 + 模板回答即可跑通全部链路（接口、RAG、工具、工单、前端、测试）。

---

## 2. 快速开始

### 2.1 安装

```bash
cd ecom-cs-agent
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt          # 或 pip install -r requirements-lock.txt 精确复现
```

### 2.2 配置

```bash
cp .env.example .env
```

.env` 关键项（当前已配置为阿里云百炼在线模式）：

```ini
LLM_MODE=online                   # online=真实模型 / mock=离线模式（无需密钥）
API_KEY=sk-xxxx
BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
MODEL=qwen4-max                   # 百炼当前旗舰；qwen-plus / qwen3.5-flash 更便宜
EMBEDDING_MODEL=qwen3.7-text-embedding
RERANKER=dashscope                # rrf | llm | dashscope（百炼原生 qwen3.7-text-rerank，最准）
RAG_SCORE_THRESHOLD=0.45          # 配合 qwen3.7-text-embedding
DATABASE_URL=sqlite:///./data/app.db
```

> `.env` 已包含你的真实密钥，该文件在 `.gitignore` 中，不会被提交。

### 2.3 初始化数据库与预置知识

```bash
python -m app.db.init_db              # 建表 + Mock 数据（服务启动时也会自动执行）
python scripts/init_knowledge.py      # 预置 FAQ / 优惠规则 / 产品资料入库（幂等）
python scripts/seed_config.py --force --sync   # 配置中心演示数据（跨境口径）+ 同步知识库
```

> `seed_config.py` 的数据在 `app/db/seed_data.py`（商品 13 / 活动 8 / FAQ 23 / 跟单 7 / 问答流 6），
> 启动时按业务键补缺、不覆盖；`--force` 才以数据文件为准覆盖已有行，`--sync` 顺手同步商品 / 活动 / FAQ，
> `--drop-legacy` 下线 `scripts/seed_knowledge` 那三份国内口径旧知识（详见 6.1）。

> 建表有两条路，别混用：**开发/演示（SQLite）**由 `init_db()` 用 `create_all` 建，并顺手 `alembic stamp head` 对齐版本；**生产（MySQL 等）**一律 `alembic upgrade head`，见 2.6。

### 2.4 启动

> **客户页**：<http://127.0.0.1:8000/app/>　**客服工作台**：<http://127.0.0.1:8000/app/agent.html>
> 均为原生 HTML/CSS/JS，由后端直接托管，**不需要额外的前端进程**。

**Windows 一键启动**：双击 `start.bat`。它会自动创建虚拟环境、安装依赖、检查端口、初始化数据库与知识库，然后启动后端并自动打开两个页面。双击 `stop.bat` 一键关闭。

```bat
start.bat              :: 正常启动并打开两个页面
start.bat nobrowser    :: 只启动服务，不打开浏览器
start.bat dev          :: 带 --reload 启动（改 .py 自动重启，调试时用）
```

> `start.bat` / `stop.bat` 必须保持 **CRLF 行尾、纯 ASCII**。cmd.exe 按 CR 切分批处理，纯 LF 的文件会被解析器切成碎片，表现为 `'s' 不是内部或外部命令`、`'---...'` 被截断、`%VENV_PY%` 展开为空导致 pip 报错。`.gitattributes` 已锁定 `*.bat text eol=crlf`，用编辑器改这些文件时也别存成 LF。

**手动启动**：

```bash
# 后端（Swagger 文档：http://127.0.0.1:8000/docs）
uvicorn app.main:app --reload --port 8000

# 客户页与工作台已由后端托管，无需再启动其他进程
```

### 2.5 测试与检索评估

```bash
pytest tests/ -v

# 检索闸门基线（21 条正例 + 10 条负例）：改 RAG 阈值 / is_reliable 前后各跑一次
python scripts/eval_retrieval.py           # 隔离库 + mock 向量，可复现、不花钱
python scripts/eval_retrieval.py --live    # 用 .env 的库与真实 embedding（只读，不同步知识库）

# 端到端验收（要先起服务）：成功路径 52 项断言，任一失败退出码非 0，适合发版前跑一遍
python scripts/e2e_smoke.py                 # 客户页 / 工作台 / 监控面板全跑
python scripts/e2e_smoke.py --only customer --shots   # 只跑一组，截图到 data/shots/
python scripts/probe_layout.py --page metrics --width 320   # 打印关键容器的盒模型，查窄屏溢出
```

`e2e_smoke.py` 走真实浏览器（Playwright）：匿名提问 → 登录 → 命中知识库的问句（回答带来源条与反馈按钮）→ 历史会话 → 320 宽抽屉能开能关 → 输入区面板四入口逐个点开、相册上传、**带图发送后气泡显示图片、刷新回显、转人工建单** → 登录过期回填重发 → 工作台登录、工单列表、**回放里显示客户发的图片** → 监控面板出图且 320 / 390 宽无横向溢出；同时把 console 里的 CSP 违规和 `pageerror` 计为失败（匿名状态下 `/auth/me` 的 401 不算）。真实模型回答有随机性，所以断言只看「有没有回答、结构对不对」，不比对文案。

### 2.6 数据库迁移与冷数据归档

```bash
# 表结构演进（改完 app/db/models.py 后）
alembic revision --autogenerate -m "加字段"   # 生成迁移，人工复核一遍再提交
alembic upgrade head                         # 升级；库地址取自 .env 的 DATABASE_URL
alembic downgrade -1                         # 回滚一步

# 冷数据归档（message / intent_log / tool_call_log）
python -m app.jobs.archive --dry-run          # 只统计，不动数据
python -m app.jobs.archive --days 90          # 导出 data/archive/<日期>/*.jsonl.gz 后从热表删除
```

归档规则：只处理"保留期（默认 90 天）内没有任何新消息、且没有未关闭工单"的会话——工单没关说明客服还要回放对话。运行中的服务启动 60 秒后自动跑一次，之后每 24 小时一次（`ARCHIVE_ENABLED=false` 可关掉）。`tests/test_migrations.py` 会校验「迁移产物 == 模型定义」，模型改了忘写迁移时测试直接红；顺带守住「回填 `trace_id` 不能把历史正常回答标成故障」（`0007`）。

### 2.7 指标与巡检

```bash
curl http://127.0.0.1:8000/metrics     # Prometheus 文本格式（进程内计数 + 现场统计）
python -m app.jobs.alerts              # 手工跑一次巡检，JSON 输出命中的告警
```

`/metrics` 分两类：**进程内计数**（HTTP 请求量/耗时、各 route 的回答量与故障数、检索命中与空召回、模型调用失败）与**抓取时现查的瞬时值**（待处理工单、近 24h 活跃会话、近 1 小时故障回答）。后者每次写操作都维护既容易漏改又拖慢主链路，抓取是低频动作，现场查一次更准。

**可视化**：<http://127.0.0.1:8000/app/metrics.html>（工作台顶栏「监控」，窄屏入口隐藏、直接开 URL）。原生 JS 解析 `/metrics` 文本：请求量 / QPS / 延迟 / 故障回答 / 空召回率 / 工单积压 / 活跃会话 / 模型错误八张卡片，QPS 与故障率折线（进程内计数是单调递增的，面板每 5 秒采样一次、保留最近 60 个点即 5 分钟，折线由相邻采样点的增量算出），接口延迟、状态码、回答 route 分布，以及当前命中的告警与原始指标。页面不可见时停止轮询，回前台补一次；配了 `METRICS_TOKEN` 时在页面里填一次，存在 `sessionStorage`。

访问门槛：配了 `METRICS_TOKEN` 就必须带 `X-Metrics-Token` 头；留空则只允许本机抓取——这些是经营数据，不对公网裸奔。

巡检每 5 分钟看三个指标，超阈值打 WARN 并置 `alert_active{alert="..."}`：近 1 小时故障回答数、待处理工单积压、空召回率（样本不足 20 条不判定，否则启动后前几条问句就能刷出一个"50% 空召回"）。**只报警不自动处置**：进程内自愈（自动降级/重启）会把局部故障放大成全局故障，处置交给部署层。

### 2.8 并发压测

```bash
python scripts/load_test.py --concurrency 16 --rounds 5        # 写库：会话 + 消息 + 工单（隔离库，不碰业务数据）
python scripts/load_test.py --target http --concurrency 4 --rounds 2   # /chat 并发（要起服务，走真实模型）
```

输出 p50 / p95 / p99 / 最大耗时、错误率，以及 `503` 和 `database is locked` 的次数；`--json` 另出一行摘要给 CI。写库目标默认落在 `data/loadtest` 隔离库，跑完即删（`--keep` 保留）；`--no-isolated` 才会写当前库。SQLite 下并发写的尾延迟来自 `busy_timeout` 排队，**没有锁错误但 p99 抬高是正常的**，要压平只能换 MySQL（见第 9 节）。回归层面 `tests/test_concurrency.py` 固化四件事：并发写不抛锁错且数量一条不少、工单号不撞、按会话过滤不串号、连接池上限 ≥ `CHAT_WORKERS × 2`。

### 2.9 Docker 本地开发

```bash
cp .env.example .env          # 首次；已有 .env 直接沿用
docker compose up --build     # 构建 + 启动，改 app/ web/ 下的文件自动重载
docker compose logs -f app    # 跟日志（首次启动会建表、建向量库目录，等 5–15s）
docker compose exec app pytest -q          # 容器内跑全量测试
docker compose exec app python scripts/init_knowledge.py   # 预置知识入库
docker compose down           # 停止；data/ 在宿主机上，数据库与向量不丢
```

页面：客户页 <http://127.0.0.1:8000/app/>、工作台 <http://127.0.0.1:8000/app/agent.html>、Swagger <http://127.0.0.1:8000/docs>。

镜像设计要点（改 Dockerfile 前先看这里，别把这些优化改回去）：

| 做法 | 为什么 |
|---|---|
| 双阶段 + `--prefix=/install` | runtime 只带 `site-packages` 与业务代码，pip、gcc、构建缓存一概不进镜像 |
| 不装 `build-essential` | chromadb / onnxruntime / numpy / cryptography / Pillow 都有 manylinux wheel，装编译器只多 200MB 且拖慢构建 |
| 依赖层在 `COPY` 代码之前 | 只改 `.py` 时依赖层直接命中缓存，重建只需几秒 |
| `--mount=type=cache` 挂 pip 缓存 | 重复构建不重新下载 wheel；缓存不落进镜像层 |
| 健康检查用 `python -c urllib` | slim 没有 curl，为 `/health` 装一个 curl 等于白送攻击面 |
| 非 root（uid 10001）+ `cap_drop: ALL` | 容器逃逸后的权限面收敛 |
| 单 worker | 指标 / 限流计数 / ASR 日配额 / 对话线程池都是**进程内**状态，多 worker 会让 `/metrics` 只统计到一部分请求、限流额度被放大 N 倍。并发靠 `.env` 里的 `CHAT_WORKERS` |
| 不开 `--proxy-headers` | uvicorn 无条件采信 `X-Forwarded-For` 时，客户端自带一个头就能伪造来源 IP 绕开限流（`TRUSTED_PROXIES` 白名单随之失效）。放 nginx 后面时在那一层配 |

Linux 宿主机注意：容器以 uid 10001 运行，直接挂载 `./data` 可能不可写（`unable to open database file`）。用 `DOCKER_UID=$(id -u) DOCKER_GID=$(id -g) docker compose up` 或 `sudo chown -R 10001:10001 data`。Windows / macOS 的 Docker Desktop 无此问题。

只跑镜像（不带源码挂载、不带 reload）：

```bash
docker build -t ecom-cs-agent:latest .
docker run --rm -p 8000:8000 --env-file .env -v "$PWD/data:/app/data" --init ecom-cs-agent:latest
```

> **用 `docker compose exec` 改过知识库/向量之后，必须重启 app 容器**。
> Chroma 的 PersistentClient 在进程内缓存了 segment 元数据：另起一个进程删向量（`seed_config.py --drop-legacy`、`init_knowledge.py` 重灌等）之后，正在跑的服务进程再检索会抛异常，SSE 表现为 `route=rag` 之后直接 `INTERNAL_ERROR`，而单独调 `retrieve()` 又是好的——很容易误判成模型故障。重启一次即恢复：
> `docker compose -f docker-compose.prod.yml restart app`。日常在「配置中心」里改知识（走 API、同一进程）没有这个问题。

> `docker-compose.yml` 里 `env_file` 用了 `required: false`（Compose ≥ 2.24）。老版本 Compose 会报 `Additional property required is not allowed`，删掉这两行、改成 `env_file: [.env]` 即可。
> Dockerfile / compose / `.dockerignore` 在 `.gitattributes` 里锁了 **LF** —— 本机 `core.autocrlf=true`，CRLF 的 Dockerfile 会让 `RUN` 报 `/bin/sh: Syntax error`。

### 2.10 CI/CD（GitHub Actions）

| 工作流 | 触发 | 做什么 |
|---|---|---|
| `.github/workflows/ci.yml` | PR、以及被 deploy 复用 | 装依赖 → 校验 `.bat` 仍是 ASCII+CRLF → `pytest -q` |
| `.github/workflows/deploy.yml` | push 到 `main`、手动触发 | 复用 ci.yml 跑测试 → 构建镜像推 GHCR → scp 编排文件 → SSH `docker compose pull && up -d` → 健康检查 |

两个工作流共用一份测试定义：`deploy.yml` 用 `workflow_call` 调 `ci.yml`，所以**测试不通过就不会有镜像、更不会部署**；`ci.yml` 自己不监听 push，同一次推送不会把测试跑两遍。镜像打两个标签：`sha-<40 位 commit>`（部署用，可精确回滚）和 `latest`。

**需要在 GitHub 里配置的密钥**（Settings → Secrets and variables → Actions）：

| 名称 | 类型 | 必需 | 说明 |
|---|---|---|---|
| `SERVER_HOST` | Secret | ✅ | 服务器 IP 或域名 |
| `SERVER_USER` | Secret | ✅ | SSH 用户（建议专用部署账号，不要用 root） |
| `SERVER_SSH_KEY` | Secret | ✅ | 部署私钥**全文**（含 `-----BEGIN...` 两行）。公钥放服务器 `~/.ssh/authorized_keys` |
| `SERVER_PORT` | Secret | ⬜ | SSH 端口，默认 22 |
| `SERVER_KNOWN_HOSTS` | Secret | ⬜ | 服务器主机公钥（`ssh-keyscan -H <host>` 的输出）。不配则退化为运行时 keyscan，首连挡不住 MITM |
| `GHCR_PAT` | Secret | ⬜ | 仅当 GHCR 包保持 private 时需要（classic PAT，勾 `read:packages`）。包设为 public 则完全不用配 |
| `DEPLOY_PATH` | **Variable** | ⬜ | 服务器上的部署目录，默认 `/opt/ecom-cs-agent`（非敏感，放 Variables 而不是 Secrets） |

> 不需要配 `GITHUB_TOKEN`：它由 Actions 自动注入，推 GHCR 用的是它（`permissions: packages: write`），不用 Docker Hub 账号。

**一次性服务器准备**：

```bash
# 1. 生成专用部署密钥（本地执行，不要设密码短语）
ssh-keygen -t ed25519 -C "gha-ecom-cs" -f ~/.ssh/gha_ecom_cs -N ""
#    私钥全文 → GitHub Secret SERVER_SSH_KEY
#    公钥追加到服务器 ~/.ssh/authorized_keys

# 2. 服务器上准备目录与 .env（.env 不进仓库，也不由 CI 覆盖）
sudo mkdir -p /opt/ecom-cs-agent && sudo chown $USER /opt/ecom-cs-agent
#    把本地 .env 传上去后按需改：APP_PORT=8000、APP_TZ=Asia/Shanghai、COOKIE_SECURE=true（上了 HTTPS）、DEMO_MODE=false

# 3. GHCR 包可见性（首次构建后：GitHub → Packages → ecom-cs-agent → Settings）
#    选 public 则服务器可匿名 pull；保持 private 则配 GHCR_PAT 由流程自动 docker login
```

**端口与反向代理**：`docker-compose.prod.yml` 默认只绑 `127.0.0.1:8000`，终端用户通过 Caddy / nginx 进来：

```caddy
cs.example.com {
    # /chat 必须关缓冲，否则整段回答攒到最后一次性吐出
    handle /chat* {
        reverse_proxy 127.0.0.1:8000 {
            header_up X-Forwarded-For {remote_host}
            header_up X-Forwarded-Proto {scheme}
            flush_interval -1
        }
    }
    handle {
        encode gzip                     # 静态资源压一下；/chat 走上面那条，不压缩
        reverse_proxy 127.0.0.1:8000 {
            header_up X-Forwarded-For {remote_host}
            header_up X-Forwarded-Proto {scheme}
            flush_interval -1
        }
    }
}
```

> 两个细节：**`/chat*` 单独拎出来不压缩**——gzip 会在中间缓冲，出问题时很难分辨是模型慢还是压缩攒包；
> **要配 `TRUSTED_PROXIES`**（容器化部署填 docker 网关，如 `172.18.0.1`），否则应用不采信 `X-Forwarded-For`，
> 所有访客共用 Caddy 的 127.0.0.1 一个限流窗口，等于限流与人手 IP 统计全失效。
> nginx 对应写法是 `proxy_buffering off;`；直连（不用反代）时在服务器 `.env` 里加 `BIND_ADDR=0.0.0.0` 并自己确认防火墙。

安全优先的变体：`.env` 里置 `COOKIE_SECURE=true`（cookie 带 `Secure`，应用同时会发 HSTS），此时**明文入口不要再反代**，改成直接跳走，否则会出现「http 登录提示成功、cookie 被浏览器丢弃」的假故障：

```caddy
http://cs.example.com {
	redir https://cs.example.com{uri} 307
}
```

> 状态码四选一，差别只在「浏览器缓存多久」和「POST 能不能过」：
> **`307`（临时 + 保留方法）** —— 推荐。浏览器不长期缓存，将来恢复明文入口不用让用户清缓存；且保留请求方法与 body，脚本客户端在 http 下 `POST /chat` 跟随后仍是 POST。
> `302`（临时）同样不缓存，但会把 POST **降级成 GET**（跟随后 405）。
> `301` / `308`（永久）会被浏览器长期缓存，回退成本高；其中 308 保留方法、301 不保留。
> 前端在 HTTPS 页面里发相对路径请求，四种都没有差别。

**回滚**：镜像按 commit 打了标签，服务器上换标签即可，无需重新构建：

```bash
cd /opt/ecom-cs-agent
IMAGE_TAG=sha-<上一个 commit> docker compose -f docker-compose.prod.yml up -d
```

---

## 3. 演示账号

| 角色 | 账号 | 密码 |
|---|---|---|
| 普通用户 | alice | 123456 |
| 普通用户 | bob | 123456 |
| 人工客服 | agent01 | agent123 |
| 人工客服 | agent02 | agent123 |

Mock 订单（属于 alice）：`SO20261101001`（已发货）、`SO20261101002`（已签收）、`SO20261102004`（待发货）、`SO20241026005`（已完成）；
属于 bob：`SO20261102003`（用 alice 查询会被拒绝，用于验证身份校验）。

订单与物流都是**跨境口径**，和知识库里的政策（$99 免国际运费、DDP / de minimis $800、美国 / 德国仓 + 深圳直发）一致：

| 订单 | 发货仓 | 承运商 | 单号 | 状态 |
|---|---|---|---|---|
| `SO20261101001` | 深圳直发 | 云途物流 | `YT2612345678901` | 出口清关完成，等待国际航班 |
| `SO20261101002` | 美国仓 | FedEx | `789123456789` | 已签收 |
| `SO20261102004` | 德国仓 | DHL Express | `4812345678` | 已揽收 |

收货方在美国 / 德国（`+1`、`+49` 号码，海外街道地址），正好用来验证脱敏：
手机号回 `+1 **** 0132`，地址只留城市与国家，门牌与邮编一律 `***`。

> 令牌有效期由 `TOKEN_TTL_HOURS` 控制（默认 72 小时），采用**滑动续期**：剩余不足 1/3 时，任意一次请求都会自动换发满期令牌，持续使用不会被硬踢下线；闲置超过阈值才需要重新登录。

---

## 4. 体验路径

1. 打开用户端 `http://127.0.0.1:8000/app/`：这是面向消费者的咨询页（整屏对话、页面不滚动）。左侧「登录」里用 alice / 123456 登录；不登录也能问商品 / 政策，查订单时会提示先登录。
2. 试以下问题（也可点首屏的常用问题）：
   - 「加湿器的水箱容量是多少」→ 走 RAG 作答
   - 「帮我查一下订单 SO20261101001」→ 调用 `get_order`，手机号 / 地址自动脱敏
   - 「SO20261101001 快递到哪了」→ 调用 `get_logistics`，返回轨迹
   - 「订单 SO20261101002 退款进度」→ 调用 `get_refund_progress`
   - 「我要转人工客服」→ 自动创建工单，对话里出现工单卡片，顶栏提示「人工客服处理中」
   - 「你好」→ 闲聊直达，不会建单
   - 「我想哭」「今天好累啊」→ 识别为情绪表达，先共情再递回业务话头，不建单也不回「没太理解」
   - 「请帮我写一首关于火星探测器的十四行诗」→ 先澄清一轮，继续追问才升级人工
   - 「你们什么破东西！！我要投诉！！」→ 情绪激烈，建高优先级工单
3. 打开客服工作台 `http://127.0.0.1:8000/app/agent.html`，用 agent01 / agent123 登录（「知识库」弹窗可上传文档，客服侧维护知识）。
4. 工作台「待分配」里点工单卡片 → 中间回放对话 → 直接输入回复回车发送（用户端 6 秒内自动收到绿色客服气泡，顶栏与卡片状态同步）→「提交处理结果」→ 用户端点聊天里的工单卡片（或左栏「我的工单」）打开详情弹层，看到流转记录与处理结果，点「问题已解决 / 还没解决」→ 工单关闭。
5. 每条 AI 回答下方有 👍 / 👎（`POST /feedback`）：只记录满意度供复盘，不会再自动写进知识库（防投毒）；高分问答需客服在工作台审核后入库。
6. 长会话只渲染最近 80 条，顶部「查看更早的消息」按需展开；本地窗口吃满后自动向服务端翻页（`before_id`），展开时视口位置保持不动。
7. 知识类回答下方有一个「参考来源 N 条」的折叠标签（正文里的 `[1][2]` 与之一一对应），点开可看到用了哪几篇资料；刷新或换设备重开会话后仍在。
8. 左栏「我的工单」直接列最近 5 条，再多会多出一个「查看全部 N 条 ›」，点开是完整列表（按 `limit/offset` 分页加载），点条目进详情。
9. 服务端真出故障时，回答气泡下面会带一行「追踪号 xxxx」（可一键复制）：异常原文不出客户端，用户把这串编号给客服就能在日志里定位这一次失败。正常回答默认不显示这行，但点一下👎就会出现（同样可复制）；刷新、换设备重开会话后，追踪号与👎状态都还在。
10. 登录后左栏出现「历史会话」：列最近 3 个，底部「全部 N 个会话 ›」打开完整列表（`GET /sessions`，按最后一条消息倒序、分页加载），点任一条直接切过去。未登录时页面会把当前会话 id 存在本地，**直接把标签页关掉再打开，对话还在**（不再等于新开一轮）。

> 前端视觉为 iOS 26 Liquid Glass 风格，样式集中在 `web/app.css`（客户页）与 `web/agent.css`（工作台），改完刷新页面即可生效。
> 客户页不暴露内部工具与调试信息：意图判定、工具调用参数、决策轨迹、文档上传都不会出现在消费者面前。知识来源只以「参考来源」标签给出**文档标题与集合名**（`message.sources`，不含检索到的切片正文），知识库维护在工作台。

---

## 5. 目录结构

```
ecom-cs-agent/
├── app/
│   ├── main.py                 FastAPI 入口
│   ├── core/                   配置 / 日志(trace_id) / 脱敏 / 认证 / 异常 / LLM 适配
│   ├── channels/               【第1层】Web / 小程序 / 电话(ASR Mock) → 统一消息
│   ├── dispatcher/             【第2层】会话管理、SSE 调度、意图日志
│   ├── agent/                  LangGraph 状态图 + 节点(问答流/意图/路由/RAG/工具/回答/兜底) + 提示词
│   ├── knowledge/              【第3层】解析 / 切分 / Chroma / 检索 / RRF 重排 / 沉淀
│   ├── tools/                  【第4层】BaseTool(校验·超时·重试·日志) + 9 个工具 + 注册表
│   ├── services/               业务系统抽象 + Mock 实现 + 工厂（接真实 API 的切换点）
│   ├── ticket/                 【第5层】状态机 + 工单服务
│   ├── api/                    REST：chat / session / knowledge / ticket / feedback / auth / channel / cfg
│   ├── jobs/                   离线任务（冷数据归档 / 智能跟单 followup + 四道防重复闸门 followup_guard）
│   └── db/                     ORM 模型、引擎、初始化、Alembic stamp
├── web/                        原生前端：客户页(index.html/app.js/app.css)
│                               工作台(agent.html/agent.js/agent.css) + 配置中心(config.js)
│                               监控面板(metrics.html/metrics.js/metrics.css)
├── sql/                        MySQL 建表与 Mock 数据
├── scripts/                    预置知识入库（init_knowledge）+ 配置数据灌入（seed_config）
│                               + 检索闸门评估（eval_retrieval + eval_cases.json）
│                               + 端到端验收（e2e_smoke）+ 布局探针 / 截图（probe_layout / shot_chat）
│                               + 并发压测（load_test）+ 知识文件
├── migrations/                 Alembic 迁移脚本（0001 初始表结构 / 0002 配置中心 / 0003 店铺信息）
├── tests/                      284 个 pytest 用例
├── docs/技术方案说明.md
├── start.bat / stop.bat         Windows 一键启动 / 一键关闭
├── alembic.ini                 Alembic 配置（库地址从 .env 取）
├── .env.example / requirements.txt / requirements-lock.txt
└── README.md
```

---

## 6. Agent 主流程

```
context(脱敏) → intent(LLM JSON / 规则回退) → router
   router 判定是否兜底（6 类条件） ──是──→ fallback：摘要 → 创建工单 → 兜底话术
        │否
   ┌────┴──────────────────┐
 rag                      tools (ReAct 循环，最多 MAX_TOOL_LOOPS 轮)
 FAQ+产品 / 历史            订单·物流·退款·计算·检索
   │                        │
   ├ 检索不可靠 → fallback   └→ answer（流式）
   └→ answer（流式，带来源编号）

> 所有回答路径最终都是「逐段出现」：模型流的直接转发 token（知识库与 ReAct 循环都是真流式）；
> 问答流 / 离线模板 / 闲聊兜底这些定稿文案由调度层切片补间（0.9 秒内播完）。
> ReAct 循环里模型先说一句「我先帮您查一下」再调工具，这句话由首包闸门拦下，不进正文。
```

**人工兜底的触发条件**（`app/agent/nodes/router.py::decide_human`）：用户要求转人工 / 售后投诉 / 情绪 angry / 高风险关键词（投诉·起诉·赔偿·曝光…）/ 连续 `MAX_UNRESOLVED_ROUNDS` 轮未解决（含连续检索无结果）。低置信度与检索无结果**先澄清**，连续多轮仍无解才建单。

**兜底话术按「为什么转人工」分层**（`FALLBACK_REPLY_*`）：情绪激烈 / 主动转人工 / 售后投诉 / 检索无结果 / 连续多轮未解决 / 超出能力范围，六种场景六套话，统一结构是「先接住 → 说明已经做了什么 → 接下来谁接手」，并明确告诉客户「刚才的对话客服能看到，不用再重复描述」。

**工具清单**（`app/tools/`，共 10 个）：`search_knowledge`、`calc_shipping`、`calc_refund`、`calc_coupon`、`calc_price_diff`、`list_orders`、`get_order`、`get_logistics`、`apply_refund`（写操作，需服务端下发的 `confirm_token`）、`get_refund_progress`。

在线模式下工具节点是真正的 Function Calling 循环：模型按意图只能看到对应的工具子集，没有订单号时会先调 `list_orders` 让用户确认，系统提示明确禁止在无工具结果时陈述任何订单 / 物流数据（实测修复过一次模型编造物流单号的问题）。

**工单状态机**（`app/ticket/machine.py`）：`pending → handling → confirming → closed`，支持 `transfer`、`reopen`、`reject`、**`cancel`（客户或客服撤回进行中的工单，终态 `cancelled`）**。取消与关闭分开记：混在一起就看不出「转人工里有多少是白转的」。

### 6.1 跨境店小蜜配置中心与智能跟单

工作台右上「配置中心」维护跨境店小蜜参数（独立站 / 平台店通用），改完即生效，不用再手写 txt 传知识库：

| 模块 | 表 | 生效方式 |
|---|---|---|
| 商品档案（新品参数 / 卖点 / 图文素材） | `product_profile` | 点「同步」→ `product` 集合向量，RAG 直接检索 |
| 活动政策（满减 / 价保 / 券） | `promo_policy` | 点「同步」→ `faq` 集合（Q/A 结构） |
| 常见问答（按售前 / 售中 / 售后分组） | `faq_item` | 启用项可批量同步到 `faq` 集合 |
| 跟单场景（催付 / 发货关怀 / 售后安抚） | `followup_scene` | `app/jobs/followup.py` 每 `FOLLOWUP_INTERVAL_MINUTES` 扫一轮，过 `followup_guard` 四道闸后往会话写一条 `agent` 消息 |
| 问答流（触发词 → 多步话术） | `qa_flow` | 保存即生效：`flow` 节点在意图识别**之前**命中，直接按配置作答 |

- **同步是显式的**：同一配置再次同步会先删旧文档（含向量）再入库，避免改完文案后新旧两版同时被检索到。
- **演示数据只有一份**：`app/db/seed_data.py` 是商品 / 活动 / FAQ / 跟单 / 问答流的唯一数据源，
  `init_db()` 启动时按 `code` / `title` / `question` 补缺（**不覆盖**运营改过的行），
  `scripts/seed_config.py` 做增量刷新与知识库同步。现成的一套是跨境口径：
  13 个商品（含 1 个 draft 暖风机）、8 个活动（黑五满减 / 免运费 / 新客券 / 圣诞预售，含 1 个 paused）、
  23 条 FAQ（关税清关、支付方式、海外仓、电压插头、锂电池空运、发票、保温杯装茶、双肩包防泼水……）、7 个跟单场景、
  6 条问答流（退换货 / 换货 / 物流 / 关税 / 选型 / 保修）。
  活动时间用「相对今天的天数」表达（`window=(-5, 2)`），随时重跑都是进行中的活动，不会一演示就过期。
  **草稿商品与暂停活动不同步知识库**——别让 Agent 去推荐还没上架的 SKU。
- **历史种子知识要清一次**：`scripts/seed_knowledge/*.txt` 是早期的国内口径样例（满 99 元全国包邮、
  加湿器 300ml 220V、双十二满减），和配置中心的数据同时被检索到会互相打架
  （实测「退款多久到账」旧的「微信/支付宝」版本得分更高），确认后跑
  `python scripts/seed_config.py --drop-legacy` 把这三份下线（文件保留，`init_knowledge.py` 可重新灌回）。
- **跟单防重复单独成模块**：四道闸全在 `app/jobs/followup_guard.py`，`followup.py` 只做「扫描 → 渲染 → 发送」。
  | 闸 | 判定 | 命中后 |
  |---|---|---|
  | ① 台账 | `followup_log` 已有该 `(scene_id, order_id)` | 终态，永不重发，且不刷 skipped 日志 |
  | ② 静默时段 | 落在 `quiet_hours`（支持跨零点） | 本轮跳过、**不写台账**，过点自动补发 |
  | ③ 每日上限 | 该用户本场景当天 `sent` 条数 ≥ `user_daily_cap` | 当天不再发，跨天复位；`<=0` 视为不限 |
  | ④ 人工接管 | 会话 `status=human` | 让路给客服，会话回到 `open` 后照常发 |
  ②③ 的「现在几点」「今天从哪算」都按**客户时区**（`user.timezone`，IANA 名；没填时按订单收货地址自动推断，
  多时区国家看不到州/省就不猜、回落 `DEFAULT_USER_TIMEZONE`）。跨境客户的「22:00 别打扰」必须是客户当地的 22:00——
  按服务器时区算，美西客户的深夜在服务器看来是上午，闸门等于不存在；每日额度也会提前/推迟 8 小时复位。
  ①②③ 在渲染前判完（省掉无意义的话术渲染与建会话），④ 必须定位到会话后判。`followup_log(scene_id, order_id)` 唯一约束是四道闸之外的**最终裁决**：多进程同时过闸时只有一条 `commit` 能成功，另一条回滚。
- **问答流游标**存在 `session.flow_state`（不是进程内存），15 分钟未继续自动失效；「转人工 / 投诉 / 起诉」等高风险输入一律让路给原链路，不会被话术树拦住。
  句子里带订单号（`SO` + 9~13 位）的新问题也让路：话术树只能反问「发货了吗」，
  「SO20261101001 快递到哪了」得交给 `get_logistics` 才查得到这一单的实时轨迹（正在走的流程里补发订单号仍算选项输入）。
- **导出**：`GET /cfg/export?fmt=json|text`，文案包按章节排版，可直接粘进跨境店小蜜后台的知识条目与话术模板。
- **金额与币种**：全站金额走 `app/core/money.py`（`SHOP_CURRENCY` 默认 USD，支持 SGD / CNY / EUR 等 13 种）。前端首屏从公开接口 `GET /meta` 取符号，页面里不写死 `¥`；知识库文本、导出文案包、工具回复（「实付 $199」）用同一个格式化函数。各表存的金额**不做汇率换算**，就是店铺币种的原值。
- **店铺身份也走 `/meta`**：顶栏店名、副行评分与自营标签、左栏联系人、首条欢迎语、两个页面的标签页标题全部由接口渲染，HTML 只留**一处**占位（`index.html` 的 `#brandName`）。`app.js` 的 `PLACEHOLDER_SHOP` 直接读这行文字当初始值，标签页标题也由 `applyBrand()` 用同一份店名拼——JS 与两个页面的 `<title>` 里都不再有第二份字面量。配置中心「店铺信息」页签改完即生效（写 `shop_profile` 单行表），没改过就用 `.env`（`SHOP_NAME` / `SHOP_RATING` / `SHOP_BADGE`）；「恢复默认」= 删那一行。
  评分与标签**留空即不显示**（没有评分体系的小店不该被迫挂个 4.9），超范围按 0–5 截断。评分的解析只在 `app/core/shop.py` 一处，`/meta` 下发归一化后的 `rating` 与 `stars`——前端不再自己四舍五入，`4.5` 不会出现「后端 5 颗、前端 4 颗」这种两套标准。`/meta` 的响应还带契约校验（`MetaOut`）：`stars` 不是 0–5 的整数就 500，而不是悄悄发个 `null`（前端 catch 后只留占位店名、整行藏掉评分），避免出现「4.9 分 + ☆☆☆☆☆」的自相矛盾顶栏。
- **商品目录也只有一个来源**：客户页右栏（浏览 / 关注 / 购物车）全部由公开接口 `GET /shop/products` 渲染，`product_profile.code` 就是购物车/收藏里的 `product_id`。以前 `app.js` 写死了 4 个商品，配置中心有 13 个：改价、上新客户看不到，价格还漂了（乳胶枕前端 $276 / 档案 $138）；更糟的是购物车只存 id、前端用写死映射反查，查不到就 `filter(Boolean)` 静默丢掉——商品在车里、界面是空的、合计也不算它。现在写购物车/收藏前会核 `product_id` 是否存在（不存在 404），草稿商品不下发、不能加购。
  商品图按**文件名**在 `web/static/products/` 里核过才下发（`app/services/catalog.py`），核不到就返回空串、前端用商品首字占位——早期档案写的 `/static/products/x-1.jpg` 全是 404，而且这些地址还会被 `config_sync.product_text()` 写进知识库念给客户，现在拼文案时也走同一个解析。放图就按 `<商品编码>.jpg` 丢进去（240×240，白/浅色底，无文字水印），连 `media_assets` 都不用改：解析函数会先认档案里写的文件名，再退回 `<code>.jpg`。
- **输入区「+」面板四个入口都接真实接口**（相册 / 订单 / 商品 / 服务评价）：
  - **相册**走 `POST /upload/image`：先落盘换 URL，消息里只带 `image_url`，不让 base64 进 `message.content`（原图 base64 3–8MB，会话历史、LLM 上下文、客服回放都会背着一坨）。只收 jpg / png / webp 且**按文件头**判断（Content-Type 客户端随便填），jpg / png 还会用 Pillow 全量解码校验（`verify`）——伪造文件头的垃圾文件过不了这关，不会落盘当碎图；不用客户端文件名与扩展名（`.svg` 落到同源目录就是存储型 XSS），5MB 上限 + 按 IP 20 次/分钟限流。`ChatRequest.image_url` 与下发 URL 共用 `app/core/media.py` 一份正则，只认 `/uploads/<32 位十六进制>.<ext>`，挡住 `javascript:`、外链与目录穿越。只发图不打字也放行（破损照就是证据），但这一轮**不进图**：模型没有视觉能力，让路由去猜「客户发来一张图片」只会掉进通用兜底，客户拿到「我没完全抓住您的意思」——他明明发了张照片。`dispatcher._image_only_final` 直接给一句确定的话（收到了 / 我看不了 / 请补一句话或转人工，客服能看到图），下一轮起历史里这条会写成「（客户发来一张图片）」。带字发图照常走流水线，字是要办的事、图是证据。
  - **订单 / 商品 / 服务评价**分别打开右栏抽屉、商品列表、评价弹层，不另起接口。
  输入区改动全部走外部文件（CSP `default-src 'self'` 禁内联 script / style），图片地址用 `esc()` 转义后进 `src`。
- **输入区的三道发送闸**：①图片还在上传（压图 + 网络，慢的时候几秒）时点发送会拦下——否则消息裸奔出去、图却挂在输入区，用户以为发出去了；②字数上限与后端 `MAX_MESSAGE_CHARS` 同源（`/meta` 下发 `max_chars`，输入框 `maxlength` 跟着设），超限在本地就提示，不打完一大段才收到 422；③ 422 校验错误的 `detail` 是数组，前端会把数组摊平成可读文案，不再显示 `[object Object]`。
- **软键盘不再盖住输入框**：iOS / Android 键盘弹起时 `100dvh` 不缩，`web/common.js` 的 `initViewportHeight()` 读 `visualViewport.height` 维护 `--vvh`（外加 `--vv-top` 处理 iOS 顶页面），移动端 `.shell` / `.cfg-panel` 高度改用它，宽屏清空变量继续走 `100dvh`；客户页在键盘变化时若原本贴底就把聊天区贴回最新一条。
- **语音输入（输入框左侧麦克风，按住说话）**：按钮能不能出现只认 `/meta` 的 `voice` —— 后端 `ASR_MODE` 打开、非 mock 模式、有 key 才为 true；关掉时前端根本不渲染按钮（转出来全是同一句固定话术的"假语音"比没有更糟，2026-11 就是这么撤掉的）。点一下**先在输入框下方展开面板**（不遮屏），在面板里按住大麦克风说话、松手或点「完成」→ `POST /asr` → 文字**回填输入框、不自动发送**，识别错字留给用户改；「清除」/Esc/回到输入框打字都会收起面板。录音**不落盘、不进消息体**（`message.content` 只存文字），但会**发送给百炼做识别**（第三方处理，不是本地推理）。三层成本闸：512KB / 60 秒上限、按 IP 10 次/分钟、进程内每日 2000 次总配额（`ASR_DAILY_LIMIT`，IP 限流挡不住换 IP）。类型只认文件头（webm / mp4 / ogg / wav / mp3，覆盖 Chrome 与 iOS Safari 的真实产物）。识别走百炼 `qwen3-asr-flash`（OpenAI 兼容 `chat/completions` + `input_audio`），与主模型共用 key；**不用浏览器 Web Speech API**：Chrome/Edge 的原生识别送 Google 云端，国内直接 `network` 报错且静默失败。非 https / localhost 时麦克风按钮也不显示（浏览器不给权限），`console.warn` 留线索。`/metrics` 里有 `asr_requests_total{result}` 与 `asr_duration_seconds`，全挂能在监控面板看出来。

---

## 7. REST 接口

Swagger：`http://127.0.0.1:8000/docs`

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/chat` | 发送消息；`stream=true` 返回 SSE（事件：intent / route / retrieving / tool_call / tool_result / sources / token / ticket / done / error）。匿名会话须带 `X-Claim`，新建会话时 `done` 事件里会下发 `claim_token` |
| GET | `/session/{id}` | 会话历史（默认不含 trace，`include_trace=1` 才取）。`since_id` 向后增量、`before_id` 向前翻页，响应带 `has_more`。匿名会话须带 `X-Claim`，否则 403 `SESSION_CLAIM_REQUIRED` |
| POST | `/session/{id}/claim` | 把匿名会话认领给当前登录用户（需有效 `X-Claim`）。`sid` 不再是访问凭据：它进截图、转发链接、访问日志，所以匿名会话另发一把只存本地的钥匙；认领成功换发新钥匙，已属于本人时幂等返回 `already` |
| GET | `/sessions` | 我的历史会话（需登录）。按**最后一条消息**倒序，返回预览 / 条数 / 时间，`limit` + `offset` 分页 |
| DELETE | `/session/{id}` | 删除会话（仅本人）。**软删除**：`deleted_at` 置位后列表不返回、链接 404，消息与工单回放保留供客服追溯；有进行中工单时返回 409，要求先取消工单 |
| DELETE | `/sessions` | **一键清空**我的历史会话。同样是软删除；**尽力而为**：挂着进行中工单的会话跳过并回传 `skipped_session_ids` / `kept_tickets`，不会因为一两张工单让其余会话都清不掉。带 `?cancel_tickets=1` 是**彻底清空**：按工单先后逐张取消再清空，回传 `cancelled` / `cancel_failed` |
| POST | `/knowledge/upload` | 上传 txt/md/pdf/docx（≤10MB），`collection=faq\|product\|history`；**仅客服** |
| GET / DELETE | `/knowledge/documents[/{id}]` | 文档列表 / 删除（同步删向量）；**仅客服** |
| GET / POST | `/ticket` | 工单列表 / 手动创建。列表支持 `status`（**支持逗号分隔多值**，如 `pending,handling`）、`user_id`、`limit`(≤200)、`offset` 翻页；创建要求 `session_id` 指向真实会话 |
| GET | `/ticket/counts` | 各状态工单数量（一条 GROUP BY；工作台分组角标用，**仅客服**） |
| GET | `/ticket/{id}` · `/ticket/{id}/replay` | 详情（含流转记录、工具结果、客服处理结果 `solution`）· 对话回放（默认最近 50 条，`before_id` 向前翻，返回 `{messages, has_more}`）。匿名工单须同时带 `X-Session-Id`（对上工单所属会话）与 `X-Claim`（会话钥匙），只有 sid 一律 403 |
| POST | `/ticket/{id}/{assign\|transfer\|reply\|submit\|confirm\|reject\|close\|reopen\|cancel}` | 流转动作；客户只能 confirm / reject / cancel。`submit` 的 `content` 会写入 `solution`（客服填的处理结果），`confirm` 只改状态、不覆盖它 |
| POST | `/feedback` | 满意度；必须指向真实会话（登录用户仅限本人会话），按 IP 限流。工单评价（`solution` ≥8 字且 ≥4 星）才回流知识库，单条回答点赞只记录待审核 |
| GET | `/orders` | 当前登录用户的订单（客户页右栏「订单」用） |
| GET / POST | `/shop/products` · `/shop/state` · `/shop/favorite` · `/shop/cart` · `/shop/browse` | 商品目录（公开，草稿不下发）/ 关注 / 购物车 / 浏览记录（账号级持久化，商品 id 不存在直接 404） |
| POST | `/upload/image` | 聊天图片（`multipart: file`）。按文件头识别 jpg / png / webp（jpg / png 另做 Pillow 全量解码校验），5MB 上限，返回 `/uploads/<随机名>`；不合法 400 |
| POST | `/asr` | 语音转文字（`multipart: file`，客户页按住说话）。按文件头识别 webm / mp4 / ogg / wav / mp3，512KB 上限、按 IP 10 次/分钟、进程内每日配额，返回 `{text}`；录音不落盘（但会发往百炼识别）。`ASR_MODE=off` / 无 key 时 503 `ASR_DISABLED`，配额用完 503 `ASR_QUOTA_EXCEEDED` |
| POST | `/auth/login` | 登录；下发 httpOnly Cookie，响应体同时返回 Bearer 令牌（脚本 / 第三方前端用）。`scope=agent` 供客服工作台，非客服账号返回 403 |
| POST | `/auth/logout` | 登出：`token_version + 1` 吊销该用户全部已签发令牌，并清除 Cookie |
| GET | `/auth/me` | 当前登录账号（Cookie 是 httpOnly 的，前端靠它恢复登录态） |
| GET | `/auth/agents` | 客服账号清单（工作台「转派」的选择目标，排除自己；**仅客服**） |
| POST | `/channel/webhook` · `/channel/voice` | 多渠道接入，电话渠道 ASR Mock |
| GET | `/metrics` | Prometheus 文本指标（请求量、各 route 回答量与故障数、空召回率、工单积压）。配 `METRICS_TOKEN` 则校验 `X-Metrics-Token`，否则仅本机可抓 |
| GET | `/meta` | 店铺名、计价币种、`demo`（演示模式开关：登录框才预填演示账号）、`max_chars`（输入框字数上限，与 `MAX_MESSAGE_CHARS` 同源）、`voice` / `voice_seconds`（语音输入开关与录音时长上限，后端没有真实 ASR 时恒为 false）——公开，前端首屏用 |
| GET / POST / PUT / DELETE | `/cfg/products[/{id}]` · `/cfg/promos` · `/cfg/faqs` · `/cfg/flows` | 配置中心 CRUD（`/scenes` 只有列表与编辑）；均**仅客服** |
| POST | `/cfg/products/{id}/sync` · `/cfg/promos/{id}/sync` · `/cfg/faqs/{id}/sync` · `/cfg/*/sync` | 单条 / 全量同步知识库；删除配置时连带作废向量副本 |
| POST | `/cfg/scenes/{id}/preview` | 用真实订单渲染跟单话术（不发消息） |
| POST | `/cfg/followup/run` | 立即跑一轮跟单，`dry_run=true` 只返回命中项 |
| POST | `/cfg/flows/{id}/preview` | 试跑问答流（不落库、不计命中） |
| GET / PUT / DELETE | `/cfg/shop` | 店铺信息（客户页顶栏）：读取含默认值对照 / 保存 / 恢复 `.env` 默认 |
| GET | `/cfg/export?fmt=json\|text` | 导出结构化配置 / 文案包（附件下载） |

示例：

```bash
# 浏览器 / 前端：登录后令牌在 httpOnly Cookie 里，后续请求自动携带
curl -s -c /tmp/c.txt -X POST localhost:8000/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"alice","password":"123456"}'
curl -s -b /tmp/c.txt -X POST localhost:8000/chat -H 'Content-Type: application/json' \
  -d '{"content":"帮我查一下订单 SO20261101001","stream":false}'

# 脚本 / 第三方客户端：用响应体里的 token 走 Authorization 头
TOKEN=$(curl -s -X POST localhost:8000/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"alice","password":"123456"}' | python -c "import sys,json;print(json.load(sys.stdin)['token'])")

curl -s -X POST localhost:8000/chat -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"content":"帮我查一下订单 SO20261101001","stream":false}'
```

---

## 8. 非功能设计

- **脱敏**：手机号 `138****0001`、地址只保留省市区、身份证 / 邮箱脱敏；在送入 LLM、写日志、返回前端三处统一处理。
- **身份校验**：查订单 / 物流 / 退款必须带 token，且比对订单归属，不匹配返回「未找到该订单」。
- **权限模型**：

  | 资源 | 客服 | 登录客户 | 匿名访客 |
  |---|---|---|---|
  | 工单详情 / 回放 | 全部 | 仅本人工单 | 仅本会话工单（请求头 `X-Session-Id` **且** `X-Claim`） |
  | 工单流转 | 全部动作 | 仅 confirm / reject | 仅 confirm / reject（本会话，`X-Session-Id` + `X-Claim`） |
  | 手动建单 `POST /ticket` | 任意会话 | 仅本人会话 | 仅本会话（必须带 `X-Claim`；10 次/分钟） |
  | 知识库上传 / 列表 / 删除 | ✓ | ✗ 403 | ✗ 401 |
  | 续聊会话 `session_id` | — | 仅本人会话；匿名会话需先显式认领（`POST /session/{id}/claim`） | 仅匿名会话 |

- **认证**：密码 PBKDF2-SHA256 加盐，迭代次数 600k（OWASP 建议值），旧库低迭代哈希在登录成功后自动重算；令牌 `uid.版本.过期时间.HMAC`，以 **httpOnly + SameSite=Lax Cookie** 下发（前端 JS 读不到，XSS 拿不走），同时支持 `Authorization: Bearer`；登出把 `user.token_version + 1`，已签发令牌立即失效（含其他设备），不再依赖前端清存储。**用户名不存在时也跑一次等代价哈希**，否则响应耗时就是用户名枚举 oracle；PBKDF2 另有一道进程级并发闸（按核数收敛：`min(4, 核数/2)`，排队超 2s 回 503），按 IP 限流挡不住换 IP 撞库时这层才是真正的 CPU 保护。**客户页与工作台各认各的 Cookie**：请求带 `X-Client: agent` 才读 `qs_agent_token`，其余一律只读 `qs_token`，两者**不互相回落** —— 以前双向兜底时，同一浏览器先登工作台、再打开未登录的客户页，客户页会悄悄以客服身份执行（`/orders` 返回客服的订单、会话与工单都记到客服名下）。登出也只清当前端的 Cookie，另一端由 `token_version + 1` 统一吊销。页面同源托管，默认不开放跨域（需要时配 `CORS_ORIGINS`）；未处理异常统一返回 `{"code":"INTERNAL_ERROR"}`。
- **请求体上限**：`MAX_REQUEST_BYTES`（默认 8MB）在 ASGI 最外层拦下超大 body。uvicorn 自身不限制大小，而 `/chat`、`/channel/*`、`/upload/image` 都是匿名可用的 —— 没有这道闸，一个 500MB 的 JSON 会被完整读进内存，768m 的容器直接 OOM 并被反复重启。有 `Content-Length` 时在读之前就拒绝，分块传输则在 `receive` 里累计。
- **响应头**：`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: same-origin`（`?sid=` 会话 id 不会经 Referer 外泄）、HTML 页面附带 CSP `default-src 'self'`；`/docs`、`/redoc` 单独放宽到 jsDelivr（Swagger UI 的脚本从 CDN 拉，套用严格 CSP 会白屏）；`COOKIE_SECURE=true` 时附带 HSTS。`APP_ENV=prod` 时 `/docs` 与演示账号强制关闭，且 `COOKIE_SECURE` / `SECRET_KEY` / `DEMO_MODE` 任一项不合格直接启动失败。
- **上传安全**：只取文件名部分（防 `../` 路径穿越），大小上限 10MB，存档加时间戳避免覆盖；聊天图片按**文件头**判类型 + Pillow 解码校验，另有每 IP 20 张/分钟与进程内日配额（`UPLOAD_DAILY_LIMIT`）——单靠 IP 限流挡不住换 IP 刷图床把磁盘灌满；日配额再按来源分桶（单个 IP 最多吃掉全局的 1/5），否则一个脚本换 IP 就能把当天额度用光，之后**所有正常客户**都传不了图（ASR 用同一套机制）。知识库文档解析前先卡 PDF 页数与 docx 解压后体积（zip 炸弹），解析临时文件写在 `data/tmp/`，**不落在被 `/uploads` 公开挂载的目录**（崩溃残留会变成一个可直接下载的内部文档）。
- **可追溯**：每条助手消息的 `trace` 记录 intent → route → rag/tools → answer/fallback 每一步；`intent_log`、`tool_call_log` 分别落库；日志按 `trace_id` 串联，并按天轮转、保留 14 天。
- **故障可报障**：每条 AI 回答都带 `trace_id`（记在 `message.trace_id`），故障兜底的那条另标 `message.fault = 1` —— 前端默认露出故障回答的追踪号，正常回答只在用户点👎后才露。刷新后追踪号与👎状态都随 `/session` 一起回来。
- **可观测性**：`/metrics` 暴露 Prometheus 文本指标（HTTP 请求量与耗时、`chat_answers_total{route,fault}`、`chat_answer_duration_seconds`、`rag_empty_total` / `rag_hits_total`、`llm_errors_total`，以及现查的 `tickets_pending` / `sessions_open`（**近 24h 有消息的会话数** —— 按 `session.status` 统计等于历史会话总数，只增不减且越抓越慢）/ `chat_faults_1h`）。HTTP 指标用**路由模板**而非原始 URL：`/sessions` 每翻一页都带不同 id，用原始 URL 的话指标维度几天就能涨到十万级。`app/jobs/alerts.py` 每 5 分钟巡检故障回答数、工单积压、空召回率，超阈值打 WARN 并置 `alert_active`；**只报警不自动处置**（进程内回滚/重启只会把局部故障放大）。
- **配置分离**：密钥与阈值全部在 `.env`，由 pydantic-settings 强类型加载。
- **性能**：意图识别一次调用同时产出改写后的独立问题，RAG 直接复用（在线模式每轮少一次模型调用）；查询向量只算一次，FAQ / 产品 / 历史多库并行检索复用同一向量；向量由应用侧计算后直接写入 Chroma，不再挂 EmbeddingFunction。一轮对话的「回答 + 意图日志 + 未解决轮次」**合成一个事务**提交（原来是 4 次 commit，SQLite 下每次都要走 WAL 写）。`session` 表有 `(user_id, deleted_at)` 与 `(user_id, deleted_at, last_message_id)` 复合索引 —— 历史会话列表、清空会话、跟单取会话都按前两列过滤，排序键（`last_message_id`，由 `Message` 的 `after_insert` 事件自动维护，五条写消息的路径都不会漏）也在索引里，不再对每个候选会话各跑一次 `MAX(id)` 相关子查询。`intent_log` / `tool_call_log` 的 `created_at` 补了索引，归档任务不必每天全表扫；`/metrics` 的「近 24h 活跃会话数」走 `message(created_at, session_id)` 覆盖索引。跟单扫描与配置中心「全量同步」都改成**分批**：前者按 id 游标每批 500 单，后者每批最多 50 条 embedding 并回传 `remaining`，避免单请求跑几分钟占着 worker。
- **并发模型**：ORM 与向量库都是同步 API，因此在 `async def` 端点里直接调用会把事件循环占死。`app/core/blocking.py` 把整条对话流水线（含 SSE 全程）放进专属工作线程：事件循环只做协议转发，Session 在工作线程内创建/使用/关闭（全程单线程，符合 SQLAlchemy 约束），SSE 事件通过有界队列回流形成背压。**工作线程的事件循环是常驻的**（`threading.local` 持有，不是每轮 `asyncio.run()` 新建）——httpx / ChatOpenAI 的连接池绑在首次请求的 loop 上，loop 一关，同一线程下一轮对话的所有模型调用都抛 `Event loop is closed`，表现为意图识别静默退化成规则分类器、回答变模板（日志里只有一行 warning）。并发上限由 `CHAT_WORKERS` 控制，DB 连接池由 `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` 控制：**池上限必须 ≥ `CHAT_WORKERS × 2`**（每条对话占 1 个长期 Session，工具日志再临时借 1 个），否则并发一高就在 `getconn` 上排队。线程池的等待队列是无界且无超时的，所以入队前先过一道**信号量**（上限同 `CHAT_WORKERS`）：排队超过 `CHAT_QUEUE_TIMEOUT_SECONDS`（默认 8s）就返回 `503 CHAT_BUSY`，而不是让请求无声地挂着、客户端断开也不释放线程。认证依赖用一次性 Session 校验令牌后立刻归还连接，不会跟着 SSE 一直占着。池满时返回 `503 DB_BUSY`（`Retry-After: 3`），而不是等 30 秒再报 500。**事件循环的默认 executor 也被换掉了**（`app/core/executors.py`）：Python 默认是 `min(32, cpu+4)`，2 核容器上只有 6 个线程 —— 几个并发语音转写（单次最长 30s）加一次文档入库就能占满，之后所有 `/chat` 都会卡在会话预校验那一步（CPU 是闲的，用户看到的是"一直转圈"）。现在默认池是 `AUX_WORKERS` 的短任务池，ASR 与知识库入库另走 `HEAVY_WORKERS` 的长任务池，两类任务互不挤占。
- **可扩展**：新渠道 = 继承 `BaseChannel`；新工具 = 继承 `BaseTool` 并在 `registry` 注册；接真实 API = 在 `app/services` 新增实现并改 `factory.py`。

---

## 9. 切换到真实模型 / MySQL

**切换模型 / 回到离线**：`.env` 中改 `LLM_MODE=mock` 即可离线运行；切换 Embedding 模型后需删除 `.env` 中 `CHROMA_DIR` 指向的向量库目录（默认 `data/chroma/`，当前配置为 `data/chroma_v2/`），或把 `CHROMA_DIR` 改成一个新目录，然后重新执行 `python scripts/init_knowledge.py`（不同 Embedding 的向量不能混用，维度也可能不同）。
已验证的兼容端点：阿里云百炼（qwen4-max + qwen3.7-text-embedding + qwen3.7-text-rerank；Embedding 单次最多 10 条，代码已按 10 分批）。换模型只需改 `MODEL`；DeepSeek / 智谱等改 `BASE_URL / MODEL / EMBEDDING_MODEL`，并把 `RERANKER` 改回 `rrf`（dashscope 重排是百炼专有接口）。

**实测对比**（同一组场景）：qwen-plus 已能正确完成意图识别与工具调用；qwen4-max 的提升在于模糊表达的自主推理——"我那个加湿器到了没"会自行串联 `list_orders → get_logistics`，"SO20261101001 能退吗，退多少"会串联 `get_order → calc_refund`，回答语气也更自然。代价是单次响应约 5～10 秒（plus 约 3～6 秒）。

**MySQL**：执行 `sql/mysql_schema.sql` 与 `sql/mysql_seed.sql`，`.env` 设置
`DATABASE_URL=mysql+pymysql://root:password@127.0.0.1:3306/ecom_cs?charset=utf8mb4`。

**换机器 / 上容器时先看时区**：库里的时间列全是 naive，`APP_TZ` 声明它们属于哪个时区（默认 `Asia/Shanghai`）。
Docker 默认 UTC，不显式设置就会让工单时间、跟单到期判定整体偏 8 小时，而且不报错——启动日志里那行
「时间口径 APP_TZ=… 系统时区=…」对不上时会标注差值。跟单的静默时段与每日上限另按**客户时区**
（`DEFAULT_USER_TIMEZONE` 兜底，按订单收货地址自动推断）计算，改 `APP_TZ` 不影响这部分。

---

## 10. 测试覆盖

| 文件 | 覆盖 |
|---|---|
| `test_intent.py` | 10 类意图规则分类、口语商品问句（能装 / 会坏 / 防水 / 水洗）必落商品咨询、**政策咨询（支付 / 发票 / 关税 / 保修 / 改地址 / 配送范围）不被商品与物流词表抢走**、放宽后不抢物流与退款、订单号抽取、情绪识别、模型低置信时采用规则结果（`llm+rule`） |
| `test_rag.py` | 入库、检索命中、无结果返回空、来源标注、**来源按文档合并编号且只下发轻量字段**、来源随消息落库（刷新后 `/session` 能恢复）、问答流来源不暴露内部术语、历史对话沉淀 |
| `test_retrieval_gate.py` | 检索闸门：同主题多文档（运费 0.616 / 0.590）必须放行、刚过阈值的碰撞必须拦下、绝对分支倍数被钉住防回退 |
| `test_concurrency.py` | 多线程并发写会话 / 消息 / 工单：不抛 `database is locked`、数量一条不少、工单号唯一、按会话过滤不串号、同会话追加顺序稳定、连接池上限 ≥ `CHAT_WORKERS × 2` |
| `test_metrics.py` | 指标渲染（summary 的 sum/count 后缀位置）、标签顺序归一不重复、中间件按路由模板计数且不统计自身、`X-Metrics-Token` 门槛、对话后计数与耗时确实增长、告警触发/样本不足不判定/恢复后清零 |
| `test_tools.py` | 9 个工具注册与 schema、运费 / 退款 / 优惠 / 价保计算、参数校验、登录校验、脱敏、越权、调用日志、重试 |
| `test_ticket.py` | 状态机合法 / 非法流转、重开、完整生命周期、回放、评价、列表分页（最新在前、两页不重叠、超过 5 条不再被截断） |
| `test_session_list.py` | 历史会话列表：未登录 401、按最后一条消息倒序（不是 `session.updated_at`）、分页不重叠、不串号（alice 看不到 bob 的会话） |
| `test_chat_flow.py` | 商品咨询、查订单、查物流、退款进度、退款政策、转人工、无答案兜底、低置信度、情绪激烈、越权、连续未解决、SSE、电话渠道 |
| `test_ticket_cancel_session_delete.py` | 一键清空会话（幂等、跳过活跃工单、越权隔离、未登录 401）、彻底清空（按工单先后逐张取消 + 流转留痕 + 无工单时不虚报）、客户/客服取消工单（含会话状态回 open、取消后可重新建单、已关闭不可取消、已取消不可回复、**匿名撤单须 `X-Session-Id` + `X-Claim`，只有 sid 拒绝**）、删除会话（列表消失 + 链接 404 + 客服回放仍在 + 活跃工单拒绝删除 + 越权 403） |
| `test_api.py` | 健康检查、Swagger、登录失败、令牌校验、会话轨迹、知识上传、非法类型 / 集合、空消息、反馈校验 |
| `test_shop.py` | 商品目录来自配置中心（含草稿过滤、价格与档案一致）、下发的图片文件必须真实存在、未知/草稿商品不能加购收藏、关注 / 购物车 / 浏览记录的增删、减到 0 自动移除、账号隔离、未登录 401 |
| `test_security.py` | 匿名 / 他人越权访问工单、客户执行客服动作、匿名工单凭会话访问、知识库写权限、路径穿越、会话劫持、令牌篡改与过期、密码加盐与旧哈希升级、流式查订单、工具失败计为未解决 |
| `test_hardening.py` | 写操作票据（换参会话 / 篡改 / 过期一律拒绝）、限流、输入上限、工具日志脱敏、Embedding 并发分批保序、**异常只回 trace_id 不回原文且落库、正常回答有 trace_id 但不标故障、工具兜底标故障**、国际号码与海外地址脱敏、回答落库前清 Markdown（且不吃掉 `****` 掩码） |
| `test_blocking.py` | 阻塞代码不占事件循环、并发请求真正并行、流水线单线程、SSE 事件保序、异常透传、客户端断开后生产端停止、trace_id 跨线程传递、工作线程的事件循环常驻复用且不被关闭 |
| `test_config_center.py` | 商品/FAQ 增删改查、编码唯一、权限（非客服 403）、同步入库与旧文档作废、**编辑即下线旧副本**（只清标记不删向量的话客户还会被喂旧价格）、**停用 FAQ 连向量一起删**、场景话术渲染与非法字段、问答流节点校验、导出 JSON / 文案包 |
| `test_followup.py` | 变量替换（缺值清空）、跨零点静默时段、触发条件、一单一场景幂等、每日频控 |
| `test_followup_timezone.py` | 每日上限按**客户当地零点**复位（洛杉矶 23:30 满额、过零点放行）、同一条台账在柏林算今天而在洛杉矶算昨天、时区按收货地址回填且不覆盖已有值 |
| `test_money.py` | 币种符号映射、未知币种回落 USD、整数不带小数 / 非整数两位 / 千分位、`/meta` 公开可用、切币种后导出不残留 `¥` |
| `test_meta.py` | 店铺身份下发（店名 / 评分 / 星数 / 标签）、留空即隐藏、超范围截断与非法值视为不显示、客户页顶栏只留占位不写死平台店名、店名字面量全站只出现一次、`stars` 不是 0–5 整数时 `/meta` 直接 500 |
| `test_shop_info.py` | `/cfg/shop` 读写与权限、保存后 `/meta` 立刻跟随、店名空白与非法评分报错、恢复默认回落 `.env`、评分规则单点（4.25→4.3、4.5→5 颗星） |
| `test_followup_guard.py` | 四道闸逐道判定：台账终态不可重试、静默可重试、频控只数 `sent`、跨天复位、人工接管让路；**静默时段跟随客户时区**（同一刻美西深夜、东京白天必须各判各的）；闸门顺序（台账优先于静默）与分组顺序防调换 |
| `test_clock.py` | 时间底座：naive 按 `APP_TZ` 解释、`to_app` 往返幂等且写库前必为 naive、客户本地时间随 IANA 时区变化、时区写错回落默认值、**日切按客户当地零点且夏令时那天是 23 小时**、收货地址推断（加州 → 洛杉矶 / 德国 → 柏林 / 美国看不到州就不猜 / `CANADA` 不被误认成加州） |
| `test_session_claim.py` | 匿名会话凭证：有 sid 没钥匙读不到、存量空 `claim_hash` fail-closed、没有钥匙不能续聊、**登录用户拿别人匿名 sid 不能静默接管**、认领需有效钥匙且成功后轮换、已属于本人幂等、他人登录会话 403、已删除 404 |
| `test_media.py` | 图片链路：上传按文件头识别类型（伪装成图片的 HTML / `.svg` / 空文件 / 超限都拒；**伪造文件头的垃圾过不了 Pillow 解码校验**）、客户端文件名被丢弃、`image_url` 只认本服务发的地址（`javascript:` / 外链 / 目录穿越 422）、只发图不打字可发、图片消息落库并从 `/session` 与工单回放读回；**只发图不进图**（patch 掉 `graph.ainvoke` 断言不会被调到）、回确定文案且带 trace_id、流式路径打字机切片 + done、带字发图仍走正常链路 |
| `test_asr.py` | 语音输入：mock 模式 `/meta` 的 `voice=false`（按钮不渲染）、未启用时 `/asr` 503、文件头识别 webm / mp4 / ogg / wav 与 MP3 帧同步变体（伪装成音频的文本拒）、空文件 / 超限 / **IP 限流**、**每日配额用完 503 且不再调模型**、成功路径返回文字、**`/metrics` 记录结果与耗时**、模型空结果 → `ASR_EMPTY`、上游异常 → `ASR_FAILED` 502 |
| `test_ops_hardening.py` | 运维加固第二轮：`/meta` 带 `demo` 与 `max_chars`（与请求校验同源）、`/ticket/counts` 与多状态过滤（仅客服、数目对得上）、`/auth/agents` 清单（排除自己）、软删会话拒绝提交评价、`uploads` 孤儿清理（只删超期孤儿、被引用的/宽限期的/名字不认识的一律不动、dry-run 不动文件、幂等） |
| `test_flow.py` | 关键词触发多步问答、选项编号 / 文案命中、未命中重问、转人工打断流程并建单、游标过期 |
