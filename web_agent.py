"""Streamlit 业务 Agent + 编排器 测试台。

两个调用模式:
- 业务 Agent: 调 /agents/{name}/invoke(走 BaseBusinessAgent 业务 ReAct 循环)
- 编排器:    调 /orchestrator/invoke(走 AgentOrchestrator,可选 react / plan_execute)

启动:
    uvicorn app.main:app --reload          # 一个终端
    streamlit run web_agent.py --server.port 8502   # 另一个终端
"""
from __future__ import annotations

import os

import httpx
import streamlit as st

API_BASE = os.environ.get("API_BASE", "http://127.0.0.1:8000/api/v1")
TIMEOUT = httpx.Timeout(connect=10.0, read=180.0, write=10.0, pool=10.0)

st.set_page_config(page_title="业务 Agent + 编排器 测试台", page_icon="🧪", layout="wide")

# ---------------------------------------------------------------------------
# 会话状态
# ---------------------------------------------------------------------------
if "agent_list" not in st.session_state:
    st.session_state.agent_list: list[dict] = []
if "current_agent" not in st.session_state:
    st.session_state.current_agent: str | None = None
if "history" not in st.session_state:
    # 每次 invoke 的完整响应,便于对比
    st.session_state.history: list[dict] = []
if "session_id" not in st.session_state:
    import uuid as _uuid

    st.session_state.session_id = f"web-agent-{_uuid.uuid4().hex[:8]}"
if "call_mode" not in st.session_state:
    st.session_state.call_mode: str = "业务 Agent"  # 业务 Agent | 编排器


# ---------------------------------------------------------------------------
# API 客户端
# ---------------------------------------------------------------------------
@st.cache_data(ttl=30, show_spinner=False)
def list_agents() -> list[dict]:
    try:
        r = httpx.get(f"{API_BASE}/agents", timeout=10)
        r.raise_for_status()
        return r.json().get("agents", [])
    except Exception as e:
        st.error(f"拉取 Agent 列表失败: {e}")
        return []


def get_agent_detail(name: str) -> dict | None:
    try:
        r = httpx.get(f"{API_BASE}/agents/{name}", timeout=10)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        st.error(f"拉取 Agent [{name}] 详情失败: {e}")
        return None


def invoke_agent(name: str, query: str, session_id: str) -> dict:
    r = httpx.post(
        f"{API_BASE}/agents/{name}/invoke",
        json={"query": query, "session_id": session_id},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json()


def invoke_orchestrator(
    query: str,
    session_id: str,
    mode: str,
    intent_payload: dict | None = None,
) -> dict:
    body: dict = {"query": query, "session_id": session_id, "mode": mode}
    if intent_payload is not None:
        body["intent"] = intent_payload
    r = httpx.post(
        f"{API_BASE}/orchestrator/invoke",
        json=body,
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json()


# ---------------------------------------------------------------------------
# 侧边栏:模式切换 + Agent 选择 + 元信息
# ---------------------------------------------------------------------------
with st.sidebar:
    st.header("🧪 调用配置")

    # ── 模式切换(radio)──
    st.session_state.call_mode = st.radio(
        "调用模式",
        ["业务 Agent", "编排器"],
        horizontal=True,
        help="业务 Agent = 走 BaseBusinessAgent(单个业务域);编排器 = 走 AgentOrchestrator(可聚合所有工具,支持 react/plan_execute)",
    )

    if st.session_state.call_mode == "业务 Agent":
        # 业务 Agent 模式:选 Agent
        if st.button("刷新 Agent 列表"):
            list_agents.clear()
        agents = list_agents()
        st.session_state.agent_list = agents

        if not agents:
            st.warning("未取到 Agent,请确认后端已启动且 OPENAI_API_KEY 已配置")
            st.stop()

        options = {f"{a['name']} · {a['display_name']}": a["name"] for a in agents}
        choice = st.selectbox("业务 Agent", list(options.keys()))
        selected_name = options[choice]
        st.session_state.current_agent = selected_name

        detail = get_agent_detail(selected_name) or {}
        desc = detail.get("description", "")
        if desc:
            st.caption(desc)

        tools = detail.get("tools", [])
        if tools:
            with st.expander(f"🔧 可用工具（{len(tools)}）", expanded=False):
                for t in tools:
                    st.markdown(f"- `{t}`")
        prompt_preview = detail.get("system_prompt_preview", "")
        if prompt_preview:
            with st.expander("📝 System Prompt 预览", expanded=False):
                st.code(prompt_preview, language="text")
    else:
        # 编排器模式:不挑 Agent,工具集 = HR + CS 全部
        st.caption(
            "编排器会把 HR + CS 两个业务 Agent 的工具聚合到一起,"
            "走 AgentOrchestrator 的 react / plan_execute 主循环。"
        )

    st.divider()
    st.text_input("session_id", key="session_id", help="同一 session_id 共享记忆")
    if st.button("🗑️ 清空测试历史"):
        st.session_state.history = []
        st.rerun()


# ---------------------------------------------------------------------------
# 主区域
# ---------------------------------------------------------------------------
st.title("🧪 业务 Agent + 编排器 测试台")
if st.session_state.call_mode == "业务 Agent":
    st.caption("走 `/agents/{name}/invoke` 真实 ReAct 链路,展示 answer / steps / evaluation 全量。")
else:
    st.caption("走 `/orchestrator/invoke`,展示 mode_used / degraded / events 流 / reflection。")

# 预设示例 query(按 Agent 分组)
PRESETS: dict[str, list[str]] = {
    "hr": [
        "帮我在后端组找一个 5 年 Python 经验的工程师",
        "列出后端组所有在招岗位",
        "帮我把张三安排到下周三下午 3 点的初试",
    ],
    "cs": [
        "我的订单 12345 怎么还没发货?",
        "我想退换货,流程是什么?",
        "人工客服",
    ],
}
# 编排器模式给一个跨业务场景的 preset
PRESETS_ORCH: list[str] = [
    "帮我在后端组找一个 Python 工程师,然后给他安排下周三的面试",
    "查一下订单 12345 的物流,同时给后端组张三发个面试通知",
]
presets: list[str] = []
if st.session_state.call_mode == "业务 Agent":
    presets = PRESETS.get(st.session_state.current_agent or "", [])
else:
    presets = PRESETS_ORCH

# ── 编排器模式:额外参数面板 ──
intent_payload: dict | None = None
orch_mode: str = "react"
if st.session_state.call_mode == "编排器":
    with st.expander("⚙️ 编排器参数(可选)", expanded=True):
        orch_mode = st.selectbox(
            "Mode",
            ["react", "plan_execute"],
            help="react = 单循环;plan_execute = 先规划再分步执行,失败可降级",
        )
        use_intent = st.checkbox("注入 IntentContext", value=False)
        if use_intent:
            ic1, ic2 = st.columns(2)
            with ic1:
                intent_name = st.text_input("intent", value="general")
                preferred_mode = st.selectbox(
                    "preferred_mode", ["(不指定)", "react", "plan_execute"]
                )
            with ic2:
                confidence = st.slider("confidence", 0.0, 1.0, 1.0)
                allowed_tools_raw = st.text_input(
                    "allowed_tools (逗号分隔,留空 = 全部)",
                    value="",
                )
            intent_payload = {
                "intent": intent_name,
                "confidence": confidence,
                "slots": {},
                "preferred_mode": None
                if preferred_mode == "(不指定)"
                else preferred_mode,
                "allowed_tools": [
                    x.strip() for x in allowed_tools_raw.split(",") if x.strip()
                ]
                or None,
            }

cols = st.columns([4, 1])
# text_area 不设 key,改用 value 参数(每次 rerun 由 preset_callback 控制)
# 原因:Streamlit 1.30+ 禁止 widget 实例化后修改对应的 st.session_state[key],
# 设 key 会让 preset / clear 写不进去
with cols[0]:
    query = st.text_area(
        "用户输入",
        height=90,
        placeholder="输入问题后点『运行』",
        value=st.session_state.get("_query_value", ""),
    )
with cols[1]:
    st.write("")
    st.write("")
    run = st.button("▶ 运行", use_container_width=True, type="primary", key="run_btn")
    clear = st.button("清空输入", use_container_width=True, key="clear_btn")


# 快速试用按钮:用 on_click callback 写 _query_value(避免 widget key 冲突)
def _apply_preset(p: str) -> None:
    st.session_state["_query_value"] = p


def _clear_query() -> None:
    st.session_state["_query_value"] = ""


if presets:
    st.caption("💡 快速试用:")
    pcols = st.columns(len(presets))
    for i, p in enumerate(presets):
        pcols[i].button(
            p, key=f"preset_{i}", use_container_width=True, on_click=_apply_preset, args=(p,)
        )

if clear:
    _clear_query()

# 表单提交
if run:
    if not (query or "").strip():
        st.warning("请输入问题")
    else:
        spinner_msg = "运行中…(最长 3 分钟)"
        if st.session_state.call_mode == "业务 Agent":
            spinner_msg = f"Agent [{st.session_state.current_agent}] 思考中…(最长 3 分钟)"
        else:
            spinner_msg = f"编排器 [{orch_mode}] 思考中…(最长 3 分钟)"
        with st.spinner(spinner_msg):
            try:
                if st.session_state.call_mode == "业务 Agent":
                    resp = invoke_agent(
                        st.session_state.current_agent,
                        query,
                        st.session_state.session_id,
                    )
                else:
                    resp = invoke_orchestrator(
                        query=query,
                        session_id=st.session_state.session_id,
                        mode=orch_mode,
                        intent_payload=intent_payload,
                    )
                st.session_state.history.insert(
                    0, {"query": query, "response": resp, "mode": st.session_state.call_mode}
                )
            except httpx.HTTPStatusError as e:
                st.error(f"HTTP {e.response.status_code}: {e.response.text}")
            except Exception as e:
                st.error(f"调用失败: {e}")


# ---------------------------------------------------------------------------
# 渲染最近一次响应(展开历史)
# ---------------------------------------------------------------------------
def render_biz_agent_response(q: str, r: dict, idx: int, total: int) -> None:
    """业务 Agent 模式的响应展示。"""
    with st.expander(
        f"#{total - idx}  [业务 Agent]  {q[:60]}{'…' if len(q) > 60 else ''}",
        expanded=(idx == 0),
    ):
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("意图", r.get("intent", "-"))
        c2.metric("成功", "✅" if r.get("success") else "❌")
        c3.metric("trace_id", r.get("trace_id", "-")[-12:] or "-")
        eval_ = r.get("evaluation") or {}
        score = eval_.get("score", "-")
        passed = eval_.get("passed")
        c4.metric(
            "评估分",
            f"{score}/100" if isinstance(score, int) else "-",
            delta="pass" if passed else ("fail" if passed is False else None),
            delta_color="normal" if passed else "inverse",
        )

        st.markdown("**🗨️ 最终答案**")
        st.markdown(r.get("answer") or "_(空)_")

        tools_used = r.get("tools_used") or []
        if tools_used:
            st.markdown("**🔧 工具调用**")
            st.code(" → ".join(tools_used), language="text")

        if r.get("error"):
            st.error(f"错误: {r['error']}")

        if eval_:
            with st.expander("📊 评估明细(8 维打分)", expanded=False):
                cols = st.columns(3)
                cols[0].write(f"**passed**: `{eval_.get('passed')}`")
                cols[1].write(f"**hard_failed**: `{eval_.get('hard_failed')}`")
                cols[2].write(f"**score**: `{eval_.get('score')}`")
                checks = eval_.get("checks") or []
                if checks:
                    st.markdown("**检查项**")
                    st.json(checks)
                suggestions = eval_.get("suggestions") or []
                if suggestions:
                    st.markdown("**改进建议**")
                    for s in suggestions:
                        st.markdown(f"- {s}")

        steps = r.get("steps") or []
        if steps:
            with st.expander(f"🪜 ReAct 步骤({len(steps)} 步)", expanded=(idx == 0)):
                for i, s in enumerate(steps, 1):
                    phase = s.get("phase") or s.get("subtask_id") or s.get("type") or "step"
                    with st.container(border=True):
                        st.markdown(f"**Step {i} · `{phase}`**")
                        st.json({k: v for k, v in s.items() if k not in ("ts",)})


def render_orchestrator_response(q: str, r: dict, idx: int, total: int) -> None:
    """编排器模式的响应展示。"""
    with st.expander(
        f"#{total - idx}  [编排器]  {q[:60]}{'…' if len(q) > 60 else ''}",
        expanded=(idx == 0),
    ):
        # 顶部元信息
        c1, c2, c3, c4, c5 = st.columns(5)
        mode_used = r.get("mode_used", "-")
        c1.metric("mode_used", mode_used)
        c2.metric("成功", "✅" if r.get("success") else "❌")
        c3.metric("降级", "⚠️ 是" if r.get("degraded") else "否")
        c4.metric("trace_id", (r.get("trace_id") or "-")[-12:] or "-")
        eval_ = r.get("evaluation") or {}
        score = eval_.get("score", "-")
        passed = eval_.get("passed")
        c5.metric(
            "评估分",
            f"{score}/100" if isinstance(score, int) else "-",
            delta="pass" if passed else ("fail" if passed is False else None),
            delta_color="normal" if passed else "inverse",
        )

        # intent
        intent = r.get("intent") or {}
        if intent:
            st.caption(
                f"intent: `{intent.get('intent', '-')}` · "
                f"conf: `{intent.get('confidence', '-')}` · "
                f"preferred: `{intent.get('preferred_mode') or '(未指定)'}` · "
                f"tools: `{intent.get('allowed_tools') or '(全部)'}`"
            )

        # 答案区
        st.markdown("**🗨️ 最终答案**")
        st.markdown(r.get("answer") or "_(空)_")

        # 错误
        if r.get("error"):
            st.error(f"错误: {r['error']}")

        # 评估明细
        if eval_:
            with st.expander("📊 评估明细(8 维打分)", expanded=False):
                cols = st.columns(3)
                cols[0].write(f"**passed**: `{eval_.get('passed')}`")
                cols[1].write(f"**hard_failed**: `{eval_.get('hard_failed')}`")
                cols[2].write(f"**score**: `{eval_.get('score')}`")
                checks = eval_.get("checks") or []
                if checks:
                    st.markdown("**检查项**")
                    st.json(checks)
                suggestions = eval_.get("suggestions") or []
                if suggestions:
                    st.markdown("**改进建议**")
                    for s in suggestions:
                        st.markdown(f"- {s}")

        # 反思
        refl = r.get("reflection")
        if refl:
            with st.expander("🪞 LLM 反思报告", expanded=False):
                rc1, rc2, rc3 = st.columns(3)
                rc1.metric("quality_score", refl.get("quality_score", "-"))
                rc2.metric("is_complete", "✅" if refl.get("is_complete") else "❌")
                rc3.metric(
                    "hallucination", "⚠️ 是" if refl.get("likely_hallucination") else "否"
                )
                if refl.get("summary"):
                    st.markdown(f"**Summary**: {refl['summary']}")
                if refl.get("completeness_notes"):
                    st.markdown(f"**完整性**: {refl['completeness_notes']}")
                reasons = refl.get("hallucination_reasons") or []
                if reasons:
                    st.markdown("**幻觉嫌疑点**")
                    for x in reasons:
                        st.markdown(f"- {x}")
                sugs = refl.get("suggestions") or []
                if sugs:
                    st.markdown("**改进建议**")
                    for s in sugs:
                        st.markdown(f"- {s}")
        else:
            with st.expander("🪞 LLM 反思报告", expanded=False):
                st.caption("(未启用,需在 Settings 里把 enable_reflection 设为 True)")

        # 事件流(编排器独有)
        events = r.get("events") or []
        if events:
            with st.expander(f"📡 编排器事件流({len(events)} 条)", expanded=False):
                # 用表格形式展示,比纯 JSON 更易读
                for i, e in enumerate(events, 1):
                    name = e.get("name", "?")
                    payload = e.get("payload") or {}
                    st.markdown(f"**{i}. `{name}`**")
                    st.json(payload)

        # 步骤流水
        steps = r.get("steps") or []
        if steps:
            with st.expander(f"🪜 步骤流水({len(steps)} 步)", expanded=(idx == 0)):
                for i, s in enumerate(steps, 1):
                    phase = s.get("phase") or s.get("subtask_id") or s.get("type") or "step"
                    with st.container(border=True):
                        st.markdown(f"**Step {i} · `{phase}`**")
                        st.json({k: v for k, v in s.items() if k not in ("ts",)})


if not st.session_state.history:
    st.info("👈 在上方输入问题,点『运行』查看真实 Agent 行为")
else:
    st.divider()
    st.subheader(f"📜 测试历史({len(st.session_state.history)} 条,最新在上)")

    for idx, item in enumerate(st.session_state.history):
        q = item["query"]
        r = item["response"]
        mode = item.get("mode", "业务 Agent")
        if mode == "业务 Agent":
            render_biz_agent_response(q, r, idx, len(st.session_state.history))
        else:
            render_orchestrator_response(q, r, idx, len(st.session_state.history))
