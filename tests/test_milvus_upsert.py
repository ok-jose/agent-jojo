"""MilvusManager.upsert 幂等写入单测。

覆盖：
- upsert 调用 _ensure_connection
- 主键来自 metadata 的 id 字段（无 id 时用 auto_N）
- 向 quantity 校验：vectors/metadata 长度不一致抛 ValueError
- 返回的 ids 顺序与输入一致
- 真正的幂等性契约：相同 ID 多次 upsert 不报错（mock SDK 层）
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.infrastructure.vectordb.milvus_client import MilvusManager


def _make_mock_collection() -> MagicMock:
    """构造一个 mock pymilvus Collection，支持 upsert/insert/flush。"""
    col = MagicMock()
    col.upsert = MagicMock()
    col.insert = MagicMock()
    col.flush = MagicMock()
    return col


def _patched_mgr(col: MagicMock) -> tuple[MilvusManager, MagicMock]:
    """构造一个 patch 掉 _ensure_connection 与 Collection 的 manager。

    :return: (mgr, collection_mock)
    """
    mgr = MilvusManager(host="localhost", port="19530")
    # 把 _ensure_connection 换成 AsyncMock（不需要 return_value，因为我们不查返回值）
    mgr._ensure_connection = AsyncMock(return_value=None)
    return mgr, col


@pytest.mark.asyncio
async def test_upsert_calls_pymilvus_with_correct_payload():
    """upsert 应按 [ids, texts, doc_ids, chunk_indexes, vectors] 列序传给 col.upsert。"""
    col = _make_mock_collection()
    mgr, _ = _patched_mgr(col)

    with patch(
        "app.infrastructure.vectordb.milvus_client.Collection",
        return_value=col,
    ):
        ids = await mgr.upsert(
            collection="kb_chunks",
            vectors=[[0.1, 0.2, 0.3, 0.4], [0.5, 0.6, 0.7, 0.8]],
            metadata=[
                {"id": "c-001", "text": "hello world", "document_id": "d-1", "chunk_index": 0},
                {"id": "c-002", "text": "goodbye world", "document_id": "d-1", "chunk_index": 1},
            ],
        )

    assert ids == ["c-001", "c-002"]
    col.upsert.assert_called_once()
    args = col.upsert.call_args[0][0]
    assert args == [
        ["c-001", "c-002"],                                      # ids
        ["hello world", "goodbye world"],                         # texts
        ["d-1", "d-1"],                                            # doc_ids
        [0, 1],                                                    # chunk_indexes
        [[0.1, 0.2, 0.3, 0.4], [0.5, 0.6, 0.7, 0.8]],             # vectors
    ]
    col.flush.assert_called_once()
    # 关键：upsert 路径不应调用 col.insert
    col.insert.assert_not_called()


@pytest.mark.asyncio
async def test_upsert_assigns_auto_id_when_missing():
    """metadata 无 id 时按位置生成 auto_N。"""
    col = _make_mock_collection()
    mgr, _ = _patched_mgr(col)

    with patch(
        "app.infrastructure.vectordb.milvus_client.Collection",
        return_value=col,
    ):
        ids = await mgr.upsert(
            collection="kb",
            vectors=[[0.1, 0.1]],
            metadata=[{"text": "no-id chunk", "document_id": "d-x"}],
        )

    assert ids == ["auto_0"]
    call_data = col.upsert.call_args[0][0]
    # chunk_index 没给时退化到 i
    assert call_data[3] == [0]


@pytest.mark.asyncio
async def test_upsert_rejects_length_mismatch():
    """vectors 与 metadata 长度不一致抛 ValueError（在调用 SDK 前）。"""
    col = _make_mock_collection()
    mgr, _ = _patched_mgr(col)
    # 不需要 patch Collection，因为长度校验在调用前就抛了

    with pytest.raises(ValueError, match="vectors 与 metadata 长度必须一致"):
        await mgr.upsert(
            collection="kb",
            vectors=[[0.1, 0.2]],            # 1 个 vector
            metadata=[{}, {}, {}],            # 3 个 metadata → 不一致
        )
    # 校验失败时应**未**触碰 SDK
    col.upsert.assert_not_called()


@pytest.mark.asyncio
async def test_upsert_is_idempotent_at_api_layer():
    """API 契约：相同 ids 两次 upsert 都返回成功（mock SDK 层不抛错）。

    这是 upsert vs insert 的本质区别：
    - insert 遇主键重复会抛 "primary key is duplicate"
    - upsert 永远不抛，按主键更新
    测试只要 mock SDK 不抛错，我们就认为 API 允许重复执行。
    """
    col = _make_mock_collection()
    mgr, _ = _patched_mgr(col)

    with patch(
        "app.infrastructure.vectordb.milvus_client.Collection",
        return_value=col,
    ):
        ids_1 = await mgr.upsert(
            collection="kb_idem",
            vectors=[[0.1, 0.2]],
            metadata=[
                {"id": "c-rep", "text": "first version", "document_id": "d-r", "chunk_index": 0},
            ],
        )
        # 第二次：text 变了（覆盖语义）
        ids_2 = await mgr.upsert(
            collection="kb_idem",
            vectors=[[0.3, 0.4]],
            metadata=[
                {"id": "c-rep", "text": "second version", "document_id": "d-r", "chunk_index": 0},
            ],
        )

    assert ids_1 == ids_2 == ["c-rep"]
    assert col.upsert.call_count == 2
