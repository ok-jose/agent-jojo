"""EvaluatorSettings 接入 pydantic-settings 的单元测试。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import EvaluatorSettings, Settings, get_settings


def test_evaluator_settings_defaults():
    es = EvaluatorSettings()
    assert es.enabled is True
    assert es.pass_score == 70
    assert es.min_answer_length == 1
    assert es.max_answer_length == 8000
    assert es.max_step_count == 30


def test_evaluator_settings_rejects_out_of_range():
    with pytest.raises(ValidationError):
        EvaluatorSettings(pass_score=150)
    with pytest.raises(ValidationError):
        EvaluatorSettings(pass_score=-1)
    with pytest.raises(ValidationError):
        EvaluatorSettings(max_answer_length=0)


def test_evaluator_settings_rejects_min_gt_max():
    with pytest.raises(ValidationError):
        EvaluatorSettings(min_answer_length=100, max_answer_length=50)


def test_settings_evaluator_never_none():
    """主 Settings 构造后 evaluator 字段一定有 EvaluatorSettings 实例。"""
    s = Settings()
    assert s.evaluator is not None
    assert isinstance(s.evaluator, EvaluatorSettings)


def test_settings_evaluator_explicit_value_overrides_default():
    """显式传 evaluator 对象会被尊重（不丢失显式覆盖）。"""
    custom = EvaluatorSettings(pass_score=85)
    s = Settings(evaluator=custom)
    assert s.evaluator.pass_score == 85


def test_evaluator_settings_env_prefix(monkeypatch):
    """env var EVAL_PASS_SCORE 应能覆盖默认值。"""
    monkeypatch.setenv("EVAL_PASS_SCORE", "88")
    monkeypatch.setenv("EVAL_MAX_ANSWER_LENGTH", "3000")
    es = EvaluatorSettings()
    assert es.pass_score == 88
    assert es.max_answer_length == 3000


def test_settings_loads_evaluator_from_env(monkeypatch):
    monkeypatch.setenv("EVAL_ENABLED", "false")
    monkeypatch.setenv("EVAL_PASS_SCORE", "60")
    s = Settings()
    assert s.evaluator.enabled is False
    assert s.evaluator.pass_score == 60


def test_get_settings_returns_cached_instance():
    """get_settings() 是 lru_cache 装饰的，多次调用应返回同一对象。"""
    a = get_settings()
    b = get_settings()
    assert a is b
    # evaluator 字段也持久
    assert a.evaluator is b.evaluator
