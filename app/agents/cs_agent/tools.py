"""客服 Agent 工具集（业务侧）。

每个工具都是 BaseTool 子类，业务逻辑用 mock 数据演示。
真实场景里换成查订单库/工单系统/物流 API 即可。
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from app.core.tools.base import BaseTool, ToolParameter

# ---------------------------------------------------------------------------
# Mock 数据池（真实场景换成 DB/API 即可）
# ---------------------------------------------------------------------------
_MOCK_ORDERS: dict[str, dict[str, Any]] = {
    "12345": {
        "order_id": "12345",
        "user_id": "u_001",
        "items": [{"name": "蓝牙耳机", "qty": 1, "price": 299.0}],
        "status": "已发货",
        "shipped_at": "2026-06-09",
        "carrier": "顺丰",
        "tracking_no": "SF1234567890",
        "eta": "2026-06-12",
    },
    "67890": {
        "order_id": "67890",
        "user_id": "u_002",
        "items": [{"name": "机械键盘", "qty": 1, "price": 899.0}],
        "status": "已支付，待发货",
        "eta": "2026-06-13",
    },
}

_MOCK_FAQS: dict[str, str] = {
    "退货": "支持 7 天无理由退货，请保持包装完整；登录账户 → 我的订单 → 申请售后。",
    "换货": "商品有质量问题 15 天内可换货；非质量问题需保持原包装。",
    "发票": "电子发票在发货后 1-3 个工作日开具，请到订单详情页下载。",
    "物流": "工作日 16:00 前的订单当天发货；周末及节假日顺延 1 个工作日。",
    "支付": "支持微信、支付宝、银行卡。支付失败时钱款会在 24 小时内原路退回。",
    "会员": "普通会员累计消费 1 元 = 1 积分；银卡享 9.5 折；金卡享 9 折。",
}


def _today_str() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# 工具 1: 查订单
# ---------------------------------------------------------------------------
class LookupOrderTool(BaseTool):
    """根据订单号查询订单状态、物流与预计送达。"""

    name = "lookup_order"
    description = "查询订单详情：状态、发货时间、物流公司、预计送达（ETA）。"

    def __init__(self) -> None:
        super().__init__()
        self.parameters = [
            ToolParameter(
                name="order_id",
                type="string",
                description="订单号（数字或字母数字混合）",
                required=True,
            ),
        ]

    async def execute(self, **kwargs: Any) -> str:
        # 兼容多种字段名：order_id / order_number / orderId
        order_id: str = str(
            kwargs.get("order_id")
            or kwargs.get("order_number")
            or kwargs.get("orderId")
            or ""
        ).strip()
        if not order_id:
            return "错误: order_id 不能为空。"

        # 宽松匹配：取数字部分
        m = re.search(r"\d{4,}", order_id)
        key = m.group(0) if m else order_id
        order = _MOCK_ORDERS.get(key)
        if order is None:
            return (
                f"未找到订单号 [{order_id}] 的记录。\n"
                f"请用户确认订单号是否正确（常见 5 位数字）。"
            )

        items = ", ".join(f"{it['name']}×{it['qty']}" for it in order["items"])
        lines = [
            f"订单 {order['order_id']}",
            f"商品: {items}",
            f"状态: {order['status']}",
        ]
        if "shipped_at" in order:
            lines.append(f"发货时间: {order['shipped_at']}")
            carrier = order.get("carrier", "-")
            tracking = order.get("tracking_no", "")
            lines.append(f"物流: {carrier} {tracking}".strip())
        if "eta" in order:
            lines.append(f"预计送达: {order['eta']}（今天 {_today_str()}）")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# 工具 2: 取消/修改订单（mock）
# ---------------------------------------------------------------------------
class ModifyOrderTool(BaseTool):
    """取消或修改未发货订单（mock：只回执确认，不真改）。"""

    name = "modify_order"
    description = (
        "对订单执行取消或修改地址操作。参数 order_id 为订单号，"
        "action 为 'cancel' 或 'update_address'，address 仅 update_address 时需要。"
    )

    def __init__(self) -> None:
        super().__init__()
        self.parameters = [
            ToolParameter(name="order_id", type="string", description="订单号", required=True),
            ToolParameter(
                name="action",
                type="string",
                description="操作类型：cancel（取消）/ update_address（改地址）",
                required=True,
            ),
            ToolParameter(
                name="address",
                type="string",
                description="新地址（仅 update_address 时需要）",
                required=False,
            ),
        ]

    async def execute(self, **kwargs: Any) -> str:
        order_id: str = str(
            kwargs.get("order_id")
            or kwargs.get("order_number")
            or kwargs.get("orderId")
            or ""
        ).strip()
        action: str = str(
            kwargs.get("action")
            or kwargs.get("op")
            or ""
        ).strip()
        address: str = str(
            kwargs.get("address")
            or kwargs.get("new_address")
            or ""
        ).strip()

        if not order_id or not action:
            return "错误: order_id 和 action 都不能为空。"

        m = re.search(r"\d{4,}", order_id)
        key = m.group(0) if m else order_id
        order = _MOCK_ORDERS.get(key)
        if order is None:
            return f"未找到订单 [{order_id}]。"

        if action == "cancel":
            if "已发货" in order["status"]:
                return (
                    f"订单 [{order_id}] 已发货，无法直接取消。"
                    f"建议走退货流程：保持包装完整，7 天内申请售后。"
                )
            order["status"] = "已取消（待退款）"
            return f"✅ 订单 [{order_id}] 已取消，退款将在 1-3 个工作日原路返回。"

        if action == "update_address":
            if "已发货" in order["status"]:
                return (
                    f"订单 [{order_id}] 已发货，地址无法在线修改。"
                    f"请联系 {order.get('carrier', '物流公司')} 客服拦截/改派。"
                )
            if not address:
                return "错误: update_address 操作必须提供新地址。"

            order["status"] = f"已改地址 → {address[:20]}"
            return f"✅ 订单 [{order_id}] 地址已更新为: {address}"

        return f"未知 action: {action}。仅支持 cancel / update_address。"


# ---------------------------------------------------------------------------
# 工具 3: FAQ 知识库（mock 关键词匹配）
# ---------------------------------------------------------------------------
class FAQTool(BaseTool):
    """从公司政策/常见问题知识库中检索答案（mock：关键词匹配）。"""

    name = "faq_lookup"
    description = (
        "查询公司政策与常见问题（退货、换货、发票、物流、支付、会员等）。"
        "参数 topic 为问题关键词。"
    )

    def __init__(self) -> None:
        super().__init__()
        self.parameters = [
            ToolParameter(
                name="topic",
                type="string",
                description="问题关键词，如'退货'、'发票'、'物流'、'会员'",
                required=True,
            ),
        ]

    async def execute(self, **kwargs: Any) -> str:
        topic: str = str(kwargs.get("topic", "")).strip()
        if not topic:
            return "错误: topic 不能为空。"

        # 关键词命中
        for key, answer in _MOCK_FAQS.items():
            if key in topic:
                return f"[{key}] {answer}"

        # 兜底：列出全部 topic
        topics = " / ".join(_MOCK_FAQS.keys())
        return (
            f"未匹配到 [{topic}] 的标准答案。\n"
            f"可尝试这些 topic: {topics}\n"
            f"如仍未解决，请转人工客服。"
        )


# ---------------------------------------------------------------------------
# 工具 4: 转人工
# ---------------------------------------------------------------------------
class EscalateTool(BaseTool):
    """将会话升级到人工客服（mock：记录工单）。"""

    name = "escalate_to_human"
    description = (
        "将会话转接给人工客服，参数 reason 为转接原因。"
        "在用户明确要求人工、情绪激动或问题超出机器人能力时使用。"
    )

    def __init__(self) -> None:
        super().__init__()
        self.parameters = [
            ToolParameter(
                name="reason",
                type="string",
                description="转接原因（用户原话或简要总结）",
                required=True,
            ),
        ]

    async def execute(self, **kwargs: Any) -> str:
        reason: str = str(kwargs.get("reason", "")).strip() or "未提供原因"
        ticket_id = f"TCK-{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}"
        return (
            f"✅ 已创建工单 {ticket_id}，预计 5 分钟内人工客服接入。\n"
            f"原因: {reason}\n"
            f"如需加急，请回复「紧急」。"
        )


# ---------------------------------------------------------------------------
# 工厂
# ---------------------------------------------------------------------------
def build_cs_tools() -> list[BaseTool]:
    """注册客服 Agent 所需的全部工具。"""
    return [
        LookupOrderTool(),
        ModifyOrderTool(),
        FAQTool(),
        EscalateTool(),
    ]
