"""Streamlit 页面：可观测 Trace 看板（Stage 3）。

4 个 tab：
1. 实时总览（Overview）—— KPI 卡片 + 趋势 + 最新 trace
2. Trace 列表（List）—— 完整表格 + 过滤
3. Trace 详情（Detail）—— span 树 + 时间线 + 属性 + events
4. 统计看板（Stats）—— cost/latency 趋势 + 模型/失败分布

数据源：直接连 SQLite trace DB（默认 /tmp/agent_jojo_traces.db）
        也支持通过环境变量 TRACE_DATABASE_URL 切到 PG。

为什么不用 FastAPI：看板独立部署（不需要 backend 跑着也能看历史 trace）。
"""

from __future__ import annotations

import os
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

# ────────────────────────────────────────────────────────────
# 配置 + 资源缓存
# ────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="Trace 看板 · agent-jojo",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

DEFAULT_DB_PATH = "/tmp/agent_jojo_traces.db"
DB_URL = os.environ.get("TRACE_DATABASE_URL", f"sqlite+aiosqlite:///{DEFAULT_DB_PATH}")


@st.cache_resource
def get_db_path() -> str:
    """从 SQLAlchemy URL 提取 SQLite 文件路径。"""
    if DB_URL.startswith("sqlite"):
        # sqlite+aiosqlite:////tmp/foo.db → /tmp/foo.db
        return DB_URL.split("///", 1)[-1]
    return DEFAULT_DB_PATH


@st.cache_resource
def get_sqlite_conn() -> sqlite3.Connection:
    """SQLite 直连（看板只读，避免 SQLAlchemy 异步复杂度）。"""
    db_path = get_db_path()
    if not Path(db_path).exists():
        st.error(
            f"❌ Trace DB 不存在：`{db_path}`\n\n"
            "请先启动 FastAPI 跑 chat，让 trace flusher 写入数据。"
        )
        st.stop()
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def query(sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    """同步查询 SQLite，返回 list[dict]。"""
    conn = get_sqlite_conn()
    cur = conn.execute(sql, params)
    return [dict(row) for row in cur.fetchall()]


# ────────────────────────────────────────────────────────────
# 页面标题 + 侧栏
# ────────────────────────────────────────────────────────────
st.title("📊 可观测 Trace 看板")
st.caption(
    f"数据源：`{get_db_path()}` · tracer = OTel-style span tree · 4 tabs：总览 / 列表 / 详情 / 统计"
)

with st.sidebar:
    st.header("⚙️ 配置")
    st.text(f"DB: {get_db_path()}")
    refresh = st.button("🔄 刷新数据", use_container_width=True)
    if refresh:
        st.cache_resource.clear()
        st.rerun()

    # 自动刷新开关
    auto_refresh = st.toggle("自动刷新（10s）", value=False)
    if auto_refresh:
        import time as _t

        _t.sleep(10)
        st.rerun()


# ────────────────────────────────────────────────────────────
# 4 个 tab
# ────────────────────────────────────────────────────────────
tab_overview, tab_list, tab_detail, tab_stats = st.tabs(
    ["🌐 实时总览", "📋 Trace 列表", "🔍 Trace 详情", "📈 统计看板"]
)

# 公共 helper：拿所有 trace
ALL_TRACES = query(
    "SELECT trace_id, created_at, agent_name, status, total_cost_usd, "
    "total_tokens, total_latency_ms, error_summary "
    "FROM trace_records ORDER BY created_at DESC"
)


# ══════════════════════════════════════════════════════════════
# Tab 1: 实时总览
# ══════════════════════════════════════════════════════════════
with tab_overview:
    st.subheader("🌐 实时总览")

    if not ALL_TRACES:
        st.info("📭 暂无 trace 数据，先跑几次 chat 试试！")
    else:
        # KPI 卡片
        total = len(ALL_TRACES)
        success_n = sum(1 for t in ALL_TRACES if t["status"] == "success")
        degraded_n = sum(1 for t in ALL_TRACES if t["status"] == "degraded")
        failed_n = sum(1 for t in ALL_TRACES if t["status"] == "failed")
        success_rate = (success_n + degraded_n) / total if total > 0 else 0
        total_cost = sum(t["total_cost_usd"] or 0 for t in ALL_TRACES)
        total_tokens = sum(t["total_tokens"] or 0 for t in ALL_TRACES)
        latencies = [t["total_latency_ms"] or 0 for t in ALL_TRACES if t["total_latency_ms"]]
        p50 = sorted(latencies)[len(latencies) // 2] if latencies else 0
        p99 = (
            sorted(latencies)[int(len(latencies) * 0.99)]
            if latencies and len(latencies) > 1
            else (latencies[0] if latencies else 0)
        )

        k1, k2, k3, k4, k5 = st.columns(5)
        k1.metric("📦 总 trace", total)
        k2.metric(
            "✅ 成功率",
            f"{success_rate:.1%}",
            f"success={success_n} degraded={degraded_n} failed={failed_n}",
        )
        k3.metric("💰 总 cost", f"¥{total_cost:.6f}")
        k4.metric("🎯 总 tokens", f"{total_tokens:,}")
        k5.metric("⚡ P99 latency", f"{p99}ms", f"P50={p50}ms")

        # 趋势图（按小时）
        st.markdown("### 📈 最近 24 小时 trace 数量")
        df_all = pd.DataFrame(ALL_TRACES)
        df_all["created_at"] = pd.to_datetime(df_all["created_at"])
        df_all["hour"] = df_all["created_at"].dt.floor("h")
        hourly = df_all.groupby(["hour", "status"]).size().unstack(fill_value=0)
        if not hourly.empty:
            st.bar_chart(hourly, height=240)

        # 最近 10 条
        st.markdown("### 📋 最近 10 条 trace")
        recent_10 = ALL_TRACES[:10]
        st.dataframe(
            pd.DataFrame(recent_10)[
                [
                    "trace_id",
                    "created_at",
                    "status",
                    "total_tokens",
                    "total_cost_usd",
                    "total_latency_ms",
                ]
            ],
            use_container_width=True,
            hide_index=True,
        )


# ══════════════════════════════════════════════════════════════
# Tab 2: Trace 列表
# ══════════════════════════════════════════════════════════════
with tab_list:
    st.subheader("📋 Trace 列表")

    if not ALL_TRACES:
        st.info("📭 暂无 trace")
    else:
        # 过滤
        col1, col2, col3 = st.columns(3)
        with col1:
            statuses = sorted({t["status"] for t in ALL_TRACES})
            sel_status = st.multiselect("按 status 过滤", statuses, default=statuses)
        with col2:
            agents = sorted({t["agent_name"] for t in ALL_TRACES if t["agent_name"]})
            sel_agent = st.multiselect("按 agent 过滤", agents, default=agents if agents else None)
        with col3:
            trace_ids = [t["trace_id"] for t in ALL_TRACES]
            sel_trace = st.selectbox(
                "跳到详情（Tab 3 自动选中）", ["（不选）"] + trace_ids, index=0
            )

        # 应用过滤
        filtered = [t for t in ALL_TRACES if t["status"] in sel_status]
        if sel_agent:
            filtered = [t for t in filtered if t["agent_name"] in sel_agent]

        st.caption(f"过滤后 {len(filtered)} 条 / 共 {len(ALL_TRACES)} 条")

        # 表格
        df = pd.DataFrame(filtered)
        df["成本 (¥)"] = df["total_cost_usd"].apply(lambda x: f"{x:.6f}" if x else "-")
        df["延迟 (ms)"] = df["total_latency_ms"]

        st.dataframe(
            df[
                [
                    "trace_id",
                    "created_at",
                    "agent_name",
                    "status",
                    "total_tokens",
                    "成本 (¥)",
                    "延迟 (ms)",
                    "error_summary",
                ]
            ],
            use_container_width=True,
            hide_index=True,
            column_config={
                "trace_id": st.column_config.TextColumn("trace_id", width="medium"),
                "status": st.column_config.TextColumn("status", width="small"),
            },
        )

        if sel_trace and sel_trace != "（不选）":
            st.session_state["selected_trace_id"] = sel_trace
            st.info(f"👉 已选中 `{sel_trace}`，切到 Tab 3 查看详情")


# ══════════════════════════════════════════════════════════════
# Tab 3: Trace 详情
# ══════════════════════════════════════════════════════════════
with tab_detail:
    st.subheader("🔍 Trace 详情")

    if not ALL_TRACES:
        st.info("📭 暂无 trace")
    else:
        # 选 trace（默认最近一条 / 或从 Tab 2 跳转的）
        default_idx = 0
        if "selected_trace_id" in st.session_state:
            for i, t in enumerate(ALL_TRACES):
                if t["trace_id"] == st.session_state["selected_trace_id"]:
                    default_idx = i
                    break

        trace_ids = [t["trace_id"] for t in ALL_TRACES]
        sel = st.selectbox("选择 trace_id", trace_ids, index=default_idx, key="detail_select")

        # 查 spans
        spans = query(
            "SELECT span_id, parent_span_id, operation, start_time, end_time, "
            "attributes, error FROM trace_spans "
            "WHERE trace_id = ? ORDER BY start_time",
            (sel,),
        )

        if not spans:
            st.warning(f"trace_id={sel} 没找到 span")
        else:
            # 头部信息
            head = next(t for t in ALL_TRACES if t["trace_id"] == sel)
            h1, h2, h3, h4 = st.columns(4)
            h1.metric("status", head["status"])
            h2.metric("cost", f"¥{head['total_cost_usd']:.6f}")
            h3.metric("tokens", head["total_tokens"])
            h4.metric("latency (ms)", head["total_latency_ms"])

            if head["error_summary"]:
                st.error(f"❌ {head['error_summary']}")

            # 树形视图 + 时间线
            view_mode = st.radio(
                "视图模式",
                ["🌳 Span 树", "⏱ 时间线"],
                horizontal=True,
            )

            # 拿每个 span 的 events
            span_ids = [s["span_id"] for s in spans]
            events_by_span: dict[str, list[dict]] = defaultdict(list)
            if span_ids:
                placeholders = ",".join("?" * len(span_ids))
                ev_rows = query(
                    f"SELECT span_id, name, timestamp, attributes FROM trace_span_events "
                    f"WHERE span_id IN ({placeholders}) ORDER BY timestamp",
                    tuple(span_ids),
                )
                for ev in ev_rows:
                    events_by_span[ev["span_id"]].append(ev)

            def span_label(s: dict) -> str:
                latency_ms = (
                    round((s["end_time"] - s["start_time"]) * 1000, 2)
                    if s["end_time"] is not None and s["start_time"] is not None
                    else None
                )
                op = s["operation"]
                err_marker = " ❌" if s["error"] else ""
                lat = f" {latency_ms}ms" if latency_ms is not None else ""
                return f"**{op}**{lat}{err_marker}"

            # 构建树
            by_parent: dict[str | None, list[dict]] = defaultdict(list)
            for s in spans:
                by_parent[s["parent_span_id"]].append(s)

            def render_tree(parent_id: str | None, depth: int = 0) -> None:
                children = by_parent.get(parent_id, [])
                for s in children:
                    indent = "  " * depth
                    label = span_label(s)
                    # 渲染一行
                    with st.container():
                        st.markdown(f"{indent}{label}", unsafe_allow_html=False)
                        # 属性（折叠显示）
                        attrs = s["attributes"]
                        if isinstance(attrs, str):
                            import json

                            attrs = json.loads(attrs)
                        if attrs:
                            with st.expander(f"  attributes ({len(attrs)})", expanded=False):
                                st.json(attrs)
                        if s["error"]:
                            st.error(f"  error: {s['error']}")
                        # events
                        evs = events_by_span.get(s["span_id"], [])
                        if evs:
                            with st.expander(f"  events ({len(evs)})", expanded=False):
                                for e in evs:
                                    st.markdown(f"- `{e['name']}` ({e['attributes']})")
                    render_tree(s["span_id"], depth + 1)

            if view_mode.startswith("🌳"):
                st.markdown("---")
                st.markdown("#### 🌳 Span 树")
                render_tree(None)
            else:
                # 时间线视图：水平条形图
                st.markdown("---")
                st.markdown("#### ⏱ 时间线（甘特图）")
                timeline_rows = []
                base_t = min(s["start_time"] for s in spans)
                for s in spans:
                    start_offset = (s["start_time"] - base_t) * 1000  # ms
                    end_offset = (
                        (s["end_time"] - base_t) * 1000 if s["end_time"] else start_offset + 1
                    )
                    timeline_rows.append(
                        {
                            "span": s["operation"],
                            "start_ms": start_offset,
                            "duration_ms": end_offset - start_offset,
                            "status": "failed" if s["error"] else "ok",
                        }
                    )
                df_tl = pd.DataFrame(timeline_rows)
                if not df_tl.empty:
                    st.bar_chart(
                        df_tl,
                        x="start_ms",
                        y="span",
                        color="status",
                        horizontal=True,
                        height=max(200, len(df_tl) * 35),
                    )


# ══════════════════════════════════════════════════════════════
# Tab 4: 统计看板
# ══════════════════════════════════════════════════════════════
with tab_stats:
    st.subheader("📈 统计看板")

    if not ALL_TRACES:
        st.info("📭 暂无 trace")
    else:
        df_all = pd.DataFrame(ALL_TRACES)
        df_all["created_at"] = pd.to_datetime(df_all["created_at"])

        # 模型使用分布（从 span 聚合）
        model_rows = query(
            "SELECT json_extract(attributes, '$.model_id') AS model_id, COUNT(*) AS cnt "
            "FROM trace_spans WHERE operation = 'llm.call' "
            "AND json_extract(attributes, '$.model_id') IS NOT NULL "
            "GROUP BY model_id ORDER BY cnt DESC"
        )
        # SQLite query 返回的是 dict，model_id 可能是字符串 "None"（SQLite 行为）
        model_rows = [r for r in model_rows if r["model_id"] and r["model_id"] != "None"]
        if model_rows:
            st.markdown("#### 🤖 模型使用分布")
            df_model = pd.DataFrame(model_rows)
            c1, c2 = st.columns([2, 1])
            with c1:
                st.bar_chart(df_model.set_index("model_id"), height=200)
            with c2:
                st.dataframe(df_model, use_container_width=True, hide_index=True)

        # 失败原因分布
        fail_rows = query(
            "SELECT json_extract(attributes, '$.reason') AS reason, COUNT(*) AS cnt "
            "FROM trace_span_events "
            "WHERE name IN ('model_skipped', 'circuit_reject') "
            "AND json_extract(attributes, '$.reason') IS NOT NULL "
            "GROUP BY reason ORDER BY cnt DESC"
        )
        fail_rows = [r for r in fail_rows if r["reason"] and r["reason"] != "None"]
        if fail_rows:
            st.markdown("#### ⚠️ 失败原因分布")
            df_fail = pd.DataFrame(fail_rows)
            c1, c2 = st.columns([2, 1])
            with c1:
                st.bar_chart(df_fail.set_index("reason"), height=200)
            with c2:
                st.dataframe(df_fail, use_container_width=True, hide_index=True)

        # cost 趋势
        st.markdown("#### 💰 Cost 趋势（按小时）")
        df_all["hour"] = df_all["created_at"].dt.floor("h")
        cost_trend = df_all.groupby("hour")["total_cost_usd"].sum()
        if not cost_trend.empty:
            st.line_chart(cost_trend, height=220)

        # latency 趋势
        st.markdown("#### ⚡ Latency 趋势（按小时，P99 近似）")
        latency_trend = df_all.groupby("hour")["total_latency_ms"].max()
        if not latency_trend.empty:
            st.line_chart(latency_trend, height=220)

        # 状态饼图（用 bar chart 替代）
        st.markdown("#### 🎯 状态分布")
        status_counter = Counter(t["status"] for t in ALL_TRACES)
        df_status = pd.DataFrame([{"status": k, "count": v} for k, v in status_counter.items()])
        st.bar_chart(df_status.set_index("status"), height=180)


# ────────────────────────────────────────────────────────────
# 页脚
# ────────────────────────────────────────────────────────────
st.markdown("---")
st.caption(
    "💡 Stage 3 可观测看板 · "
    "数据流：FastAPI chat → ModelRouter 注入结构化 span → background flusher → SQLite → 本页"
)
