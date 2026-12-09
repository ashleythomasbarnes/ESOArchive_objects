from __future__ import annotations

import dataclasses
import math
import sqlite3
from collections.abc import Iterable, Sequence
from pathlib import Path

from .models import Observation

# Stay well below SQLite's default host-parameter limit.
LOOKUP_CHUNK_SIZE = 900

# TELTARG keywords copied into the enrichment output when the column exists.
KEYWORD_COLUMNS = ("targtrak", "targname", "object", "obj_sptype", "obj_mv")
# Non-sidereal tracking: Solar System bodies, including the Sun (OFF).
SOLAR_SYSTEM_TRACKING = {"DIFFERENTIAL", "OFF"}
# Multi-object instruments, where TARG.NAME is normally a field or mask name.
MOS_INSTRUMENTS = {"FLAMES", "GIRAFFE", "KMOS", "VIMOS"}


@dataclasses.dataclass(frozen=True)
class TeltargRecord:
    ra_deg: float | None
    dec_deg: float | None
    status: str | None
    targtrak: str | None = None
    targname: str | None = None
    object: str | None = None
    obj_sptype: str | None = None
    obj_mv: float | None = None
    # TARG.NAME is shared by more than one OBJECT anywhere in the prepared table.
    targname_shared: bool = False

    @property
    def has_position(self) -> bool:
        return self.ra_deg is not None and self.dec_deg is not None


def angular_separation_arcsec(
    ra1_deg: float, dec1_deg: float, ra2_deg: float, dec2_deg: float
) -> float:
    ra1, dec1, ra2, dec2 = map(math.radians, (ra1_deg, dec1_deg, ra2_deg, dec2_deg))
    sin_dra = math.sin((ra2 - ra1) / 2.0)
    sin_ddec = math.sin((dec2 - dec1) / 2.0)
    value = sin_ddec**2 + math.cos(dec1) * math.cos(dec2) * sin_dra**2
    return math.degrees(2.0 * math.asin(min(1.0, math.sqrt(value)))) * 3600.0


def _usable(ra_deg: float, dec_deg: float) -> bool:
    return (
        math.isfinite(ra_deg)
        and math.isfinite(dec_deg)
        and 0.0 <= ra_deg < 360.0
        and -90.0 <= dec_deg <= 90.0
    )


def _text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _float(value: object) -> float | None:
    try:
        number = float(str(value))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def load_teltarg_records(
    path: str | Path, dp_ids: Iterable[str]
) -> dict[str, TeltargRecord]:
    """Read corrected FK5/J2000 positions and target keywords from the prepared input.

    The database is opened read-only and never initialised or migrated. Rows
    without usable coordinates keep their keywords but no position, so callers
    fall back to the ObsCore position.
    """
    uri = f"{Path(path).resolve().as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        connection.execute("PRAGMA query_only = ON")
        available = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(targets)")
        }
        keyword_sql = ", ".join(
            column if column in available else f"NULL AS {column}"
            for column in KEYWORD_COLUMNS
        )
        ids = sorted(set(dp_ids))
        records: dict[str, TeltargRecord] = {}
        for start in range(0, len(ids), LOOKUP_CHUNK_SIZE):
            chunk = ids[start : start + LOOKUP_CHUNK_SIZE]
            placeholders = ",".join("?" * len(chunk))
            rows = connection.execute(
                f"""
                SELECT dp_id, ra_j2000_deg, dec_j2000_deg, coordinate_status,
                       {keyword_sql}
                FROM targets
                WHERE dp_id IN ({placeholders})
                ORDER BY dp_id, row_id
                """,
                chunk,
            )
            for dp_id, ra_deg, dec_deg, status, *keywords in rows:
                usable = (
                    ra_deg is not None
                    and dec_deg is not None
                    and _usable(float(ra_deg), float(dec_deg))
                )
                previous = records.get(dp_id)
                # dp_id is not declared unique; keep the first usable row,
                # otherwise the first row for its keywords.
                if previous is not None and (previous.has_position or not usable):
                    continue
                targtrak, targname, object_name, sptype, mv = keywords
                records[dp_id] = TeltargRecord(
                    ra_deg=float(ra_deg) if usable else None,
                    dec_deg=float(dec_deg) if usable else None,
                    status=status if usable else None,
                    targtrak=_text(targtrak),
                    targname=_text(targname),
                    object=_text(object_name),
                    obj_sptype=_text(sptype),
                    obj_mv=_float(mv),
                )

        if {"targname", "object"} <= available and records:
            # One full scan (~2 s for 2.4 M rows): names used for several objects
            # are field, mask or programme labels rather than target names.
            shared = {
                str(row[0]).strip()
                for row in connection.execute(
                    """
                    SELECT targname FROM targets
                    WHERE TRIM(targname) <> ''
                    GROUP BY TRIM(targname)
                    HAVING COUNT(DISTINCT TRIM(object)) > 1
                    """
                )
            }
            records = {
                dp_id: dataclasses.replace(record, targname_shared=True)
                if record.targname in shared
                else record
                for dp_id, record in records.items()
            }
        return records
    finally:
        connection.close()


def targname_usable(record: TeltargRecord, instrument_name: str | None) -> bool:
    """Whether TARG.NAME may be tried as a name for the individual target."""
    if not record.targname or record.targname_shared:
        return False
    return (instrument_name or "").strip().upper() not in MOS_INSTRUMENTS


def apply_teltarg(
    observations: Sequence[Observation], records: dict[str, TeltargRecord]
) -> list[Observation]:
    """Centre each search on its TELTARG position, keeping ObsCore as fallback."""
    updated = []
    for observation in observations:
        record = records.get(observation.eso_dp_id)
        keywords = {}
        if record is not None:
            keywords = {
                "teltarg_targtrak": record.targtrak,
                "solar_system_tracking": (
                    None
                    if record.targtrak is None
                    else record.targtrak.upper() in SOLAR_SYSTEM_TRACKING
                ),
                "teltarg_targname": record.targname,
                "teltarg_targname_usable": targname_usable(
                    record, observation.instrument_name
                ),
                "teltarg_object": record.object,
                "teltarg_obj_sptype": record.obj_sptype,
                "teltarg_obj_mv": record.obj_mv,
            }
        if record is None or not record.has_position:
            updated.append(
                dataclasses.replace(
                    observation,
                    search_ra_deg=observation.ra_deg,
                    search_dec_deg=observation.dec_deg,
                    position_source="tap",
                    teltarg_status=None,
                    teltarg_offset_arcsec=None,
                    **keywords,
                )
            )
            continue
        updated.append(
            dataclasses.replace(
                observation,
                search_ra_deg=record.ra_deg,
                search_dec_deg=record.dec_deg,
                position_source="teltarg",
                teltarg_status=record.status,
                teltarg_offset_arcsec=angular_separation_arcsec(
                    observation.ra_deg,
                    observation.dec_deg,
                    record.ra_deg,
                    record.dec_deg,
                ),
                **keywords,
            )
        )
    return updated
