"""
全局配置：所有可调参数与密钥都从 .env 读取，代码中不出现硬编码。
pydantic-settings 会自动加载项目根目录的 .env 文件。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.shop import DEFAULT_BADGE, DEFAULT_NAME, DEFAULT_RATING

# 项目根目录（app/core/config.py -> 上两级）
ROOT_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """运行时配置。字段名与 .env 中的键一一对应，大小写不敏感。"""

    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---------- 大模型 ----------
    llm_mode: str = "online"  # online | mock
    api_key: str = ""
    base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    model: str = "qwen-plus"
    temperature: float = 0.3

    # ---------- Embedding ----------
    embedding_provider: str = "openai"  # openai | local
    embedding_model: str = "text-embedding-v3"
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    local_embedding_model: str = "paraphrase-multilingual-MiniLM-L12-v2"

    # ---------- 数据库 ----------
    database_url: str = "sqlite:///./data/app.db"

    # ---------- RAG ----------
    chroma_dir: str = "./data/chroma"
    rag_top_k: int = 4
    rag_score_threshold: float = 0.35
    mock_rag_threshold: float = 0.15  # 仅 LLM_MODE=mock 时生效
    reranker: str = "rrf"  # rrf | llm | dashscope
    rerank_model: str = "qwen3.7-text-rerank"

    # ---------- Agent 策略 ----------
    intent_confidence_threshold: float = 0.6
    max_unresolved_rounds: int = 2
    history_window: int = 10
    max_tool_loops: int = 4

    # ---------- 工具 ----------
    tool_timeout: int = 8
    tool_retries: int = 2

    # ---------- 业务系统 ----------
    biz_mode: str = "mock"  # mock | real

    # ---------- 安全 ----------
    secret_key: str = ""          # 令牌签名密钥；留空则自动生成并保存到 data/.secret_key
    token_ttl_hours: int = 72
    # 令牌下发为 httpOnly Cookie（前端 JS 读不到，XSS 拿不走）。上 HTTPS 后置为 true。
    cookie_secure: bool = False
    # 页面由后端同源托管，默认不需要跨域；只有在别处另起前端时才填（逗号分隔）
    cors_origins: str = ""
    # 可信反向代理地址（逗号分隔）。只有来自这些地址的请求才采信 X-Forwarded-For，
    # 否则客户端自带一个 XFF 头就能每次换"IP"，限流形同虚设。填 "*" 表示无条件信任（仅限内网）。
    trusted_proxies: str = ""
    # Swagger / OpenAPI 文档开关：演示环境开着方便，公网部署建议置 false
    enable_docs: bool = True
    demo_mode: bool = True              # 演示模式：登录框预填演示账号（/meta 下发，上线前关掉）
    max_message_chars: int = 2000       # 单条消息上限，防止超长 prompt 打爆模型额度和内存
    max_audio_bytes: int = 2 * 1024 * 1024
    chat_rate_per_min: int = 120        # 每个 IP 每分钟 /chat 次数（<=0 关闭）

    # ---------- 语音输入（客户页麦克风：点开面板后按住说话转文字）----------
    # auto：只有在线模式配了 key 才启用；api：强制启用（自测用）；off：彻底关闭。
    # 关闭时 /meta 下发 voice=false，前端不渲染麦克风 —— 绝不做一个转出来全是
    # 同一句话的假按钮（2026-11 就是这样把语音入口撤掉的）。
    asr_mode: str = "auto"              # auto | api | off
    asr_model: str = "qwen3-asr-flash"  # 百炼 OpenAI 兼容：chat/completions + input_audio
    asr_base_url: str = ""              # 留空沿用 BASE_URL
    asr_api_key: str = ""               # 留空沿用 API_KEY
    asr_language: str = ""              # 留空=自动识别（跨境客户可能说英/西/日语）
    asr_max_bytes: int = 512 * 1024     # 录音上限 512KB（60s 单声道 opus ≈ 240KB）：既够用，
                                        # 也不让人塞一段十分钟的低码率 mp3 进来烧额度
    asr_max_seconds: int = 60           # 前端录音时长上限，后端只信自己量到的字节数
    asr_rate_per_min: int = 10          # 每 IP 每分钟转写次数（每次都是真花钱的推理）
    asr_daily_limit: int = 2000         # 进程内每日转写总次数（<=0 关闭）：IP 限流挡不住换 IP，
                                        # 公开演示页被扫到就是一串账单
    asr_timeout: int = 30               # 单次转写超时（秒）
    login_rate_per_min: int = 20        # 每个 IP 每分钟登录尝试次数（<=0 关闭）
    # 图片上传的进程内日配额（<=0 关闭）：IP 限流挡不住换 IP 刷，5MB × 20 张/分钟
    # 一天就是几十 GB，磁盘灌满才会被发现。
    upload_daily_limit: int = 500
    confirm_ttl_seconds: int = 300      # 写操作二次确认票据有效期

    # ---------- 并发 ----------
    # 对话流水线线程数 = 同时进行的对话上限。每条对话独占一个线程贯穿全程（含 SSE），
    # 超过的请求排队等待；这是主动背压，避免打爆 DB 连接池与模型额度。
    chat_workers: int = 32
    # 并发排满时，新对话最多排队等多久（秒）。超过就回 503（CHAT_BUSY）让前端提示
    # 重试，而不是挂在无界的 executor 队列里永远收不到回答。
    chat_queue_timeout_seconds: float = 8.0
    # 连接池上限（pool_size + max_overflow）必须 >= 同时在跑的对话数 × 2：
    # 每条对话占一个长期 Session，工具调用日志还会再临时借一个。
    # 之前是 10 + 20 = 30 < 32，并发一过 15 就开始在 getconn 上排队并最终 500。
    db_pool_size: int = 20
    db_max_overflow: int = 44
    # SSE 空闲心跳间隔（秒）：模型思考/工具调用期间没有 token，中间的反向代理和
    # 浏览器会认为连接已死。每隔这么久发一行 SSE 注释（前端解析器会忽略）。
    # <=0 关闭。
    sse_heartbeat_seconds: float = 15.0

    # ---------- 数据归档 ----------
    # message / intent_log / tool_call_log 只增不减，热表迟早撑爆。后台任务按期把
    # 超过保留期的冷数据导出成 jsonl.gz 再从热表删掉（见 app/jobs/archive.py）。
    archive_enabled: bool = True
    archive_retention_days: int = 90      # 消息与日志保留天数
    archive_batch_size: int = 500         # 每批导出/删除行数
    archive_interval_hours: float = 24    # 两次归档之间间隔
    archive_startup_delay_seconds: float = 60   # 启动后延迟多久跑第一次（避开启动高峰）
    uploads_cleanup_enabled: bool = True  # data/uploads 孤儿图片清理（未被任何消息引用的）
    uploads_retention_days: int = 14      # 孤儿图片保留天数（宽限：上传了还没发出去的图）

    # ---------- 时区 ----------
    # 库里的 DateTime 列都是 naive，「这串数字属于哪个时区」必须显式声明，否则换个部署
    # 环境（开发机 UTC+8 / 容器 UTC）就整体偏 8 小时且不报错。详见 app/core/clock.py。
    app_tz: str = "Asia/Shanghai"              # 库内 naive 时间的基准时区
    default_user_timezone: str = "Asia/Shanghai"   # 客户档案没填时区时的兜底

    # ---------- 智能跟单 ----------
    # 催付 / 发货关怀 / 售后安抚：定时扫订单，命中场景就往会话里写一条 agent 消息
    # （见 app/jobs/followup.py，场景参数在客服工作台「配置中心」里维护）
    followup_enabled: bool = True
    followup_interval_minutes: float = 5      # 两轮扫描之间的间隔
    followup_startup_delay_seconds: float = 120   # 启动后延迟多久跑第一轮

    # ---------- 指标与告警 ----------
    # /metrics 暴露进程内计数器（见 app/core/metrics.py）。抓取端要带 X-Metrics-Token；
    # 没配 token 时只允许本机抓取 —— 这些数字含业务量，不对公网裸奔。
    metrics_enabled: bool = True
    metrics_token: str = ""
    # 巡检任务：定期看「故障回答 / 工单积压 / 空召回率」，超阈值打 WARN（见 app/jobs/alerts.py）。
    # 只报警不自动处置 —— 自动降级/重启留给部署层，进程内做这些只会把故障放大。
    alerts_enabled: bool = True
    alerts_interval_minutes: float = 5
    alerts_fault_count_1h: int = 5          # 近 1 小时故障兜底回答数
    alerts_pending_tickets: int = 20        # 待处理工单积压
    alerts_rag_empty_rate: float = 0.6      # 近 1 小时空召回率（样本 >= 20 才算）
    alerts_rag_empty_min_samples: int = 20

    # ---------- 店铺信息 ----------
    # 跨境店铺的对外口径：店铺名与计价币种。所有金额展示走 app/core/money.py，
    # 前端启动时从 /meta 取一次符号，避免在页面里写死 ￥。
    # 这里是**默认值**：配置中心「店铺信息」保存过就以数据库为准（app/services/shop.py）。
    shop_name: str = DEFAULT_NAME
    shop_currency: str = "USD"      # USD|SGD|CNY|EUR|GBP|AUD|CAD|MYR|THB|PHP|IDR|VND|JPY
    # 顶栏副行（店名下面那行）：评分与自营标签。留空即不显示。
    # 默认值定义在 app/core/shop.py，评分解析也只在那边做（避免前后端各算一遍）。
    shop_rating: str = str(DEFAULT_RATING)   # 0–5，空串=隐藏；超过范围按边界截断
    shop_badge: str = DEFAULT_BADGE          # 空串=隐藏

    # ---------- 服务 ----------
    host: str = "0.0.0.0"
    port: int = 8000
    # dev | prod。prod 会强制关掉 /docs 与演示账号，并要求 COOKIE_SECURE=true、
    # SECRET_KEY 显式配置 —— 少了任何一项直接启动失败，比上线后才发现裸奔好。
    app_env: str = "dev"
    # 单请求体上限。uvicorn 自己不限制 body 大小，而 /chat、/channel/* 是匿名可用的：
    # 一个 500MB 的 JSON 会被完整读进内存，768m 的容器直接 OOM 重启。
    # 图片/语音都是先走独立上传接口再换 URL，这里不需要给到很大。
    max_request_bytes: int = 8 * 1024 * 1024
    # 事件循环默认 executor 的线程数（覆盖 Python 默认的 min(32, cpu+4)）。
    # 2 核容器默认只有 6 个线程，几个并发 ASR + 一次文档入库就能把 /chat 的
    # 会话预校验堵在 to_thread 上排队 —— 表现为"人不多但发消息一直转圈"。
    aux_workers: int = 16
    # 长任务专用线程数：语音转写（最长 30s）与知识库入库（十几秒）只走这个池，
    # 不再和上面的短任务抢线程。
    heavy_workers: int = 2

    # ------------------------------------------------------------------
    @property
    def data_dir(self) -> Path:
        return ROOT_DIR / "data"

    @property
    def chroma_path(self) -> Path:
        """Chroma 持久化目录。支持绝对路径与相对路径（相对项目根目录）。"""
        p = Path(self.chroma_dir)
        return p if p.is_absolute() else ROOT_DIR / p

    @property
    def upload_dir(self) -> Path:
        return ROOT_DIR / "data" / "uploads"

    @property
    def log_dir(self) -> Path:
        return ROOT_DIR / "data" / "logs"

    @property
    def archive_path(self) -> Path:
        return ROOT_DIR / "data" / "archive"

    @property
    def db_url_resolved(self) -> str:
        """SQLite 相对路径会被解析到项目根目录，保证从任何工作目录启动都能找到库文件。"""
        url = self.database_url
        if url.startswith("sqlite:///"):
            path = url[len("sqlite:///"):]
            if not Path(path).is_absolute():
                url = f"sqlite:///{ROOT_DIR / path}"
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
