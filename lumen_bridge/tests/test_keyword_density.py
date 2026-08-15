"""Keyword density is guided in the prompt. Nothing enforces it in code.

Thresholds were tried and deleted: they fought good bullets, because a number
cannot see whether a repeated term is true or whether a long line is
load-bearing. These tests pin that decision so it is not quietly reversed.
"""
import inspect

from lumen_bridge import config as cfg
from lumen_bridge import prompts, validators as V


def test_no_density_or_repetition_constants_exist():
    for name in ("MIN_BULLET_JD_DENSITY", "MAX_BULLET_WORDS", "MAX_TERM_REPEATS",
                 "MAX_TERM_REPEATS_PER_BULLET", "MAX_TERM_REPEATS_PER_ENTRY",
                 "DENSITY_MIN_JD_WORDS", "DENSITY_MIN_BULLET_WORDS"):
        assert not hasattr(cfg, name), (
            f"cfg.{name} is back. Density is a judgement call made in the "
            f"prompt - see the Keyword density note in config.py"
        )


def test_no_density_machinery_in_validators():
    for name in ("density_report", "bullet_jd_density", "_jd_vocabulary",
                 "_density_violations"):
        assert not hasattr(V, name), f"validators.{name} is back"


def test_validation_never_blocks_on_repetition_or_length():
    resume = {"cv": {"sections": {"experience": [{
        "company": "Example Co",
        "highlights": ["Kafka Kafka Kafka Kafka pipelines for Kafka events"] * 10,
    }]}}}
    msgs = V.validate_content(resume, {"description": "Backend engineer. " * 60})
    assert not any(w in m.lower() for m in msgs
                   for w in ("stuff", "one line", "dump", "density"))


def test_the_prompt_carries_the_density_guidance():
    text = inspect.getsource(prompts)
    assert "KEYWORD DENSITY" in text
    for phrase in ("SPREAD", "BELIEVABLE", "soundness"):
        assert phrase in text, f"prompt lost its {phrase!r} guard"
