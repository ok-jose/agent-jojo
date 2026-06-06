"""ChatRequest 校验边界测试。

覆盖：
- messages 至少 1 条
- max_tokens 在 [1, 8192]
- temperature 在 [0, 2]
- 默认值与可选字段
- ChatMessage 必填字段
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.models.schemas import ChatMessage, ChatRequest


def _valid_messages() -> list[ChatMessage]:
    return [ChatMessage(role="user", content="hi")]


# ---------- 正常路径 ----------


def test_chat_request_minimal_valid() -> None:
    """只填 messages 也能通过校验，其它字段取默认值。"""
    req = ChatRequest(messages=_valid_messages())
    assert req.messages[0].role == "user"
    assert req.messages[0].content == "hi"
    assert req.model is None
    assert req.temperature == 0.7
    assert req.max_tokens is None
    assert req.conversation_id is None


def test_chat_request_full_valid() -> None:
    """所有字段都填合法值时应通过。"""
    req = ChatRequest(
        messages=[
            ChatMessage(role="system", content="你是助手"),
            ChatMessage(role="user", content="你好"),
        ],
        model="deepseek-chat",
        temperature=0.5,
        max_tokens=2048,
        conversation_id="conv-001",
    )
    assert req.model == "deepseek-chat"
    assert req.temperature == 0.5
    assert req.max_tokens == 2048
    assert req.conversation_id == "conv-001"


def test_chat_message_required_fields() -> None:
    """ChatMessage 必须同时提供 role 和 content。"""
    m = ChatMessage(role="user", content="hi")
    assert m.role == "user"
    assert m.content == "hi"


# ---------- messages 长度 ----------


def test_chat_request_rejects_empty_messages() -> None:
    """空 messages 列表应被 Pydantic 拒绝（min_length=1）。"""
    with pytest.raises(ValidationError) as exc_info:
        ChatRequest(messages=[])
    err = exc_info.value.errors()[0]
    assert err["type"] == "too_short"
    assert "messages" in err["loc"]


# ---------- max_tokens 边界 ----------


def test_chat_request_rejects_max_tokens_above_8192() -> None:
    """max_tokens > 8192 应被 Pydantic 拒绝，防止单请求撞 TPM 上限。"""
    with pytest.raises(ValidationError) as exc_info:
        ChatRequest(messages=_valid_messages(), max_tokens=8193)
    err = exc_info.value.errors()[0]
    assert err["type"] == "less_than_equal"


def test_chat_request_accepts_max_tokens_8192_boundary() -> None:
    """max_tokens=8192 是合法上限。"""
    req = ChatRequest(messages=_valid_messages(), max_tokens=8192)
    assert req.max_tokens == 8192


def test_chat_request_accepts_max_tokens_1_boundary() -> None:
    """max_tokens=1 是合法下限。"""
    req = ChatRequest(messages=_valid_messages(), max_tokens=1)
    assert req.max_tokens == 1


def test_chat_request_rejects_max_tokens_zero() -> None:
    """max_tokens=0 应被拒绝（ge=1）。"""
    with pytest.raises(ValidationError) as exc_info:
        ChatRequest(messages=_valid_messages(), max_tokens=0)
    err = exc_info.value.errors()[0]
    assert err["type"] == "greater_than_equal"


def test_chat_request_rejects_max_tokens_negative() -> None:
    """max_tokens 负数也应被拒绝。"""
    with pytest.raises(ValidationError):
        ChatRequest(messages=_valid_messages(), max_tokens=-1)


def test_chat_request_max_tokens_default_none() -> None:
    """未指定 max_tokens 时，默认 None（不限）。"""
    req = ChatRequest(messages=_valid_messages())
    assert req.max_tokens is None


# ---------- temperature 边界 ----------


def test_chat_request_rejects_temperature_above_2() -> None:
    """temperature > 2.0 应被 Pydantic 拒绝。"""
    with pytest.raises(ValidationError) as exc_info:
        ChatRequest(messages=_valid_messages(), temperature=2.1)
    err = exc_info.value.errors()[0]
    assert err["type"] == "less_than_equal"


def test_chat_request_accepts_temperature_2_boundary() -> None:
    """temperature=2.0 是合法上限。"""
    req = ChatRequest(messages=_valid_messages(), temperature=2.0)
    assert req.temperature == 2.0


def test_chat_request_accepts_temperature_0_boundary() -> None:
    """temperature=0.0 是合法下限（greedy 解码）。"""
    req = ChatRequest(messages=_valid_messages(), temperature=0.0)
    assert req.temperature == 0.0


def test_chat_request_rejects_temperature_negative() -> None:
    """temperature 负数应被拒绝。"""
    with pytest.raises(ValidationError) as exc_info:
        ChatRequest(messages=_valid_messages(), temperature=-0.1)
    err = exc_info.value.errors()[0]
    assert err["type"] == "greater_than_equal"


def test_chat_request_temperature_default() -> None:
    """未指定 temperature 时，默认 0.7。"""
    req = ChatRequest(messages=_valid_messages())
    assert req.temperature == 0.7


# ---------- 其它可选字段 ----------


def test_chat_request_model_optional() -> None:
    """model 字段可缺省，为 None。"""
    req = ChatRequest(messages=_valid_messages())
    assert req.model is None
    req2 = ChatRequest(messages=_valid_messages(), model=None)
    assert req2.model is None
