"""统一业务异常与错误码。API 层把BizError 转换为带 code/message 的 JSON。"""
from __future__ import annotations


class BizError(Exception):
    """业务异常。code 为稳定的错误码，便于前端与排障。"""

    def __init__(self, code: str, message: str, status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class AuthError(BizError):
    def __init__(self, message: str = "未登录或登录已过期"):
        super().__init__("AUTH_REQUIRED", message, 401)


class ForbiddenError(BizError):
    def __init__(self, message: str = "无权访问该资源", code: str = "FORBIDDEN"):
        super().__init__(code, message, 403)


class SessionClaimError(ForbiddenError):
    """匿名会话缺少/持错访问凭证。

    单独立类是为了让前端能把「这把钥匙不好使了」和「这不是你的会话」分开：
    - 前者：本地 sid 已失效，直接开新会话，不必打扰用户；
    - 后者：真的越权，必须报错。
    """

    def __init__(self, message: str = "会话凭证已失效，请开启新会话"):
        super().__init__(message, code="SESSION_CLAIM_REQUIRED")


class NotFoundError(BizError):
    def __init__(self, message: str = "资源不存在"):
        super().__init__("NOT_FOUND", message, 404)


class ConflictError(BizError):
    """并发冲突：读到的状态在写回之前已经被别人改掉了（乐观锁抢锁失败）。

    单独成类是为了让前端能区分「参数错」（400，改一改再提交）和「别人刚改过」
    （409，该刷新而不是重试），提示文案与后续动作完全不同。
    """

    def __init__(self, message: str = "数据已被他人修改，请刷新后重试", code: str = "CONFLICT"):
        super().__init__(code, message, 409)


class ToolError(BizError):
    def __init__(self, message: str, code: str = "TOOL_ERROR"):
        super().__init__(code, message, 500)


class LLMError(BizError):
    def __init__(self, message: str):
        super().__init__("LLM_ERROR", message, 502)
