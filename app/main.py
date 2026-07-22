"""FastAPI 应用入口：生命周期内初始化异步数据库引擎与 RAG 组件。"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from loguru import logger

from app.api.routes import (
    agents,
    chat,
    document,
    evaluator,
    health,
    openai_compat,
    orchestrator,
    traces,
)
from app.config import get_settings
from app.core.rag.factory import build_embedding
from app.core.rag.generator import RAGGenerator
from app.core.rag.reranker import Reranker
from app.core.rag.retriever import MultiRetriever
from app.infrastructure.database.session import (
    configure_session,
    init_engine,
)
from app.infrastructure.trace.store import TraceStore
from app.infrastructure.trace.tracer import Tracer
from app.infrastructure.vectordb.milvus_client import MilvusManager


def _inject_security_schemes(application: FastAPI) -> None:
    """在生成的 OpenAPI schema 上塞 components.securitySchemes。

    为什么不在 APIRouter 上加 openapi_security：因为 FastAPI 在
    router-level dependencies 与 openapi_security 之间没有自动同步，
    直接覆写 schema 更直观。

    行为：
      - 默认要求鉴权（/docs 上方会出现 Authorize 按钮）
      - /health 通过路由级 openapi_extra 标记 public——见 server.ts 的
        override（health 不能因鉴权被拒接）
    """
    def _custom_openapi():
        if application.openapi_schema:
            return application.openapi_schema
        schema = get_openapi(
            title=application.title,
            version=application.version,
            description=application.description,
            routes=application.routes,
            tags=application.openapi_tags,  # 透传构造时设置的 tags
        )
        # securitySchemes 定义
        schema.setdefault("components", {}).setdefault("securitySchemes", {})
        schema["components"]["securitySchemes"]["ApiKey"] = {
            "type": "apiKey",
            "in": "header",
            "name": "X-API-Key",
            "description": (
                "dev 模式（AGENT_JOJO_API_KEY_REQUIRED=false）下可省；"
                "生产填入 AGENT_JOJO_API_KEY 等值即可。也可走 Authorization: Bearer 头。"
            ),
        }
        # 全局默认需要 ApiKey
        schema["security"] = [{"ApiKey": []}]
        # /health/* 标记 public：扫路由给 operations 打 security=[]
        for path, methods in schema.get("paths", {}).items():
            if path.endswith("/health") or "/health/" in path:
                for method, op in methods.items():
                    if isinstance(op, dict):
                        op["security"] = []  # public
        application.openapi_schema = schema
        return schema

    application.openapi = _custom_openapi  # type: ignore[assignment]


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logger.info("启动 {} ({})", settings.app_name, settings.app_env)

    # OTLP trace exporter（D4 / Route D）—— env 关闭时 init_otlp 返 False，no-op
    from app.infrastructure.trace.otlp_bridge import init_otlp  # noqa: PLC0415

    headers_dict: dict[str, str] = {}
    if settings.otel_headers:
        for pair in settings.otel_headers.split(","):
            if "=" in pair:
                k, v = pair.split("=", 1)
                headers_dict[k.strip()] = v.strip()
    init_otlp(
        service_name=settings.otel_service_name,
        endpoint=settings.otel_endpoint,
        headers=headers_dict or None,
    )

    # DB 引擎
    engine = init_engine(settings.database_url)
    configure_session(engine)
    app.state.engine = engine

    # 启动时自动建表（v1.0 阶段无 alembic 迁移；生产应改 alembic）
    try:
        from app.infrastructure.database import models  # noqa: F401  # 触发所有 model 类的 import
        from app.infrastructure.database.models import Base  # noqa: F401

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info("数据库表已自动创建/确认存在")
    except Exception as exc:
        logger.exception("数据库表初始化失败: {}", exc)

    # Stage 2：TraceStore + 后台 flusher
    # 用独立的 trace_database_url（默认 SQLite，避免依赖 docker）
    tracer: Tracer | None = None
    trace_store: TraceStore | None = None
    flusher_task: asyncio.Task | None = None
    try:
        from sqlalchemy.ext.asyncio import async_sessionmaker as _asm  # noqa: PLC0415

        trace_engine = init_engine(settings.trace_database_url)
        trace_session_factory = _asm(
            trace_engine,
            expire_on_commit=False,
            autoflush=False,
        )
        # 在 trace engine 上建表
        from app.infrastructure.database.models import (  # noqa: PLC0415
            Base as _Base,
        )

        async with trace_engine.begin() as conn:
            await conn.run_sync(_Base.metadata.create_all)
        trace_store = TraceStore(trace_session_factory)
        # 复用 chat.py 模块级 _tracer（保持单例）
        from app.api.routes.chat import _tracer as chat_tracer  # noqa: PLC0415

        tracer = chat_tracer
        app.state.tracer = tracer
        app.state.trace_store = trace_store
        app.state.trace_engine = trace_engine

        # 启动后台 flusher（每 1 秒扫描一次 dirty traces）
        async def _flusher_loop() -> None:
            while True:
                try:
                    await asyncio.sleep(1.0)
                    if tracer is None or trace_store is None:
                        continue
                    dirty = tracer.snapshot_dirty()
                    if not dirty:
                        continue
                    saved = 0
                    failed_ids: list[str] = []
                    for trace in dirty:
                        ok = await trace_store.save_trace(trace)
                        if ok:
                            saved += 1
                        else:
                            failed_ids.append(trace.trace_id)
                    if dirty:
                        logger.debug(
                            "trace flusher: scanned={} saved={} failed={}",
                            len(dirty),
                            saved,
                            len(failed_ids),
                        )
                    if failed_ids and tracer is not None:
                        tracer.requeue_dirty(failed_ids)
                except asyncio.CancelledError:
                    logger.info("trace flusher 收到取消信号，退出")
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.exception("trace flusher 异常: {}", exc)
                    # 不要让异常退出循环

        flusher_task = asyncio.create_task(_flusher_loop(), name="trace-flusher")
        logger.info(
            "Stage 2 trace flusher 已启动（1s 间隔，db={}）",
            (
                settings.trace_database_url.split("@")[-1]
                if "@" in settings.trace_database_url
                else settings.trace_database_url
            ),
        )
    except Exception as exc:
        logger.exception("TraceStore 初始化失败: {}", exc)

    # RAG 组件（懒加载失败的兼容：组件 None 时 chat 路由降级到普通 LLM）
    app.state.rag_enabled = settings.rag_enabled
    app.state.rag_milvus_collection = settings.rag_milvus_collection  # 上传路由用
    app.state.embedding = None
    app.state.milvus = None
    app.state.retriever = None
    app.state.reranker = None
    app.state.rag_generator = None
    if settings.rag_enabled:
        try:
            app.state.embedding = build_embedding()
            logger.info("Embedding 初始化完成")
        except Exception as exc:
            logger.exception("Embedding 初始化失败，RAG 不可用: {}", exc)
        try:
            app.state.milvus = MilvusManager(
                host=settings.milvus_host,
                port=str(settings.milvus_port),
                user=settings.milvus_user,
                password=settings.milvus_password,
            )
            await app.state.milvus.create_collection(
                name=settings.rag_milvus_collection,
                dim=settings.embedding_dim,
            )
            logger.info(
                "Milvus 集合 {} 准备就绪（dim={}）",
                settings.rag_milvus_collection,
                settings.embedding_dim,
            )
        except Exception as exc:
            logger.exception("Milvus 初始化失败，RAG 不可用: {}", exc)
            app.state.milvus = None
        if app.state.embedding is not None and app.state.milvus is not None:
            try:
                app.state.retriever = MultiRetriever(
                    milvus_client=app.state.milvus,
                    embedding_model=app.state.embedding,
                    collection_name=settings.rag_milvus_collection,
                )
                app.state.reranker = Reranker()
                # RAG 链路 LLM：用 langchain ChatOpenAI 包装（满足 ainvoke 协议）
                from langchain_openai import ChatOpenAI
                from pydantic import SecretStr

                rag_llm = ChatOpenAI(
                    model=settings.openai_model,
                    api_key=SecretStr(settings.openai_api_key) if settings.openai_api_key else None,
                    base_url=settings.openai_api_base or None,
                    temperature=0.3,  # RAG 生成偏保守
                )
                app.state.rag_generator = RAGGenerator(
                    llm=rag_llm,
                    model_name=settings.openai_model,
                )
                logger.info("RAG 全链路就绪：retriever + reranker + generator")
            except Exception as exc:
                logger.exception("RAG 组件初始化失败: {}", exc)

    try:
        yield
    finally:
        # 关闭后台 flusher
        if flusher_task is not None and not flusher_task.done():
            flusher_task.cancel()
            try:
                await flusher_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            logger.info("trace flusher 已停止")
        # 关闭 trace engine
        try:
            if "trace_engine" in locals() and trace_engine is not None:
                await trace_engine.dispose()
        except Exception:  # noqa: BLE001
            pass
        await engine.dispose()
        logger.info("关闭 {}", settings.app_name)


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        version="0.3.0",
        description=(
            "agent-jojo: 多模型路由 + RAG + 业务 Agent + 完整可观测层的 FastAPI 后端。\n\n"
            "**生产鉴权**：除 `/health/*` 以外所有路由要求 `X-API-Key` header "
            "(或 `Authorization: Bearer <key>`)。生产环境设置 `AGENT_JOJO_API_KEY_REQUIRED=true`。"
        ),
        debug=settings.debug,
        lifespan=lifespan,
        openapi_tags=[
            {"name": "health", "description": "健康探针（探活 / readiness）"},
            {"name": "chat", "description": "对话 / 文档 RAG / OpenAI 兼容"},
            {"name": "documents", "description": "文档上传 / 列表"},
            {"name": "agents", "description": "业务 Agent list / 单 agent invoke"},
            {"name": "orchestrator", "description": "Harness Engine: 多 agent 编排"},
            {"name": "traces", "description": "Stage 2 trace 持久化 + 实时查"},
            {"name": "evaluator", "description": "OutputEvaluator 调试 API"},
            {"name": "openai-compat", "description": "OpenAI /v1/chat/completions 兼容"},
        ],
    )

    # 注入 securitySchemes：让 /docs 上的 Authorize 按钮可以弹窗填 API key
    _inject_security_schemes(application)

    application.include_router(health.router, prefix=settings.api_prefix)
    application.include_router(chat.router, prefix=settings.api_prefix)
    application.include_router(document.router, prefix=settings.api_prefix)
    application.include_router(agents.router, prefix=settings.api_prefix)
    application.include_router(orchestrator.router, prefix=settings.api_prefix)
    application.include_router(traces.router, prefix=settings.api_prefix)  # Stage 2
    application.include_router(evaluator.router, prefix=settings.api_prefix)
    # OpenAI /v1/chat/completions 兼容端点（无 api_prefix 走标准 OpenAI 路径）
    application.include_router(openai_compat.router)
    return application


app = create_app()
