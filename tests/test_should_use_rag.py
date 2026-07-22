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


def test_none_with_doc_intent_low_confidence_triggers_rag():
    # commit new gate: 文档意图 (任何 conf) 默认触发 RAG，
    # 之前的阈值 0.45 把 conf=0.45 / 0.10 这种 base-only case 排除掉，
    # 改成接近 0 都试让意图信号有"加分项"角色而不是"门"。
    assert _should_use_rag(_payload(None), _intent("文档", conf=0.45)) is True
    assert _should_use_rag(_payload(None), _intent("文档", conf=0.10)) is True


def test_none_with_knowledge_qa_high_confidence_triggers_rag():
    intent = _intent("问答", sub="知识问答", conf=0.56)
    assert _should_use_rag(_payload(None), intent) is True


def test_none_with_knowledge_qa_low_confidence_triggers_rag():
    # commit new gate: 知识问答 (conf>=0.55) 全试；不再因低 conf 而 skip
    intent = _intent("问答", sub="知识问答", conf=0.55)
    assert _should_use_rag(_payload(None), intent) is True


def test_none_with_chitchat_or_task_skips_rag_only_when_subintent_is_chitchat():
    # 之前 commit 7c21bc0 设计：意图不是 "知识问答" 全部不试
    # 现 commit new gate：默认全试 RAG；只有"问答 sub=闲聊"（闲聊客套）
    # 且 conf > 0.5 才跳过 —— 避免打招呼也耗 150ms
    # 任务 / 计算 / 闲聊非强信号 都试 RAG
    assert _should_use_rag(_payload(None), _intent("任务", conf=1.0)) is True
    # 必须是 (intent="问答" + sub="闲聊" + conf>0.5) 才 skip
    assert _should_use_rag(_payload(None), _intent("问答", sub="闲聊", conf=0.9)) is False
    # 高 conf 但 sub 不是闲聊 → 还是试（比如"嗯"这种问候）
    assert _should_use_rag(_payload(None), _intent("问答", sub="闲聊", conf=0.4)) is True


def test_none_with_knowledge_qa_but_wrong_subintent_skips():
    intent = _intent("问答", sub="闲聊", conf=1.0)
    assert _should_use_rag(_payload(None), intent) is False
