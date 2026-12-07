"""
FastAPI 入口。启动：uvicorn app.main:app --reload
Swagger：http://localhost:8000/docs
"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.core.config import ROOT_DIR, settings
from app.core.exceptions import BizError
from app.core.logger import get_logger, get_trace_id, init_logging, set_trace_id
from app.db.init_db import init_db

# 生产模式：文档页与演示账号一律关闭（构造 app 时就要定，运行时改不回来）
_PROD = (settings.app_env or "dev").strip().lower() == "prod"


def _assert_prod_ready() -> None:
    """APP_ENV=prod 时的硬性检查。配置不合格直接启动失败。

    这些都是"上线后才发现就太晚"的项：Cookie 没 Secure 会在 HTTPS 下被浏览器丢弃，
    密钥自动生成会让多实例互不认令牌，演示模式会把账号密码印在登录框上。
    """
    if not _PROD:
        return
    problems = []
    if not settings.cookie_secure:
        problems.append("COOKIE_SECURE 必须为 true")
    if not (settings.secret_key or "").strip():
        problems.append("SECRET_KEY 必须显式配置")
    if settings.demo_mode:
        problems.append("DEMO_MODE 必须为 false")
    if problems:
        raise RuntimeError("生产模式配置不合格：" + "；".join(problems))


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_logging()
    _assert_prod_ready()
    # 事件循环的默认 executor 换成专门的短任务池：默认的 min(32, cpu+4) 在 2 核容器
    # 上只有 6 个线程，会被 ASR/文档入库占满，连带堵住 /chat 的会话预校验。
    from app.core.executors import install_default_executor

    install_default_executor()
    init_db()
    get_logger("app").info("服务启动 llm_mode=%s db=%s", settings.llm_mode, settings.database_url)
    # 时区口径：把「库内 naive 按哪个时区解释」和「机器实际时区」一起打出来。
    # 两者不一致不是错误（APP_TZ 本就该独立于部署环境），但排查「时间怎么全偏了」时
    # 这是第一条要看的信息。
    from app.core.clock import describe

    get_logger("app").info("时间口径 %s", describe())
    # 冷数据归档：启动后延迟跑第一次，之后每天一次（见 app/jobs/archive.py）
    archive_task = None
    followup_task = None
    uploads_task = None
    if settings.archive_enabled:
        import asyncio

        from app.jobs import archive

        archive_task = asyncio.create_task(archive.loop())
    # 上传目录孤儿图片清理（没随消息发出的图只增不减，归档只管 DB 不管文件）
    if settings.uploads_cleanup_enabled:
        import asyncio

        from app.jobs import uploads_cleanup

        uploads_task = asyncio.create_task(uploads_cleanup.loop())
    # 智能跟单：催付 / 发货关怀 / 售后安抚（场景参数在配置中心维护）
    if settings.followup_enabled:
        import asyncio

        from app.jobs import followup

        followup_task = asyncio.create_task(followup.loop())
    # 巡检告警：故障回答 / 工单积压 / 空召回率，超阈值打 WARN（见 app/jobs/alerts.py）
    alerts_task = None
    if settings.alerts_enabled:
        import asyncio

        from app.jobs import alerts

        alerts_task = asyncio.create_task(alerts.loop())
    try:
        yield
    finally:
        if archive_task is not None:
            archive_task.cancel()
        if uploads_task is not None:
            uploads_task.cancel()
        if followup_task is not None:
            followup_task.cancel()
        if alerts_task is not None:
            alerts_task.cancel()
        # 等在飞的对话收尾：热重启/部署时不会把用户正在接收的回答截断
        from app.core.blocking import shutdown_chat_pool

        await shutdown_chat_pool()


_DOCS_ON = settings.enable_docs and not _PROD

app = FastAPI(
    title="电商 Agent 智能客服系统",
    description="用户咨询 → 意图识别 → 知识检索/工具调用 → 结果返回 → 人工兜底（工单）",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if _DOCS_ON else None,
    redoc_url="/redoc" if _DOCS_ON else None,
    openapi_url="/openapi.json" if _DOCS_ON else None,
)
app.add_middleware(
    CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_methods=["*"], allow_headers=["*"],
)


@app.middleware("http")
async def trace_middleware(req: Request, call_next):
    import uuid

    set_trace_id(uuid.uuid4().hex[:12])
    return await call_next(req)


@app.middleware("http")
async def metrics_middleware(req: Request, call_next):
    """HTTP 计数与耗时。

    两个细节：
    - `path` 用路由模板（`/session/{sid}`），不是原始 URL —— 否则每个会话 id 各长一条时间线；
    - 未匹配到路由的（404 扫描、静态资源）直接跳过，不然爬虫一天就能把指标维度堆到十万级。
    """
    import time

    from app.core import metrics

    start = time.perf_counter()
    status = 500
    try:
        resp = await call_next(req)
        status = resp.status_code
        return resp
    finally:
        path = getattr(req.scope.get("route"), "path", None)
        if path and path != "/metrics":       # 抓取自身不计入，否则指标里一大半是自己
            metrics.inc("http_requests_total", method=req.method, path=path,
                        status=f"{status // 100}xx")
            metrics.observe("http_request_duration_seconds", time.perf_counter() - start, path=path)


@app.middleware("http")
async def renew_token_middleware(req: Request, call_next):
    """令牌滑动续期：快过期时顺手换发一枚满期令牌。

    只在响应里原有 Cookie 未被本次请求改动（登录 / 登出）时才动手，
    否则 logout 的 delete_cookie 会被这里重新写回去，用户登不出去。
    """
    resp = await call_next(req)
    try:
        from app.core.auth import AGENT_COOKIE_NAME, COOKIE_NAME, cookie_options, make_token, should_renew
        from app.core.auth import parse_token

        touched = {
            v.decode("latin-1").split("=", 1)[0].strip().lower()
            for k, v in resp.raw_headers if k.lower() == b"set-cookie"
        }
        for name in (COOKIE_NAME, AGENT_COOKIE_NAME):
            raw = req.cookies.get(name)
            if not raw or name.lower() in touched:
                continue
            try:
                claims = parse_token(raw)      # 签名错 / 已过期 -> 不续期，交给依赖返回 401
            except Exception:  # noqa: BLE001
                continue
            if should_renew(claims):
                resp.set_cookie(name, make_token(claims.user_id, version=claims.version), **cookie_options())
    except Exception:  # noqa: BLE001
        pass            # 续期失败不应影响正常响应
    return resp


# 静态页全部资源都是同源的（图标是内联 SVG data URI），所以可以收紧到 'self'
_CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; "
        "script-src 'self'; connect-src 'self'; base-uri 'self'; frame-ancestors 'none'")
# Swagger UI / ReDoc 的 HTML 由 FastAPI 生成，但脚本与样式是从 CDN 拉的：
# 套用上面那条严格 CSP 会直接把文档页拦成白屏（而 ENABLE_DOCS 默认是开的）。
# 只对文档路径放宽到那两个 CDN，业务页面仍然按 'self' 收着。
_CSP_DOCS = ("default-src 'self'; img-src 'self' data: https://fastapi.tiangolo.com; "
             "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
             "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
             "connect-src 'self'; base-uri 'self'; frame-ancestors 'none'")
_DOCS_PATHS = ("/docs", "/redoc")


@app.middleware("http")
async def security_headers(req: Request, call_next):
    resp = await call_next(req)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    # ?sid=<会话id> 放在 URL 里，跳转第三方时不能通过 Referer 带出去
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    # 只在 HTTPS 部署（COOKIE_SECURE=true）时才发的头：明文 HTTP 上发 HSTS 会把
    # 自己的调试入口也锁死。
    if settings.cookie_secure:
        resp.headers.setdefault("Strict-Transport-Security",
                                "max-age=31536000; includeSubDomains")
    if resp.headers.get("content-type", "").startswith("text/html"):
        csp = _CSP_DOCS if req.url.path in _DOCS_PATHS else _CSP
        resp.headers.setdefault("Content-Security-Policy", csp)
    # /app 下的页面与脚本文件名不带 hash，手机浏览器（尤其微信内置 WebView）会
    # 按 Last-Modified 做启发式缓存，能把旧版 index.html / app.js 缓存几小时——
    # 表现就是「代码改完了，手机上还是老界面」。no-cache 不是不缓存，而是
    # 「可以存，但每次必须回源验证」：命中 ETag 返回 304，几十字节的成本。
    if req.url.path.startswith("/app/"):
        resp.headers.setdefault("Cache-Control", "no-cache")
    return resp


# ---------------------------------------------------------------------------
# 请求体上限
# ---------------------------------------------------------------------------
# uvicorn 不限制 body 大小，FastAPI 的 pydantic 校验发生在**读完整个 body 之后**。
# /chat、/channel/*、/upload/image 都是匿名可用的，一个 500MB 的 JSON 会被完整读进
# 内存，768m 的容器直接 OOM 并被 restart 拉起来 —— 反复几次服务就不可用了。
# 这里在最外层（先于鉴权与解析）拦下来。
class _BodyTooLarge(Exception):
    pass


def _declared_length(scope) -> int | None:
    for name, value in scope.get("headers") or ():
        if name == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


async def _reject_too_large(send) -> None:
    payload = json.dumps({"code": "PAYLOAD_TOO_LARGE", "message": "请求体过大，请压缩后再试"},
                         ensure_ascii=False).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": 413,
        "headers": [(b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(payload)).encode()),
                    # 告诉客户端别再往这条连接上灌 body 了
                    (b"connection", b"close")],
    })
    await send({"type": "http.response.body", "body": payload})


class BodyLimitMiddleware:
    """按 Content-Length 快速拒绝；缺该头（分块传输）时在 receive 里累计。"""

    def __init__(self, app, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = int(max_bytes)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or self.max_bytes <= 0:
            return await self.app(scope, receive, send)

        declared = _declared_length(scope)
        if declared is not None and declared > self.max_bytes:
            return await _reject_too_large(send)

        received = 0
        started = False

        async def _receive():
            nonlocal received
            msg = await receive()
            if msg["type"] == "http.request":
                received += len(msg.get("body") or b"")
                if received > self.max_bytes:
                    raise _BodyTooLarge
            return msg

        async def _send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, _receive, _send)
        except _BodyTooLarge:
            # 已经发过响应头就只能断开连接，不能再写第二段响应
            if not started:
                await _reject_too_large(send)


app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_request_bytes)


@app.exception_handler(BizError)
async def biz_error_handler(_: Request, exc: BizError):
    return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.message})


@app.exception_handler(PoolTimeoutError)
async def pool_timeout_handler(_: Request, exc: PoolTimeoutError):
    """连接池排队超时 -> 503。

    之前它落进兜底 handler，用户等满 pool_timeout（30s）才看到"服务内部错误"，
    既分不清是排队还是真故障，重试也不知道该不该等。现在明确告诉前端"稍后重试"。
    """
    get_logger("app").warning("数据库连接池等待超时: %s", exc)
    return JSONResponse(
        status_code=503,
        content={"code": "DB_BUSY", "message": "当前咨询人数较多，请稍后重试",
                 "trace_id": get_trace_id()},
        headers={"Retry-After": "3"},
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(_: Request, exc: Exception):
    """兜底 500：不把异常原文给客户端（可能含模型地址、SQL 片段、文件路径），
    只回一个 trace_id —— 用户把它报给客服，就能在日志里精确定位这一次失败。"""
    get_logger("app").exception("未处理异常: %s", exc)
    return JSONResponse(status_code=500, content={"code": "INTERNAL_ERROR",
                                                  "message": "服务内部错误，请稍后重试",
                                                  "trace_id": get_trace_id()})


class Health(BaseModel):
    status: str
    llm_mode: str


@app.get("/health", response_model=Health, tags=["系统"])
def health():
    return {"status": "ok", "llm_mode": settings.llm_mode}


from app.api import (  # noqa: E402
    asr, auth, channel, chat, config_center, feedback, knowledge, meta, orders, session, shop,
    ticket, upload,
)
# 指标模块单独起别名：主模块里 `metrics` 这个名字留给 app.core.metrics（中间件在用）
from app.api import metrics as metric_api  # noqa: E402

app.include_router(meta.router)
app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(session.router)
app.include_router(knowledge.router)
app.include_router(ticket.router)
app.include_router(feedback.router)
app.include_router(channel.router)
app.include_router(orders.router)
app.include_router(shop.router)
app.include_router(config_center.router)
app.include_router(metric_api.router)
app.include_router(upload.router)
app.include_router(asr.router)

# 聊天图片：同源目录静态下发（CSP 的 img-src 'self' 放行）。
# 目录必须自己建：StaticFiles 在目录不存在时直接抛 RuntimeError，整个服务起不来。
_UPLOAD_DIR = ROOT_DIR / "data" / "uploads"
for _candidate in (ROOT_DIR / "data", _UPLOAD_DIR):
    _candidate.mkdir(parents=True, exist_ok=True)
from fastapi.staticfiles import StaticFiles  # noqa: E402

app.mount("/uploads", StaticFiles(directory=str(_UPLOAD_DIR)), name="uploads")

# 新版客户页（原生 HTML/CSS/JS，无需构建）：http://127.0.0.1:8000/app/
_WEB_DIR = ROOT_DIR / "web"
if _WEB_DIR.exists():
    from fastapi.staticfiles import StaticFiles

    app.mount("/app", StaticFiles(directory=str(_WEB_DIR), html=True), name="web")

    @app.get("/", include_in_schema=False)
    def index():
        """/ 直接给个入口：访问裸域名不再是一片 404。"""
        return RedirectResponse("/app/", status_code=302)
