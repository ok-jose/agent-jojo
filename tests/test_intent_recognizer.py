"""IntentRecognizer 单元测试。

覆盖：
- 关键词命中归类正确（问答 / 任务 / 文档三大根意图与子意图）
- 置信度计算公式：0.45 + 0.12 * hits，上限 0.95
- 无关键词命中：问号 0.35、无问号 0.25
- 槽位数字提取（最多 5 个）
- 阈值控制 clarify 是否返回引导语
- 子意图与 rationale 字段填充
"""

from __future__ import annotations

import pytest

from app.core.intent.recognizer import IntentRecognizer, IntentResult

# ---------- 基础归类 ----------


async def test_recognize_knowledge_question() -> None:
    """'什么是 X' / '如何 Y' 应归类为 问答/知识问答。"""
    r = IntentRecognizer()
    for q in ["什么是 Python？", "如何使用 Docker", "为什么这样设计", "解释一下协程"]:
        result = await r.recognize(q)
        assert result.intent == "问答"
        assert result.sub_intent == "知识问答"


async def test_recognize_chitchat() -> None:
    """闲聊类关键词应归类为 问答/闲聊。"""
    r = IntentRecognizer()
    for q in ["你好", "谢谢", "再见"]:
        result = await r.recognize(q)
        assert result.intent == "问答"
        assert result.sub_intent == "闲聊"


async def test_recognize_search_task() -> None:
    """搜索类关键词应归类为 任务/搜索。"""
    r = IntentRecognizer()
    for q in ["搜索 Kubernetes", "帮我找一下文档", "查一下 GPT-4 价格"]:
        result = await r.recognize(q)
        assert result.intent == "任务"
        assert result.sub_intent == "搜索"


async def test_recognize_calc_task() -> None:
    """计算类关键词应归类为 任务/计算。"""
    r = IntentRecognizer()
    for q in ["计算 1+2", "10 加 20 等于多少", "算一下利润"]:
        result = await r.recognize(q)
        assert result.intent == "任务"
        assert result.sub_intent == "计算"


async def test_recognize_db_task() -> None:
    """SQL / 数据库关键词应归类为 任务/数据库。"""
    r = IntentRecognizer()
    for q in ["写一条 SQL", "查询 user 表", "统计一下订单"]:
        result = await r.recognize(q)
        assert result.intent == "任务"
        assert result.sub_intent == "数据库"


async def test_recognize_doc_upload() -> None:
    """文档上传类关键词应归类为 文档/上传。"""
    r = IntentRecognizer()
    for q in ["上传一份 PDF", "把这个文档传上来"]:
        result = await r.recognize(q)
        assert result.intent == "文档"
        assert result.sub_intent == "上传"


async def test_recognize_doc_summarize() -> None:
    """总结类关键词应归类为 文档/总结。"""
    r = IntentRecognizer()
    for q in ["总结一下", "摘要内容", "概括要点"]:
        result = await r.recognize(q)
        assert result.intent == "文档"
        assert result.sub_intent == "总结"


# ---------- 置信度公式 ----------


async def test_confidence_single_hit() -> None:
    """单关键词命中时，置信度应为 0.45 + 0.12*1 = 0.57。"""
    r = IntentRecognizer()
    result = await r.recognize("你好")  # '你好' 仅命中闲聊 1 次
    assert result.confidence == pytest.approx(0.57)


async def test_confidence_multiple_hits() -> None:
    """多次关键词命中应叠加，置信度更高。"""
    r = IntentRecognizer()
    result = await r.recognize("什么 为什么 如何 解释")  # 知识问答 4 次命中
    assert result.confidence == pytest.approx(0.45 + 0.12 * 4)


async def test_confidence_capped_at_095() -> None:
    """命中次数再多，置信度上限是 0.95。"""
    r = IntentRecognizer()
    # 知识问答有 5 个关键词，全部命中
    result = await r.recognize("什么 为什么 如何 解释 含义")
    assert result.confidence == pytest.approx(min(0.95, 0.45 + 0.12 * 5))
    assert result.confidence == pytest.approx(0.95)


async def test_confidence_no_match_no_question_mark() -> None:
    """无关键词命中且无问号时，置信度应为 0.25。"""
    r = IntentRecognizer()
    result = await r.recognize("完全无关的句子")
    assert result.confidence == pytest.approx(0.25)
    # 弱规则仍归类到知识问答
    assert result.intent == "问答"
    assert result.sub_intent == "知识问答"


async def test_confidence_no_match_with_question_mark() -> None:
    """无关键词命中但带问号时，置信度应为 0.35。"""
    r = IntentRecognizer()
    result = await r.recognize("这个事儿能成吗？")
    assert result.confidence == pytest.approx(0.35)


# ---------- 槽位提取 ----------


async def test_slots_extract_integers() -> None:
    """query 中出现的整数应被提取到 slots['numbers']。"""
    r = IntentRecognizer()
    result = await r.recognize("计算 1 加 2 等于多少")
    assert result.slots == {"numbers": ["1", "2"]}


async def test_slots_extract_floats() -> None:
    """query 中的浮点数也应被识别。"""
    r = IntentRecognizer()
    result = await r.recognize("计算 3.14 加 2.71")
    assert result.slots.get("numbers") == ["3.14", "2.71"]


async def test_slots_regex_does_not_capture_sign_only() -> None:
    r"""现有实现不解析负号（regex 不支持），确认行为以便后续改造时回退。

    注：recognizer.py 的 regex 是 r"[-+]?\d*\.\d+|\d+"，第二个分支 ``\d+`` 不含符号，
    所以 "-5" 会被切成 ["5"]，负号被丢弃。本测试断言这个行为（防止静默改坏）。
    """
    r = IntentRecognizer()
    result = await r.recognize("温度 -5 度加上 10 等于多少")
    nums = result.slots.get("numbers", [])
    # "-5" 不会被整段匹配为 "-5"，而是只匹配 "5"
    assert "5" in nums
    assert "10" in nums
    # 整段 "-5" 不应被保留
    assert "-5" not in nums


async def test_slots_capped_at_five() -> None:
    """numbers 槽位最多保留 5 个数字。"""
    r = IntentRecognizer()
    result = await r.recognize("1 2 3 4 5 6 7 8 9")
    assert result.slots.get("numbers") == ["1", "2", "3", "4", "5"]


async def test_slots_empty_when_no_numbers() -> None:
    """无数字时 slots 应为空 dict。"""
    r = IntentRecognizer()
    result = await r.recognize("你好")
    assert result.slots == {}


# ---------- 阈值与 clarify ----------


async def test_clarify_returns_empty_when_confident() -> None:
    """置信度 ≥ 阈值时，clarify 应返回空串。"""
    r = IntentRecognizer(confidence_threshold=0.55)
    result = await r.recognize("什么是 X？")  # conf = 0.57
    assert result.confidence >= r.confidence_threshold
    msg = await r.clarify("什么是 X？", result)
    assert msg == ""


async def test_clarify_returns_message_when_low_confidence() -> None:
    """置信度 < 阈值时，clarify 应返回澄清引导。"""
    r = IntentRecognizer(confidence_threshold=0.9)  # 阈值调高，几乎全触发
    result = await r.recognize("你好")  # conf = 0.57
    assert result.confidence < r.confidence_threshold
    msg = await r.clarify("你好", result)
    assert msg != ""
    assert "不太确定" in msg
    assert "0.57" in msg


async def test_clarify_includes_intent_label() -> None:
    """澄清消息应包含当前意图标签，方便用户确认。"""
    r = IntentRecognizer(confidence_threshold=0.99)
    result = await r.recognize("完全无关")
    msg = await r.clarify("完全无关", result)
    assert "问答" in msg


# ---------- rationale / 字段完整性 ----------


async def test_result_has_rationale_on_keyword_match() -> None:
    """关键词命中时，rationale 应包含命中次数与意图。"""
    r = IntentRecognizer()
    result = await r.recognize("什么是 X")
    assert "关键词命中" in result.rationale
    assert "问答" in result.rationale


async def test_result_has_rationale_on_no_match() -> None:
    """无命中时，rationale 应解释为弱规则推断。"""
    r = IntentRecognizer()
    result = await r.recognize("hello world")
    assert "弱规则" in result.rationale or "未命中" in result.rationale


def test_intent_result_confidence_bounds() -> None:
    """IntentResult.confidence 受 Pydantic 约束在 [0, 1]。"""
    with pytest.raises(Exception):  # ValidationError
        IntentResult(intent="x", confidence=1.5)
    with pytest.raises(Exception):
        IntentResult(intent="x", confidence=-0.1)


def test_custom_threshold_is_honored() -> None:
    """构造时可自定义阈值，confidence_threshold 属性应原样返回。"""
    r = IntentRecognizer(confidence_threshold=0.8)
    assert r.confidence_threshold == 0.8
