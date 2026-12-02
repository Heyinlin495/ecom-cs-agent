"""回答输出：所有路径都要「像流式」。

检索路径本来就是逐片 token；但问答流、离线模板、工具兜底、闲聊这些**一次生成定稿文案**的路径，
以前是一条 `token` 事件把整段话推下去 —— 前端收完立刻全画出来，客户看到的是「唰」地一下冒出
几百字，跟知识库那条一路打字的完全不同。

现在定稿文案统一走打字机切片（`dispatcher._typewriter`）：观感一致、同步短、不额外调模型。
工具路径（ReAct 循环）更进一步，直接让模型边生成边推 token —— 但它会先说过渡语再调工具，
所以由 `_StreamGate` 把中间轮的字拦下来。
"""
import asyncio
import json

import pytest

from app.dispatcher import dispatcher


def _collect(text: str) -> list[str]:
    async def run():
        return [p async for p in dispatcher._typewriter(text)]

    return asyncio.run(run())


def _sse(r) -> list[dict]:
    return [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]


# ---------------- 切片本身 ----------------

def test_short_text_is_sent_whole():
    """「好的」这种两个字的话再切片就是抖动，没有可读性收益。"""
    assert _collect("好的") == ["好的"]
    assert _collect("请稍等我一分钟") == ["请稍等我一分钟"]


def test_long_text_is_split_without_losing_a_char(monkeypatch):
    monkeypatch.setattr(dispatcher, "TYPEWRITER_TOTAL", 0)   # 单测不等这 0.9 秒
    text = ("订单 SO20261106007 由云途承运（YT2601234567890），当前：运输中，预计 12-05 送达。"
            "轨迹：11-30 16:20 已出库；12-01 09:05 到达深圳转运中心。")
    pieces = _collect(text)
    assert len(pieces) > 3, pieces
    assert "".join(pieces) == text, "切片必须无损，否则客户看到的回答会缺字"
    assert all(pieces), "不许发空片"


def test_pieces_are_capped(monkeypatch):
    """片数封顶：一段 2000 字的回答切 500 片只是在烧 SSE 帧，观感并不会更「流式」。"""
    monkeypatch.setattr(dispatcher, "TYPEWRITER_TOTAL", 0)
    pieces = _collect("啊" * 2000)
    assert len(pieces) <= dispatcher.TYPEWRITER_MAX_PIECES + 1
    assert "".join(pieces) == "啊" * 2000


def test_total_duration_is_capped(monkeypatch):
    """补间不能把落库一起拖慢：不管多长，整段播完的时间都由总时长常量决定。"""
    seen = []
    real_sleep = asyncio.sleep

    async def fake_sleep(d):
        seen.append(d)
        await real_sleep(0)

    monkeypatch.setattr(dispatcher.asyncio, "sleep", fake_sleep)
    _collect("长" * 1000)
    assert sum(seen) <= dispatcher.TYPEWRITER_TOTAL + 0.05


# ---------------- 端到端：定稿文案也要多片 ----------------

@pytest.mark.parametrize("question", ["你好", "我要转人工"])
def test_final_answer_arrives_in_pieces(client, h, question):
    """定稿文案（闲聊 / 转人工兜底）在 SSE 里必须被切成多片。

    以前这里只有一条 token 事件，前端拿到就整段画出来 —— 客户看到的是「唰」一下。
    """
    evs = _sse(client.post("/chat", json={"content": question, "stream": True}, headers=h))
    tokens = [e["text"] for e in evs if e.get("event") == "token"]
    done = next(e for e in evs if e.get("event") == "done")

    assert len(tokens) > 1, f"「{question}」还是整段下发：{tokens}"
    # 拼起来必须与落库的那条回答逐字一致，否则前端显示的和历史记录会对不上
    msgs = client.get(f"/session/{done['session_id']}", headers=h).json()["messages"]
    assert "".join(tokens) == msgs[-1]["content"]


# ---------------- ReAct 循环：真流式 + 过渡语闸门 ----------------

def _face(state: dict) -> list[dict]:
    return state.get("stream_events") or []


def test_gate_holds_opening_until_it_knows_its_not_a_tool_turn():
    """攒不满首包就把字推出去，等于把过渡语留在了气泡里 —— 必须先压着。"""
    from app.agent.nodes.tools_node import _StreamGate

    st: dict = {}
    g = _StreamGate(st)
    for ch in "好的，请稍等":
        g.on_text(ch)
    assert _face(st) == [], "还没确认这轮说不说话，就把字推给前端了"
    assert g.finish() == "好的，请稍等"


def test_gate_starts_streaming_once_it_passes_hold():
    from app.agent.nodes.tools_node import _StreamGate

    st: dict = {}
    g = _StreamGate(st, hold=10)
    text = "订单 SO20261106007 由云途承运，正在运输途中。"
    for i in range(0, len(text), 3):
        g.on_text(text[i:i + 3])
    toks = [e for e in _face(st) if e["event"] == "token"]
    assert len(toks) > 1, f"过了首包还在整段压着：{toks}"
    assert "".join(e["text"] for e in toks) == text


def test_gate_drops_transition_line_when_tool_call_appears():
    """「我先帮您查一下」是过渡语，不是回答的一部分；但它可以当等待文案。"""
    from app.agent.nodes.tools_node import _StreamGate

    st: dict = {}
    g = _StreamGate(st)
    for ch in "我先帮您查一下":
        g.on_text(ch)
    g.on_tool()
    g.on_text("查到了，")           # tool_call 之后才冒出来的字同样不要
    assert g.finish() == ""
    evs = _face(st)
    assert [e["event"] for e in evs] == ["progress"], evs
    assert "我先帮您查一下" in evs[0]["text"]


def test_gate_asks_frontend_to_roll_back_overlong_transition():
    """过渡语超过首包长度时前半截已经推出去了：必须让前端撤回，否则正文多一段。"""
    from app.agent.nodes.tools_node import _StreamGate

    st: dict = {}
    g = _StreamGate(st, hold=6)
    for ch in "我先帮您查一下最近的订单":
        g.on_text(ch)
    assert [e for e in _face(st) if e["event"] == "token"], "前提没成立：这时应该已经在推流"
    g.on_tool()
    names = [e["event"] for e in _face(st)]
    assert "token_reset" in names, f"没让前端撤回：{names}"
    assert names.index("token_reset") < names.index("progress"), "先给等待文案再撤回，气泡会闪两下"
    assert "token" not in names[names.index("token_reset") + 1:], "撤回之后又冒字了"
    assert g.finish() == ""


class _FakeReAct:
    """按轮次回放的假模型：每轮 (文本, tool_calls)。"""
    def __init__(self, rounds):
        self.rounds = list(rounds)
        self.seen: list[list[dict]] = []

    async def chat_react(self, messages, tools=None, on_text=None, on_tool=None):
        from langchain_core.messages import AIMessage

        text, calls = self.rounds.pop(0)
        for i in range(0, len(text), 5):
            if on_text:
                on_text(text[i:i + 5])
        if calls and on_tool:
            on_tool()
        return AIMessage(content=text, tool_calls=calls)


def _run_tools(monkeypatch, rounds, intent="订单查询"):
    from app.agent.nodes import tools_node as mod
    from app.db.base import SessionLocal

    fake = _FakeReAct(rounds)
    monkeypatch.setattr(mod, "llm", fake)
    monkeypatch.setattr(mod.settings, "llm_mode", "online")
    st = {"session_id": "s-probe", "masked_input": "我的订单到哪了", "intent": intent,
          "message_id": 1, "history": [], "tool_calls": [], "trace": [], "user_id": None}
    with SessionLocal() as db:
        out = asyncio.run(mod.tools_node(st, {"configurable": {"db": db}}))
    return st, out, fake


def test_react_final_answer_streams_in_pieces(monkeypatch):
    """工具路径的最终回答必须逐片下发，而不是等模型说完再整段推。"""
    answer = ("订单 SO20261106007 目前由云途承运，正在运输途中，预计 12 月 5 日送达。"
              "您可以在订单详情里查看实时轨迹。")
    st, out, _ = _run_tools(monkeypatch, [(answer, [])])
    toks = [e["text"] for e in _face(st) if e["event"] == "token"]
    assert len(toks) > 3, f"工具路径还是整段下发：{toks}"
    assert "".join(toks) == out["answer"], "推给前端的和落库的必须逐字一致"


def test_react_transition_line_never_reaches_the_answer(monkeypatch):
    """模型先说过渡语再调工具：这句话不能留在正文里，否则回答变成两段。"""
    transition = "我先帮您查一下"
    answer = "您最近有三笔订单，其中 SO20261106007 正在运输途中，预计 12 月 5 日送达。"
    st, out, fake = _run_tools(monkeypatch, [
        (transition, [{"name": "not_a_tool", "args": {}, "id": "call_1"}]),
        (answer, []),
    ])
    assert len(fake.rounds) == 0, "第二轮没跑：工具调用之后应该继续循环"
    assert transition not in out["answer"], f"过渡语混进正文了：{out['answer']}"
    toks = [e["text"] for e in _face(st) if e["event"] == "token"]
    assert transition not in "".join(toks)
    assert "".join(toks) == out["answer"]
    prog = [e["text"] for e in _face(st) if e["event"] == "progress"]
    assert prog and transition in prog[0], f"过渡语被白白扔掉了：{prog}"


def test_online_chat_react_merges_streamed_tool_call_fragments(monkeypatch):
    """流式下 tool_calls 的 arguments 是被拆成多片推的，必须累加还原，否则参数是半截 JSON。"""
    from langchain_core.messages import AIMessageChunk

    from app.core.llm import OnlineLLM

    chunks = [
        AIMessageChunk(content="", tool_call_chunks=[{"name": "list_orders", "args": "",
                                                      "id": "call_1", "index": 0}]),
        AIMessageChunk(content="", tool_call_chunks=[{"name": None, "args": '{"limit": 3}',
                                                      "id": None, "index": 0}]),
        AIMessageChunk(content=""),
    ]

    class _Model:
        def bind_tools(self, tools):
            return self

        async def astream(self, messages):
            for c in chunks:
                yield c

    seen_text: list[str] = []
    seen_tool: list[int] = []

    llm = OnlineLLM.__new__(OnlineLLM)      # 绕开 __init__ 里的 embedding 客户端
    monkeypatch.setattr(llm, "_chat_model", lambda: _Model())
    ai = asyncio.run(llm.chat_react([{"role": "user", "content": "我的订单"}], tools=[],
                                    on_text=seen_text.append, on_tool=lambda: seen_tool.append(1)))
    assert seen_tool == [1], "tool_call 分片要触发且只触发一次判定"
    assert ai.tool_calls and ai.tool_calls[0]["name"] == "list_orders"
    assert ai.tool_calls[0]["args"] == {"limit": 3}, ai.tool_calls

