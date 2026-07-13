"""_should_use_rag 决策逻辑单测。"""

from __future__ import annotations

from app.api.routes.chat import _should_use_rag
from app.core.intent.recognizer import IntentResult
from app.models.schemas import ChatMessage, ChatRequest


def _payload(use_rag_value: bool | None) -> ChatRequest:
    return ChatRequest(
        messages=[ChatMessage(role="user", content="x")],
        use_rag=use_rag_value,
    )


def _intent(
    intent: str = "聊天",
    sub: str | None = None,
    conf: float = 0.5,
) -> IntentResult:
    return IntentResult(
        intent=intent,
        confidence=conf,
        slots={},
        sub_intent=sub,
        rationale="test",
    )


def test_explicit_true_overrides_intent():
    assert _should_use_rag(_payload(True), _intent("任务", conf=1.0)) is True
    assert _should_use_rag(_payload(True), _intent("聊天", conf=0.0)) is True


def test_explicit_false_overrides_intent():
    assert _should_use_rag(_payload(False), _intent("文档", conf=1.0)) is False
    assert _should_use_rag(_payload(False), _intent("问答", sub="知识问答", conf=1.0)) is False


def test_none_with_doc_intent_high_confidence_triggers_rag():
    assert _should_use_rag(_payload(None), _intent("文档", conf=0.46)) is True
    assert _should_use_rag(_payload(None), _intent("文档", conf=0.99)) is True


def test_none_with_doc_intent_low_confidence_skips_rag():
    assert _should_use_rag(_payload(None), _intent("文档", conf=0.45)) is False
    assert _should_use_rag(_payload(None), _intent("文档", conf=0.10)) is False


def test_none_with_knowledge_qa_high_confidence_triggers_rag():
    intent = _intent("问答", sub="知识问答", conf=0.56)
    assert _should_use_rag(_payload(None), intent) is True


def test_none_with_knowledge_qa_low_confidence_skips_rag():
    intent = _intent("问答", sub="知识问答", conf=0.55)
    assert _should_use_rag(_payload(None), intent) is False


def test_none_with_chitchat_skips_rag():
    assert _should_use_rag(_payload(None), _intent("任务", conf=1.0)) is False
    assert _should_use_rag(_payload(None), _intent("问答", sub="闲聊", conf=0.9)) is False


def test_none_with_knowledge_qa_but_wrong_subintent_skips():
    intent = _intent("问答", sub="闲聊", conf=1.0)
    assert _should_use_rag(_payload(None), intent) is False
