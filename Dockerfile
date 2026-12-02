# syntax=docker/dockerfile:1.7
# =============================================================================
#  跨境电商 Agent 智能客服系统 — 生产镜像
# -----------------------------------------------------------------------------
#  设计取舍（为什么长这样）：
#   1. 双阶段：依赖装在 builder，runtime 只拷 site-packages + 业务代码，
#      gcc / pip 缓存 / 头文件一概不带。
#   2. 不装 build-essential：本项目依赖在 manylinux 上都有预编译 wheel
#      （chromadb、onnxruntime、numpy、cryptography、Pillow），装编译器只会
#      多 200MB 且拖慢构建。真遇到要编译的依赖再加，不要预防性安装。
#   3. 依赖层在 COPY 代码之前，只改业务代码时这一层直接命中缓存。
#   4. pip 缓存走 BuildKit cache mount（`docker build` 需 BuildKit，Compose 默认已开），
#      重复构建不再下载 wheel；缓存不进最终镜像。
#   5. 非 root 运行 + HEALTHCHECK 用 python urllib（slim 没有 curl，为健康检查
#      装 curl 等于白送一个攻击面）。
#   6. 单进程单 worker：指标、限流计数、ASR 日配额、线程池都是进程内状态，
#      多 worker 会让 /metrics 只统计到 1/N 的请求、限流被放大 N 倍。
#      并发靠 CHAT_WORKERS 线程池，不要用 --workers 扩。
# =============================================================================

# 两阶段共用同一基础镜像：site-packages 只是文件拷贝，Python ABI 必须一致。
# 3.12 是依赖 wheel 覆盖最全的版本；3.13+ 上 onnxruntime / 部分二进制包还缺 linux wheel。
FROM python:3.12-slim-bookworm AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_INPUT=1 \
    PIP_ROOT_USER_ACTION=ignore

WORKDIR /build

# 依赖清单单独 COPY：改 .py 不会让这一层失效
COPY requirements-lock.txt ./

# --prefix 装到 /install（不污染解释器自身），--no-compile 不生成 .pyc
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --no-compile --prefix=/install -r requirements-lock.txt \
 && find /install -name '__pycache__' -type d -prune -exec rm -rf {} + \
 && find /install -name '*.pyc' -delete


FROM python:3.12-slim-bookworm AS runtime

# PYTHONUNBUFFERED：日志立刻出现在 docker logs（容器内 stdout 是块缓冲时，
# 出问题看不到最后几行）。PYTHONDONTWRITEBYTECODE：镜像层里不写 .pyc。
# APP_TZ：时间口径唯一入口是 app/core/clock.py，容器默认 UTC，不声明会让
# 工单时间、跟单到期判定整体偏 8 小时且不报错。
# ANONYMIZED_TELEMETRY：关掉 Chroma 默认往外发的匿名使用统计。
# 注意：注释只能写在这一行之前，不能夹在续行中间（会被当成值的一部分）。
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONFAULTHANDLER=1 \
    APP_TZ=Asia/Shanghai \
    ANONYMIZED_TELEMETRY=False \
    CHROMA_TELEMETRY=False \
    HOME=/home/app

LABEL org.opencontainers.image.title="ecom-cs-agent" \
      org.opencontainers.image.description="跨境电商 Agent 智能客服系统（FastAPI + LangGraph + Chroma）" \
      org.opencontainers.image.licenses="Proprietary"

# 依赖：只拷 repo 产物，pip/setuptools 不在其中
COPY --from=builder /install/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
# 控制台脚本（uvicorn、alembic），shebang 已指向 /usr/local/bin/python
COPY --from=builder /install/bin/ /usr/local/bin/

# 非 root 用户。uid/gid 固定成 10001：宿主机挂载目录时权限可预测。
# HOME 单独给 /home/app：onnxruntime / huggingface 这类库会往 $HOME 写缓存，
# 默认 HOME=/root 不可写时会报莫名其妙的 permission denied
RUN groupadd --gid 10001 app \
 && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/app --shell /usr/sbin/nologin app \
 && mkdir -p /app/data \
 && chown -R app:app /app /home/app

WORKDIR /app

# 业务代码。web/ 由后端同源托管，scripts/ 供容器内做知识库初始化，
# migrations/ + alembic.ini 供 MySQL 场景执行 alembic upgrade head
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app app/ ./app/
COPY --chown=app:app web/ ./web/
COPY --chown=app:app scripts/ ./scripts/
COPY --chown=app:app migrations/ ./migrations/
COPY --chown=app:app requirements-lock.txt ./

USER 10001:10001

EXPOSE 8000

# 不装 curl：健康检查用标准库，顺带验证解释器本身可用
HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=3 CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).status == 200 else 1)"

# 刻意不开 --proxy-headers / --forwarded-allow-ips：一旦 uvicorn 无条件采信
# X-Forwarded-For，客户端自带一个头就能伪造来源 IP、绕过 IP 限流
# （应用的 TRUSTED_PROXIES 白名单也随之失效）。放在 nginx / 网关后面时，
# 在那一层配好真实来源，再单独给这里加这两个参数。
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
