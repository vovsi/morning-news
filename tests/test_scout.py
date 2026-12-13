"""New model scout: which Hugging Face models become candidates for this Mac."""
import json
from datetime import datetime, timezone

import pytest

from app import db, scout
from app.db import SettingKey

BASELINE = datetime(2026, 2, 13, tzinfo=timezone.utc)
CURRENT = "qwen3.5-35b-a3b"


def hf(repo: str, *, created="2026-12-04T10:00:00.000Z", downloads=1_000_000, pipeline="image-text-to-text",
       tags=("mlx",), total=None) -> dict:
    model = {"id": f"lmstudio-community/{repo}", "createdAt": created, "downloads": downloads, "likes": 3,
             "pipeline_tag": pipeline, "tags": list(tags)}
    if total:
        model["safetensors"] = {"total": total}
    return model


@pytest.fixture(autouse=True)
def database():
    db.connect()
    db.set_setting(SettingKey.MODEL_SCOUT, None)
    db.set_setting(SettingKey.MODEL_SCOUT_DISMISSED, None)
    yield


@pytest.mark.parametrize("model_id, name", [
    ("qwen/qwen3.5-35b-a3b", "qwen3.5-35b-a3b"),
    ("lmstudio-community/Qwen3.5-35B-A3B-MLX-4bit", "Qwen3.5-35B-A3B"),
    ("qwen3.5-9b", "qwen3.5-9b"),
    ("Qwen3.6-35B-A3B-GGUF", "Qwen3.6-35B-A3B"),
])
def test_local_name(model_id, name):
    assert scout.local_name(model_id) == name


def test_newer_fast_moe_is_a_candidate():
    c = scout.candidate_of(hf("Qwen4-35B-A3B-MLX-4bit"), BASELINE, CURRENT)
    assert (c.family, c.bits, c.total_b, c.active_b, c.moe) == ("Qwen4-35B-A3B", 4, 35.0, 3.0, True)


@pytest.mark.parametrize("model", [
    hf("Qwen4-35B-A3B-MLX-8bit"),                         # another quantization
    hf("Qwen4-35B-A3B-GGUF"),                             # not MLX
    hf("Qwen4-35B-A3B-MLX-4bit", created="2026-01-01T00:00:00Z"),  # older than the model in use
    hf("Qwen4-35B-A3B-MLX-4bit", downloads=500),          # not popular
    hf("nomic-embed-MLX-4bit", pipeline="feature-extraction"),
    hf("Qwen3.5-35B-A3B-MLX-4bit"),                       # the model in use in another format
    hf("Qwen3.8-27B-MLX-4bit"),                           # dense 27B: too slow
    hf("Qwen3.5-9B-MLX-4bit"),                            # much smaller than the model in use
    hf("Mystery-MLX-4bit"),                               # dense, size unknown
])
def test_not_a_candidate(model):
    assert scout.candidate_of(model, BASELINE, CURRENT) is None


def test_moe_without_active_params_in_name():
    c = scout.candidate_of(hf("Inkling-2-Mini-MLX-4bit", tags=("mlx", "moe"), total=26_388_641_280), BASELINE, CURRENT)
    assert (c.total_b, c.active_b, c.moe) == (26.4, None, True)


def test_small_model_passes_without_a_model_in_use():
    assert scout.candidate_of(hf("Qwen3.5-9B-MLX-4bit"), BASELINE, None)


def test_fits_and_installed():
    big = scout.candidate_of(hf("Qwen4-35B-A3B-MLX-4bit"), BASELINE, CURRENT)
    big.size_gb = 60
    assert not scout.fits(big)
    big.size_gb = 20.4
    assert scout.fits(big)
    scout.mark_installed([big], ["qwen/qwen4-35b-a3b", "qwen3.5-9b"])
    assert big.installed


def test_view_hides_dismissed():
    db.set_setting(SettingKey.MODEL_SCOUT, json.dumps({
        "checked_at": "2026-12-13T10:00:00+00:00", "error": None,
        "candidates": [{"id": "a/One-MLX-4bit"}, {"id": "a/Two-MLX-4bit"}],
    }))
    scout.dismiss("a/One-MLX-4bit")
    scout.dismiss("a/One-MLX-4bit")
    view = scout.view(running=False)
    assert [c["id"] for c in view["candidates"]] == ["a/Two-MLX-4bit"]
    assert view["dismissed"] == 1


def test_due():
    s = scout.ModelScout()
    assert s.due()
    db.set_setting(SettingKey.MODEL_SCOUT, json.dumps({"checked_at": db.now_iso()}))
    assert not s.due()
    db.set_setting(SettingKey.MODEL_SCOUT, json.dumps({"checked_at": "2026-01-01T00:00:00+00:00"}))
    assert s.due()
