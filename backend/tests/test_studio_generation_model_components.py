"""Model selection and LoRA admission stay fail-closed until engine support exists."""
from __future__ import annotations

import pytest

from app.services.studio_generation import validate_generation


def test_lora_selection_is_rejected_before_any_media_strategy_or_task_admission():
    with pytest.raises(ValueError, match="LORA_RUNTIME_ADAPTER_NOT_IMPLEMENTED"):
        validate_generation(
            "t2i",
            "a cinematic portrait",
            {"model_id": "seedream-5.0", "lora_selections": [{"id": "pack:detail", "weight": 0.8}]},
            0,
            quote=True,
        )


def test_empty_lora_selection_remains_backward_compatible():
    assert validate_generation(
        "audio",
        "hello",
        {"voice": "narrator_calm", "lora_selections": []},
        0,
        quote=True,
    ) == "audio"
