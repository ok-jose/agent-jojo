"""OTLP trace exporter bridge —— 把现有 in-memory Tracer 镜像到 OpenTelemetry。

设计：
- 现有 Tracer（tracer.py）行为不变；这是 side-by-side mirror
- 三个出口钩子：start_trace / start_child_span / end_span
- env 关闭时所有 mirror_* 函数退化为 no-op
- 用 span_id → otel.Span 的映射表维护 parent-child 关系
- 不替换现有 tracer 接口，所以 /api/v1/traces 还是从内存里读

OTLP 协议：HTTP/protobuf（otel.exporter.otlp.proto.http）
端点格式：用户配 OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4318
          bridge 自动补 /v1/traces → http://jaeger:4318/v1/traces

支持的后端：
- Jaeger（all-in-one，UI :16686，OTLP :4318）
- Langfuse（OTLP receiver，:3000 配 PUBLIC_KEY 给 header）
- Tempo（OTLP :4318）
- 任何标准 OTLP/HTTP receiver
"""

from __future__ import annotations

import json
import threading
from typing import Any

from loguru import logger

_lock = threading.Lock()
_initialized = False
_otel_tracer: Any = None
_otel_spans: dict[str, Any] = {}


def init_otlp(service_name: str, endpoint: str, headers: dict[str, str] | None = None) -> bool:
    """初始化 OTLP exporter。

    Args:
        service_name: 服务名，写入 OTel Resource。
        endpoint: OTLP/HTTP base URL，如 http://localhost:4318。
                  自动补 /v1/traces。
        headers: 可选 HTTP header（Langfuse 用 Basic Auth）。

    Returns:
        True 初始化成功；False 跳过（endpoint 空或已初始化或缺包）。
    """
    global _initialized, _otel_tracer
    if _initialized:
        return True
    if not endpoint:
        logger.info("OTLP 未配置 endpoint，跳过初始化")
        return False
    with _lock:
        if _initialized:
            return True
        try:
            from opentelemetry import trace
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        except ImportError as exc:
            logger.warning("OTLP 包未安装（pip install opentelemetry-*）: {}", exc)
            return False

        resource = Resource.create({"service.name": service_name})
        provider = TracerProvider(resource=resource)
        full_ep = endpoint.rstrip("/") + "/v1/traces"
        exporter = OTLPSpanExporter(endpoint=full_ep, headers=headers or {})
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        _otel_tracer = trace.get_tracer(service_name)
        _initialized = True
        logger.info("OTLP exporter 已初始化 endpoint={} service={}", full_ep, service_name)
        return True


def is_enabled() -> bool:
    return _initialized


def mirror_start(
    span_id: str,
    operation: str,
    parent_span_id: str | None,
    attributes: dict[str, Any] | None = None,
) -> None:
    """创建 OTel span，建立 parent-child 关系（通过 set_span_in_context）。"""
    if not _initialized:
        return
    parent = _otel_spans.get(parent_span_id) if parent_span_id else None
    try:
        if parent is not None:
            from opentelemetry.trace import set_span_in_context

            ctx = set_span_in_context(parent)
            otel_span = _otel_tracer.start_span(operation, context=ctx)
        else:
            otel_span = _otel_tracer.start_span(operation)
        otel_span.set_attribute("agent_jojo.span_id", span_id)
        if attributes:
            _set_attrs(otel_span, attributes)
        _otel_spans[span_id] = otel_span
    except Exception as exc:
        logger.debug("OTLP mirror_start 失败: {}", exc)


def mirror_end(
    span_id: str,
    error: str | None = None,
    result: dict[str, Any] | None = None,
    extra_attributes: dict[str, Any] | None = None,
) -> None:
    """结束 OTel span，写 status / result hint / extra。"""
    if not _initialized:
        return
    otel_span = _otel_spans.pop(span_id, None)
    if otel_span is None:
        return
    try:
        if error:
            from opentelemetry.trace import Status, StatusCode

            otel_span.set_status(Status(StatusCode.ERROR, error))
        if result:
            otel_span.set_attribute(
                "agent_jojo.result_keys", ",".join(sorted(result.keys()))
            )
        if extra_attributes:
            _set_attrs(otel_span, extra_attributes)
        otel_span.end()
    except Exception as exc:
        logger.debug("OTLP mirror_end 失败: {}", exc)


def mirror_event(span_id: str, name: str, attributes: dict[str, Any] | None = None) -> None:
    """往 OTel span 添加 event。"""
    if not _initialized:
        return
    otel_span = _otel_spans.get(span_id)
    if otel_span is None:
        return
    try:
        otel_span.add_event(name, attributes=_flatten(attributes or {}))
    except Exception as exc:
        logger.debug("OTLP mirror_event 失败: {}", exc)


def _set_attrs(otel_span: Any, attrs: dict[str, Any]) -> None:
    for k, v in _flatten(attrs).items():
        otel_span.set_attribute(k, v)


def _flatten(attrs: dict[str, Any], prefix: str = "agent_jojo.") -> dict[str, Any]:
    """扁平化属性；非标量转 JSON 字符串，避免 OTel 类型限制。"""
    out: dict[str, Any] = {}
    for k, v in attrs.items():
        key = prefix + k
        if isinstance(v, (str, int, float, bool)):
            out[key] = v
        elif v is None:
            continue
        else:
            try:
                out[key] = json.dumps(v, ensure_ascii=False, default=str)[:1024]
            except Exception:
                out[key] = str(v)[:1024]
    return out
