"""FastAPI 应用入口：生命周期内初始化异步数据库引擎与 RAG 组件。"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from loguru import logger

from app.api.routes import (
    agents,
    chat,
    document,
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logger.info("启动 {} ({})", settings.app_name, settings.app_env)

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
        debug=settings.debug,
        lifespan=lifespan,
    )
    application.include_router(health.router, prefix=settings.api_prefix)
    application.include_router(chat.router, prefix=settings.api_prefix)
    application.include_router(document.router, prefix=settings.api_prefix)
    application.include_router(agents.router, prefix=settings.api_prefix)
    application.include_router(orchestrator.router, prefix=settings.api_prefix)
    application.include_router(traces.router, prefix=settings.api_prefix)  # Stage 2
    # OpenAI /v1/chat/completions 兼容端点（无 api_prefix 走标准 OpenAI 路径）
    application.include_router(openai_compat.router)
    return application


app = create_app()
