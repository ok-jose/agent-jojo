"""文档管理 API：上传与列表。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.middleware.auth import require_api_key
from app.api.middleware.rate_limit import rate_limit
from app.etl import ETLPipeline
from app.infrastructure.database.models import Document, DocumentChunk
from app.infrastructure.database.session import get_async_session
from app.models.schemas import DocumentInfo, DocumentUploadResponse

if TYPE_CHECKING:
    from app.core.rag.factory import EmbeddingLike
    from app.infrastructure.vectordb.milvus_client import MilvusManager

router = APIRouter(
    dependencies=[Depends(require_api_key), Depends(rate_limit)],
    tags=["documents"]
)


@router.post(
    "/documents/upload",
    response_model=DocumentUploadResponse,
    summary="上传文档（multipart）",
    description=(
        "ETL → chunking → embedding → Milvus upsert + BM25 同步。\n"
        "返回 status=\"ready\" 表示可被 RAG 召回；\"embedding_failed\" 表示写 PG 但 Milvus 失败。"
    ),
    responses={
        200: {"description": "上传成功"},
        401: {"description": "未通过 API key 鉴权"},
        422: {"description": "ETL 失败 / 文件类型不支持"},
        429: {"description": "rate limit 超限"},
    },
)
async def upload_document(
    request: Request,
    file: UploadFile = File(..., description="上传的文件"),
    session: AsyncSession = Depends(get_async_session),
) -> DocumentUploadResponse:
    """上传文档 → ETL 分块 → 写 PG + 调 embedding 写 Milvus（v1.0 闭环 RAG 关键链路）。"""
    upload_root = Path("uploads")
    upload_root.mkdir(parents=True, exist_ok=True)

    doc_id = str(uuid.uuid4())
    safe_name = file.filename or "unnamed"
    dest = upload_root / f"{doc_id}_{safe_name}"

    try:
        raw = await file.read()
        await asyncio.to_thread(dest.write_bytes, raw)
    except Exception as exc:
        logger.exception("保存上传文件失败: {}", exc)
        raise HTTPException(status_code=500, detail=f"保存文件失败: {exc!s}") from exc

    pipeline = ETLPipeline()
    try:
        etl = await pipeline.run_bytes(
            raw,
            filename=safe_name,
            mime_type=file.content_type,
        )
    except Exception as exc:
        logger.exception("ETL 失败: {}", exc)
        raise HTTPException(status_code=422, detail=f"文档解析失败: {exc!s}") from exc

    doc = Document(
        id=doc_id,
        filename=safe_name,
        mime_type=file.content_type,
        storage_path=str(dest),
        status="ready",
        meta={"chunk_count": len(etl.chunks)},
    )
    session.add(doc)

    # 准备 RAG 写入：拿到 lifespan 初始化好的 embedding + milvus
    embedding: EmbeddingLike | None = getattr(request.app.state, "embedding", None)
    milvus: MilvusManager | None = getattr(request.app.state, "milvus", None)
    state = request.app.state
    milvus_collection = getattr(state, "rag_milvus_collection", None)

    # 给每个 chunk 分配 UUID、生成 embedding、写 Milvus、回填 vector_id
    chunk_records: list[tuple[DocumentChunk, str]] = []  # (chunk_obj, content_text)
    for i, chunk_text in enumerate(etl.chunks):
        chunk_id = str(uuid.uuid4())
        chunk = DocumentChunk(
            id=chunk_id,
            document_id=doc_id,
            chunk_index=i,
            content=chunk_text[:65000],
            vector_id=None,  # 回填后再更新
            meta=None,
        )
        session.add(chunk)
        chunk_records.append((chunk, chunk_text))

    # 调 embedding 写 Milvus
    embedding_ok = False
    if embedding is not None and milvus is not None and milvus_collection and etl.chunks:
        try:
            contents = [c[1] for c in chunk_records]
            # 同步循环调 embed_query（embedding 接口是同步的）
            vectors: list[list[float]] = []
            for c in contents:
                v = await asyncio.to_thread(embedding.embed_query, c)
                vectors.append(v)
            # 写 Milvus（主键用 chunk_id；upsert 保证幂等）
            metadata = [
                {"id": c[0].id, "text": c[1][:65000], "document_id": doc_id, "chunk_index": i}
                for i, c in enumerate(chunk_records)
            ]
            milvus_ids = await milvus.upsert(
                collection=milvus_collection,
                vectors=vectors,
                metadata=metadata,
            )
            # 回填 vector_id
            for chunk_obj, _ in chunk_records:
                idx = chunk_records.index((chunk_obj, _))
                chunk_obj.vector_id = milvus_ids[idx]
            # 给 retriever 增量灌 BM25（让 hybrid 检索命中此 doc）
            retriever = getattr(state, "retriever", None)
            bm25_count = 0
            if retriever is not None:
                for chunk_obj, chunk_text in chunk_records:
                    retriever.add_keyword_document(chunk_obj.id, chunk_text)
                    bm25_count += 1
            embedding_ok = True
            logger.info(
                "Milvus upsert + BM25 同步完成: {} chunks, {} BM25 entries",
                len(milvus_ids), bm25_count,
            )
        except Exception as exc:
            logger.exception(
                "Embedding / Milvus 写入失败（RAG 检索将不可用，本文档状态: embedding_failed）: {}",
                exc,
            )
            # 不阻断上传，但状态如实记录
    else:
        logger.warning("RAG 组件未就绪，chunk 仅写 PG，不进 Milvus")

    # 状态按 embedding 真实结果走：
    #   embedding_ok=True → "ready"（向量 + BM25 都已就绪）
    #   未配置 / 失败 → "embedding_failed"（PG 元数据完整，但 RAG 检索不可用）
    doc.status = "ready" if embedding_ok else "embedding_failed"
    await session.commit()

    return DocumentUploadResponse(
        document_id=doc_id,
        filename=safe_name,
        status=doc.status,
        chunk_count=len(etl.chunks),
        message=(
            "上传并分块成功（已写入 Milvus + BM25）" if embedding_ok
            else "上传并分块成功，但 embedding 失败，RAG 检索不可用"
        ),
    )


@router.get("/documents", response_model=list[DocumentInfo])
async def list_documents(
    session: AsyncSession = Depends(get_async_session),
) -> list[DocumentInfo]:
    """列出已入库文档元数据。"""
    try:
        result = await session.execute(select(Document).order_by(Document.created_at.desc()))
        rows = result.scalars().all()
        out: list[DocumentInfo] = []
        for d in rows:
            out.append(
                DocumentInfo(
                    id=d.id,
                    filename=d.filename,
                    mime_type=d.mime_type,
                    status=d.status,
                    created_at=d.created_at.isoformat() if d.created_at else None,
                )
            )
        return out
    except Exception as exc:
        logger.exception("查询文档列表失败: {}", exc)
        # 注意：DB 不可用（如 PG 还没起）会让 sidebar 空状态更好看
        # —— 在 /documents/stats 里也类似处理。这里仍 500，让前端明确知道错误。
        raise HTTPException(status_code=500, detail=f"查询失败: {exc!s}") from exc



@router.get(
    "/documents/stats",
    response_model=dict[str, Any],
    summary="向量库统计信息",
)
async def get_document_stats(
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """返回 chunk 总数 + 按文档分组的计数（用于 web-copilot 看板）。"""
    chunk_count = await session.execute(select(func.count(DocumentChunk.id)))
    total_chunks = chunk_count.scalar_one_or_none() or 0

    doc_counts = await session.execute(
        select(
            DocumentChunk.document_id,
            func.count(DocumentChunk.id).label("cnt"),
        )
        .group_by(DocumentChunk.document_id)
        .order_by(func.count(DocumentChunk.id).desc())
    )
    docs = []
    for row in doc_counts:
        docs.append({"document_id": row.document_id, "count": row.cnt})

    return {
        "total_chunks": total_chunks,
        "document_count": len(docs),
        "documents": docs,
    }


@router.get(
    "/documents/chunks",
    response_model=dict[str, Any],
    summary="分页浏览 chunks",
)
async def list_chunks(
    session: AsyncSession = Depends(get_async_session),
    limit: int = Query(10, ge=1, le=50),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    """分页返回 chunk 内容（含 text / document_id / chunk_index）。"""
    result = await session.execute(
        select(DocumentChunk)
        .order_by(DocumentChunk.document_id, DocumentChunk.chunk_index)
        .offset(offset)
        .limit(limit)
    )
    rows = result.scalars().all()
    return {
        "chunks": [
            {
                "id": c.id,
                "text": c.content,
                "document_id": c.document_id,
                "chunk_index": c.chunk_index,
            }
            for c in rows
        ]
    }


@router.post(
    "/documents/search",
    response_model=dict[str, Any],
    summary="RAG 召回测试（不走 LLM，纯 retriever）",
)
async def search_documents(
    request: Request,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """web-copilot AgentTestbed 用：输入 query → 纯 retriever 召回 top-k。"""
    query_text = payload.get("query", "")
    top_k = payload.get("top_k", 5)
    if not query_text:
        raise HTTPException(status_code=400, detail="query 不能为空")

    retriever = getattr(request.app.state, "retriever", None)
    if retriever is None:
        raise HTTPException(status_code=503, detail="retriever 未初始化（lifespan 失败？）")

    results = await retriever.retrieve(query_text, top_k=top_k)
    return {
        "hits": [
            {
                "id": r.id,
                "text": r.content,
                "document_id": r.metadata.get("document_id", "N/A"),
                "chunk_index": r.metadata.get("chunk_index", "?"),
                "distance": r.score,
            }
            for r in results
        ]
    }
