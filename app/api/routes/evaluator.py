"""Evaluator 调试 API（供 web-copilot 页面调用）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.api.middleware.auth import require_api_key
from app.api.middleware.rate_limit import rate_limit
from app.config import EvaluatorSettings, get_settings
from app.core.agent.evaluator import EvaluatorConfig, OutputEvaluator
from app.models.schemas import EvaluationReportDTO

router = APIRouter(
    dependencies=[Depends(require_api_key), Depends(rate_limit)],
    tags=["evaluator"]
)


class MockOutput:
    """兼容 OutputLike 协议的 mock 输出。"""

    def __init__(
        self,
        success: bool,
        final_answer: str,
        steps: list[dict[str, Any]],
        error: str | None,
        degraded: bool,
    ):
        self.success = success
        self.final_answer = final_answer
        self.steps = steps
        self.error = error
        self.degraded = degraded


class EvaluatorEvaluateRequest:
    """评估请求。"""

    def __init__(
        self,
        mock: dict[str, Any],
        config: dict[str, Any] | None = None,
    ):
        self.mock = mock
        self.config = config or {}


@router.get(
    "/settings/evaluator",
    response_model=dict[str, Any],
    summary="获取 Evaluator 当前配置",
)
async def get_evaluator_settings() -> dict[str, Any]:
    """返回 Evaluator 的当前阈值配置。"""
    settings: Settings = get_settings()
    es: EvaluatorSettings = settings.evaluator
    return {
        "enabled": es.enabled,
        "pass_score": es.pass_score,
        "min_answer_length": es.min_answer_length,
        "max_answer_length": es.max_answer_length,
        "max_step_count": es.max_step_count,
    }


@router.post(
    "/evaluator/evaluate",
    response_model=EvaluationReportDTO,
    summary="评估 mock 输出",
)
async def evaluate_mock_output(payload: dict[str, Any]) -> EvaluationReportDTO:
    """对构造的 mock AgentResponse 进行评估。"""
    mock_data = payload.get("mock", {})
    config_data = payload.get("config", {})

    mock = MockOutput(
        success=mock_data.get("success", True),
        final_answer=mock_data.get("final_answer", ""),
        steps=mock_data.get("steps", []),
        error=mock_data.get("error"),
        degraded=mock_data.get("degraded", False),
    )

    eval_config = EvaluatorConfig(
        pass_score=config_data.get("pass_score", 70),
        min_answer_length=config_data.get("min_answer_length", 1),
        max_answer_length=config_data.get("max_answer_length", 8000),
        max_step_count=config_data.get("max_step_count", 30),
    )

    evaluator = OutputEvaluator(eval_config)
    report = evaluator.evaluate(mock)

    return EvaluationReportDTO(**report.to_dict())


from app.config import Settings  # noqa: E402
