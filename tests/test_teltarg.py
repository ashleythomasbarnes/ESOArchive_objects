from __future__ import annotations

import sqlite3

import pytest

from eso_object_types.geometry import healpix_order10
from eso_object_types.models import Observation, RunConfig
from eso_object_types.teltarg import (
    TeltargPosition,
    angular_separation_arcsec,
    apply_teltarg,
    load_teltarg_positions,
)


def make_teltarg_database(path, rows) -> None:
    connection = sqlite3.connect(path)
    connection.execute(
        """
        CREATE TABLE targets (
            row_id INTEGER PRIMARY KEY,
            dp_id TEXT NOT NULL,
            ra_j2000_deg REAL,
            dec_j2000_deg REAL,
            coordinate_status TEXT NOT NULL
        )
        """
    )
    connection.executemany(
        "INSERT INTO targets(dp_id, ra_j2000_deg, dec_j2000_deg, coordinate_status) "
        "VALUES (?, ?, ?, ?)",
        rows,
    )
    connection.commit()
    connection.close()


def make_observation(dp_id: str, ra: float = 10.0, dec: float = -20.0) -> Observation:
    return Observation(
        eso_dp_id=dp_id,
        obs_publisher_did=None,
        target_name="Target",
        ra_deg=ra,
        dec_deg=dec,
        s_fov_deg=None,
        s_region=None,
        search_radius_deg=1.0 / 3600.0,
        instrument_name="TEST",
        access_url=None,
        healpix_order10=healpix_order10(ra, dec),
    )


def test_lookup_skips_null_coordinates_and_is_read_only(tmp_path) -> None:
    path = tmp_path / "teltarg.sqlite"
    make_teltarg_database(
        path,
        [
            ("A", 10.001, -20.0, "already_j2000"),
            ("B", None, None, "missing_coordinates"),
            ("C", 400.0, -20.0, "already_j2000"),
            ("D", 11.0, -21.0, "motion_propagated"),
            ("D", 99.0, 9.0, "already_j2000"),
        ],
    )
    original = path.read_bytes()

    positions = load_teltarg_positions(path, ["A", "B", "C", "D", "missing"])

    assert positions == {
        "A": TeltargPosition(10.001, -20.0, "already_j2000"),
        "D": TeltargPosition(11.0, -21.0, "motion_propagated"),
    }
    assert path.read_bytes() == original


def test_lookup_handles_more_ids_than_one_chunk(tmp_path) -> None:
    path = tmp_path / "teltarg.sqlite"
    rows = [(f"ESO-{index:05d}", 10.0, -20.0, "already_j2000") for index in range(2500)]
    make_teltarg_database(path, rows)

    positions = load_teltarg_positions(path, [row[0] for row in rows])

    assert len(positions) == 2500


def test_apply_prefers_teltarg_and_falls_back_to_tap() -> None:
    observations = [make_observation("A"), make_observation("B", ra=50.0)]
    positions = {"A": TeltargPosition(10.0, -19.999, "zero_motion")}

    updated = apply_teltarg(observations, positions)

    assert updated[0].position_source == "teltarg"
    assert (updated[0].search_ra_deg, updated[0].search_dec_deg) == (10.0, -19.999)
    assert updated[0].teltarg_status == "zero_motion"
    assert updated[0].teltarg_offset_arcsec == pytest.approx(3.6)
    # The ObsCore position is preserved for provenance.
    assert (updated[0].ra_deg, updated[0].dec_deg) == (10.0, -20.0)
    assert updated[1].position_source == "tap"
    assert (updated[1].search_ra_deg, updated[1].search_dec_deg) == (50.0, -20.0)
    assert updated[1].teltarg_status is None
    assert updated[1].teltarg_offset_arcsec is None


def test_observation_defaults_search_to_tap_position() -> None:
    observation = make_observation("A", ra=12.0, dec=3.0)
    assert (observation.search_ra_deg, observation.search_dec_deg) == (12.0, 3.0)
    assert observation.position_source == "tap"


def test_separation_wraps_in_right_ascension() -> None:
    assert angular_separation_arcsec(359.9999, 0.0, 0.0001, 0.0) == pytest.approx(0.72)


def test_config_rejects_missing_target_keywords_database(tmp_path) -> None:
    with pytest.raises(ValueError, match="target keywords database not found"):
        RunConfig(target_keywords_db=str(tmp_path / "missing.sqlite")).validate()


def test_cli_uses_teltarg_by_default_and_tap_only_opts_out(tmp_path) -> None:
    from eso_object_types.cli import DEFAULT_TARGET_KEYWORDS_DB, build_parser

    default = build_parser().parse_args(["run"])
    assert default.target_keywords_db == str(DEFAULT_TARGET_KEYWORDS_DB)
    assert not default.tap_only
    assert DEFAULT_TARGET_KEYWORDS_DB.parent.name == "input"

    assert build_parser().parse_args(["run", "--tap-only"]).tap_only
    with pytest.raises(SystemExit):
        build_parser().parse_args(
            ["run", "--tap-only", "--target-keywords-db", "other.sqlite"]
        )


def test_cli_missing_default_database_fails_with_hint(tmp_path, capsys) -> None:
    from eso_object_types.cli import main

    code = main([
        "run", "--target-keywords-db", str(tmp_path / "missing.sqlite"),
        "--database", str(tmp_path / "out.sqlite"),
    ])
    assert code == 2
    assert "--tap-only" in capsys.readouterr().err
