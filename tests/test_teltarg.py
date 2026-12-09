from __future__ import annotations

import sqlite3

import pytest

from eso_object_types.geometry import healpix_order10
from eso_object_types.models import Observation, RunConfig
from eso_object_types.teltarg import (
    TeltargRecord,
    angular_separation_arcsec,
    apply_teltarg,
    load_teltarg_records,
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


def make_keyword_database(path, rows) -> None:
    """rows: (dp_id, ra, dec, status, targtrak, targname, object, sptype, mv)."""
    connection = sqlite3.connect(path)
    connection.execute(
        """
        CREATE TABLE targets (
            row_id INTEGER PRIMARY KEY,
            dp_id TEXT NOT NULL,
            ra_j2000_deg REAL,
            dec_j2000_deg REAL,
            coordinate_status TEXT NOT NULL,
            targtrak TEXT NOT NULL,
            targname TEXT NOT NULL,
            object TEXT NOT NULL,
            obj_sptype TEXT NOT NULL,
            obj_mv TEXT NOT NULL
        )
        """
    )
    connection.executemany(
        "INSERT INTO targets(dp_id, ra_j2000_deg, dec_j2000_deg, coordinate_status, "
        "targtrak, targname, object, obj_sptype, obj_mv) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    connection.commit()
    connection.close()


def make_observation(
    dp_id: str, ra: float = 10.0, dec: float = -20.0, instrument: str = "TEST"
) -> Observation:
    return Observation(
        eso_dp_id=dp_id,
        obs_publisher_did=None,
        target_name="Target",
        ra_deg=ra,
        dec_deg=dec,
        s_fov_deg=None,
        s_region=None,
        search_radius_deg=1.0 / 3600.0,
        instrument_name=instrument,
        access_url=None,
        healpix_order10=healpix_order10(ra, dec),
    )


def test_lookup_keeps_positions_only_when_usable_and_is_read_only(tmp_path) -> None:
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

    records = load_teltarg_records(path, ["A", "B", "C", "D", "missing"])

    assert records == {
        "A": TeltargRecord(10.001, -20.0, "already_j2000"),
        "B": TeltargRecord(None, None, None),
        "C": TeltargRecord(None, None, None),
        "D": TeltargRecord(11.0, -21.0, "motion_propagated"),
    }
    assert path.read_bytes() == original


def test_lookup_handles_more_ids_than_one_chunk(tmp_path) -> None:
    path = tmp_path / "teltarg.sqlite"
    rows = [(f"ESO-{index:05d}", 10.0, -20.0, "already_j2000") for index in range(2500)]
    make_teltarg_database(path, rows)

    records = load_teltarg_records(path, [row[0] for row in rows])

    assert len(records) == 2500
    assert all(record.has_position for record in records.values())


def test_apply_prefers_teltarg_and_falls_back_to_tap() -> None:
    observations = [make_observation("A"), make_observation("B", ra=50.0)]
    records = {"A": TeltargRecord(10.0, -19.999, "zero_motion")}

    updated = apply_teltarg(observations, records)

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


def test_lookup_reads_keywords_and_flags_shared_target_names(tmp_path) -> None:
    path = tmp_path / "teltarg.sqlite"
    make_keyword_database(
        path,
        [
            ("SUN", 10.0, -20.0, "already_j2000", "OFF", "SUN", "SUN", "", ""),
            ("MOON", None, None, "missing_coordinates", "DIFFERENTIAL",
             "Moon", "Moon", "", ""),
            ("STAR", 30.0, 5.0, "already_j2000", "NORMAL", " eps Aqr ", "STD",
             "G0V", "5.67"),
            ("SLIT1", 40.0, 1.0, "already_j2000", "NORMAL", "J2056+1013",
             "J2056+1013_U1_1", "", ""),
            ("SLIT2", 40.1, 1.0, "already_j2000", "NORMAL", "J2056+1013",
             "J2056+1013_U1_2", "", ""),
            ("BLANK", 50.0, 2.0, "already_j2000", "", "", "Blank", "", "n/a"),
        ],
    )

    records = load_teltarg_records(path, ["SUN", "MOON", "STAR", "SLIT1", "BLANK"])

    assert records["SUN"].targtrak == "OFF" and records["SUN"].has_position
    assert records["MOON"].targtrak == "DIFFERENTIAL"
    assert not records["MOON"].has_position
    star = records["STAR"]
    assert (star.targname, star.object, star.obj_sptype, star.obj_mv) == (
        "eps Aqr", "STD", "G0V", 5.67,
    )
    assert not star.targname_shared
    # One TARG.NAME for several OBJECTs is a field or mask name.
    assert records["SLIT1"].targname_shared
    blank = records["BLANK"]
    assert (blank.targtrak, blank.targname, blank.obj_sptype, blank.obj_mv) == (
        None, None, None, None,
    )


def test_apply_copies_keywords_and_restricts_target_names() -> None:
    observations = [
        make_observation("SUN"),
        make_observation("STAR"),
        make_observation("FIBRE", instrument="GIRAFFE"),
        make_observation("SLIT"),
        make_observation("NONE"),
        make_observation("UNKNOWN"),
    ]
    records = {
        "SUN": TeltargRecord(None, None, None, targtrak="OFF", targname="SUN"),
        "STAR": TeltargRecord(
            10.0, -20.0, "already_j2000", targtrak="NORMAL",
            targname="eps Aqr", object="STD", obj_sptype="G0V", obj_mv=5.67,
        ),
        "FIBRE": TeltargRecord(None, None, None, targtrak="NORMAL", targname="Field 1"),
        "SLIT": TeltargRecord(
            None, None, None, targtrak="NORMAL", targname="J2056", targname_shared=True
        ),
        "UNKNOWN": TeltargRecord(None, None, None),
    }

    updated = {item.eso_dp_id: item for item in apply_teltarg(observations, records)}

    assert updated["SUN"].solar_system_tracking is True
    assert updated["SUN"].position_source == "tap"
    star = updated["STAR"]
    assert star.solar_system_tracking is False
    assert star.position_source == "teltarg"
    assert star.teltarg_targname_usable is True
    assert (star.teltarg_object, star.teltarg_obj_sptype, star.teltarg_obj_mv) == (
        "STD", "G0V", 5.67,
    )
    assert updated["FIBRE"].teltarg_targname_usable is False
    assert updated["SLIT"].teltarg_targname_usable is False
    assert updated["NONE"].solar_system_tracking is None
    assert updated["NONE"].teltarg_targname_usable is None
    assert updated["UNKNOWN"].solar_system_tracking is None
    assert updated["UNKNOWN"].teltarg_targname_usable is False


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
