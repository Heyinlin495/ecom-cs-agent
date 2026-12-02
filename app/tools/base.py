"""
工具基类：统一实现参数校验、超时、重试、异常捕获、调用日志。
子类只需定义 name / description / Args(pydantic) 并实现 run()。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, ClassVar

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logger import get_logger
from app.core.masker import mask_obj
from app.db.models import ToolCallLog

log = get_logger("tools")


class ToolContext:
    """工具运行时上下文：当前用户、会话、数据库连接。"""

    def __init__(self, db: Session, user_id: int | None, session_id: str, message_id: int | None = None) -> None:
        self.db = db
        self.user_id = user_id
        self.session_id = session_id
        self.message_id = message_id


class BaseTool:
    name: ClassVar[str] = "base"
    description: ClassVar[str] = ""
    Args: ClassVar[type[BaseModel]] = BaseModel
    requires_auth: ClassVar[bool] = False   # 需要登录用户
    is_write: ClassVar[bool] = False        # 写操作（如申请退款）需用户确认

    def schema(self) -> dict[str, Any]:
        """生成 OpenAI Function Calling 的 tools 定义。"""
        props = {}
        required = []
        for fname, field in self.Args.model_fields.items():
            props[fname] = {"type": _json_type(field.annotation), "description": field.description or ""}
            if field.is_required():
                required.append(fname)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {"type": "object", "properties": props, "required": required},
            },
        }

    async def __call__(self, ctx: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
        """执行入口：校验 -> 重试 -> 超时 -> 日志。永远返回 dict，不抛异常。"""
        started = time.perf_counter()
        retry = 0
        last_err = ""
        try:
            args = self.Args(**(arguments or {}))
        except ValidationError as e:
            self._log(ctx, arguments, None, False, e.errors(), started, 0)
            return {"success": False, "error": f"参数校验失败: {e.errors()[0].get('msg', '')}"}
        if self.requires_auth and not ctx.user_id:
            # 不把演示账号写进错误信息：它会被模型原样复述进客户可见的回答，
            # 「客服教你用 alice/123456 登录」既不专业也像内部信息泄露。登录页已有提示。
            return {"success": False, "error": "该操作需要登录后进行，请先在左侧登录后再试",
                    "code": "AUTH_REQUIRED"}
        # 写操作不重试：超时并不代表没执行（可能已经落库，只是响应没回来），
        # 重试会造成重复提交。读操作重试是安全的，写操作必须幂等或干脆不重试。
        max_retry = 0 if self.is_write else settings.tool_retries
        while retry <= max_retry:
            try:
                result = await asyncio.wait_for(self.run(ctx, args), timeout=settings.tool_timeout)
                out = result if isinstance(result, dict) else {"success": True, "data": result}
                self._log(ctx, args.model_dump(), out, True, None, started, retry)
                return out
            except asyncio.TimeoutError:
                last_err = f"工具 {self.name} 超时(>{settings.tool_timeout}s)"
            except Exception as e:  # noqa: BLE001
                last_err = f"{type(e).__name__}: {e}"
            retry += 1
            log.warning("%s 第 %d 次失败: %s", self.name, retry, last_err)
            await asyncio.sleep(0.2 * (2 ** (retry - 1)))
        out = {"success": False, "error": f"工具执行失败: {last_err}"}
        self._log(ctx, args.model_dump(), out, False, last_err, started, retry - 1)
        return out

    async def run(self, ctx: ToolContext, args: BaseModel) -> dict[str, Any]:
        raise NotImplementedError

    # ------------------------------------------------------------------
    def _log(self, ctx, arguments, result, success, error, started, retry) -> None:
        """写调用日志。用独立短事务 Session：不再 commit 业务会话，避免打断调用方的原子性
        （此前一次工具日志的 commit 会把 apply_refund 等写操作提前提交，失败也无法回滚）。"""
        duration = int((time.perf_counter() - started) * 1000)
        safe_args = mask_obj(arguments or {})
        safe_result = mask_obj(result)
        try:
            from app.db.base import SessionLocal

            with SessionLocal() as log_db:
                log_db.add(ToolCallLog(
                    session_id=ctx.session_id, message_id=ctx.message_id, tool_name=self.name,
                    arguments=safe_args, result=safe_result, success=success,
                    error=str(error or ""), duration_ms=duration, retry_count=retry,
                ))
                log_db.commit()
        except Exception as e:  # noqa: BLE001
            log.error("写工具日志失败: %s", e)
        log.info("tool=%s success=%s %sms args=%s", self.name, success, duration, safe_args)


def _json_type(annotation: Any) -> str:
    name = getattr(annotation, "__name__", str(annotation)).lower()
    if "int" in name:
        return "integer"
    if "float" in name or "decimal" in name:
        return "number"
    if "bool" in name:
        return "boolean"
    if "list" in name:
        return "array"
    return "string"
