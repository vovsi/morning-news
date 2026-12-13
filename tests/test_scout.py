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
        "candidates": [{"id": "a/One-MLX-4bit", "family": "One"}, {"id": "a/Two-MLX-4bit", "family": "Two"}],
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


def cand(family: str, *, size=20.0, total=35.0, active=3.0, moe=True, downloads=300_000, created="2026-06-01T00:00:00+00:00"):
    return {"id": f"a/{family}-MLX-4bit", "family": family, "size_gb": size, "total_b": total, "active_b": active,
            "moe": moe, "downloads": downloads, "created_at": created}


def test_rank_best_first_with_reasons():
    ranked = scout.rank([
        cand("gemma-4-26B-A4B-it", size=15.6, total=26, active=4),
        cand("Inkling-2-Mini", size=17.3, total=26.4, active=None, downloads=1_500_000, created="2026-11-24T00:00:00+00:00"),
        cand("Qwen3.6-35B-A3B", created="2026-04-16T00:00:00+00:00"),
        cand("gemma-4-26B-A4B-it-QAT", size=15.6, total=26, active=4),
        cand("Qwen4-35B-A3B", size=32.2, downloads=1_000_000, created="2026-12-04T00:00:00+00:00"),
    ], "qwen/qwen3.5-35b-a3b", "2026-02-13T08:16:26+00:00")
    order = [c["family"] for c in ranked]
    assert order == ["Qwen4-35B-A3B", "Qwen3.6-35B-A3B", "gemma-4-26B-A4B-it-QAT", "Inkling-2-Mini", "gemma-4-26B-A4B-it"]
    assert [c["rank"] for c in ranked] == [1, 2, 3, 4, 5]
    best, qat, twin = ranked[0], ranked[2], ranked[4]
    assert best["tier"] == scout.Tier.BEST
    assert {scout.Reason.SAME_LINE, scout.Reason.NOT_SMALLER, scout.Reason.NEWEST} <= set(best["pros"])
    assert scout.Reason.TIGHT in best["cons"]
    assert scout.Reason.QAT in qat["pros"] and scout.Reason.OTHER_LINE in qat["cons"]
    assert scout.Reason.QAT_TWIN in twin["cons"] and twin["tier"] == scout.Tier.SKIP
    assert scout.Reason.ACTIVE_UNKNOWN in ranked[3]["cons"]


def test_rank_without_a_model_in_use():
    ranked = scout.rank([cand("One"), cand("Two", downloads=900_000)], None, None)
    assert [c["family"] for c in ranked] == ["Two", "One"]
    assert all(scout.Reason.SAME_LINE not in c["pros"] for c in ranked)


def test_max_size_follows_entered_memory():
    db.set_setting(SettingKey.MODEL_SCOUT_RAM_GB, None)
    assert scout.max_gb() == scout.settings.model_scout_max_gb
    scout.set_ram_gb(16)
    assert scout.ram_gb() == 16 and scout.max_gb() == 11.2
    c = scout.candidate_of(hf("Qwen4-35B-A3B-MLX-4bit"), BASELINE, CURRENT)
    c.size_gb = 20.4
    assert not scout.fits(c)
    scout.set_ram_gb(None)
    assert scout.ram_gb() is None
