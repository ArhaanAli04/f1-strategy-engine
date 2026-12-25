"""Unit tests for scripts/retrain_incremental.py's base-corpus download and the
step that adds the current season's laps to it.

The S3 client is a stub that writes small parquet files where download_file is
told to put them; no network.
"""

from pathlib import Path

import pandas as pd
import pytest

from backend.scripts import retrain_incremental
from backend.services.ml import pit_predictor


class _StubS3:
    def __init__(self, laps: pd.DataFrame) -> None:
        self._laps = laps

    def download_file(self, bucket: str, key: str, path: str) -> None:
        if key.endswith("laps.parquet"):
            self._laps.to_parquet(path, index=False)
        else:
            pd.DataFrame({"session_id": ["s1"], "driver_id": ["d1"]}).to_parquet(path, index=False)


@pytest.fixture
def _cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrain_incremental, "CACHE_DIR", tmp_path)


@pytest.mark.unit
@pytest.mark.usefixtures("_cache_dir")
def test_base_corpus_with_driver_codes_is_returned() -> None:
    laps = pd.DataFrame({"driver_id": ["uuid-ver"], "driver_code": ["VER"]})

    got_laps, got_stints = retrain_incremental._download_base_corpus(_StubS3(laps), "bucket")

    assert list(got_laps["driver_code"]) == ["VER"]
    assert len(got_stints) == 1


@pytest.mark.unit
@pytest.mark.usefixtures("_cache_dir")
def test_base_corpus_exported_before_driver_codes_is_refused() -> None:
    laps = pd.DataFrame({"driver_id": ["uuid-ver"]})

    with pytest.raises(ValueError, match="export_training_data"):
        retrain_incremental._download_base_corpus(_StubS3(laps), "bucket")


@pytest.mark.unit
def test_current_season_laps_carry_a_driver_code_column() -> None:
    assert "driver_code" in retrain_incremental.LAP_COLUMNS


def _base_laps() -> pd.DataFrame:
    """Two drivers, four laps each, with the dtypes the exported parquet has."""
    return pd.DataFrame(
        [
            {
                "session_id": "s1",
                "driver_id": f"uuid-{code}",
                "driver_code": code,
                "lap_number": lap,
                "lap_time_seconds": 80.0 + position,
                "compound": "HARD",
                "tyre_age_laps": lap,
                "position": float(position),
                "track_status": "1",
                "track_temp": 30.0,
                "air_temp": 20.0,
                "is_valid": True,
                "season": 2024,
                "circuit_name": "Suzuka Circuit",
            }
            for position, code in enumerate(["VER", "NOR"], start=1)
            for lap in range(1, 5)
        ],
        columns=retrain_incremental.LAP_COLUMNS,
    )


def _base_stints() -> pd.DataFrame:
    return pd.DataFrame(
        [("s1", "uuid-VER", 1, 1), ("s1", "uuid-VER", 2, 4), ("s1", "uuid-NOR", 1, 1)],
        columns=retrain_incremental.STINT_COLUMNS,
    )


@pytest.mark.unit
def test_a_season_with_no_laps_leaves_the_base_corpus_unchanged() -> None:
    no_laps = pd.DataFrame([], columns=retrain_incremental.LAP_COLUMNS)
    no_stints = pd.DataFrame([], columns=retrain_incremental.STINT_COLUMNS)

    laps = retrain_incremental._append_current_season(_base_laps(), no_laps)
    stints = retrain_incremental._append_current_season(_base_stints(), no_stints)

    pd.testing.assert_frame_equal(laps, _base_laps())
    pd.testing.assert_frame_equal(stints, _base_stints())


@pytest.mark.unit
def test_pit_features_build_when_the_season_has_no_laps() -> None:
    """The step the weekly retrain crashed in from 2026-11-30 (cumsum on object dtype)."""
    no_laps = pd.DataFrame([], columns=retrain_incremental.LAP_COLUMNS)
    no_stints = pd.DataFrame([], columns=retrain_incremental.STINT_COLUMNS)
    laps = retrain_incremental._append_current_season(_base_laps(), no_laps)
    stints = retrain_incremental._append_current_season(_base_stints(), no_stints)
    laps["laps_in_session"] = laps.groupby("session_id")["lap_number"].transform("max")

    features = pit_predictor.prepare_pit_predictor_features(laps, stints)

    last_lap_nor = features[(features["driver_code"] == "NOR") & (features["lap_number"] == 4)]
    assert last_lap_nor["gap_to_car_ahead"].item() == pytest.approx(4.0)
    assert features["pit_within_k_laps"].any()


@pytest.mark.unit
def test_season_laps_without_weather_keep_the_base_dtypes() -> None:
    """Fetched laps never carry weather, so track_temp/air_temp are all None."""
    season_laps = _base_laps().assign(
        session_id="2026-R1-R", season=2026, track_temp=None, air_temp=None
    )

    laps = retrain_incremental._append_current_season(_base_laps(), season_laps)

    assert len(laps) == 16
    assert laps.dtypes.equals(_base_laps().dtypes)
    assert laps.loc[laps["season"] == 2026, ["track_temp", "air_temp"]].isna().all().all()
