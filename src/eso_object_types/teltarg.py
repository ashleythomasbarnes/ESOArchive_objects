from __future__ import annotations

import dataclasses
import math
import sqlite3
from collections.abc import Iterable, Sequence
from pathlib import Path

from .models import Observation

# Stay well below SQLite's default host-parameter limit.
LOOKUP_CHUNK_SIZE = 900


@dataclasses.dataclass(frozen=True)
class TeltargPosition:
    ra_deg: float
    dec_deg: float
    status: str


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


def load_teltarg_positions(
    path: str | Path, dp_ids: Iterable[str]
) -> dict[str, TeltargPosition]:
    """Read corrected FK5/J2000 target positions from the prepared input database.

    The database is opened read-only and never initialised or migrated. Rows
    without corrected coordinates are omitted, so callers fall back to ObsCore.
    """
    uri = f"{Path(path).resolve().as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        connection.execute("PRAGMA query_only = ON")
        ids = sorted(set(dp_ids))
        positions: dict[str, TeltargPosition] = {}
        for start in range(0, len(ids), LOOKUP_CHUNK_SIZE):
            chunk = ids[start : start + LOOKUP_CHUNK_SIZE]
            placeholders = ",".join("?" * len(chunk))
            rows = connection.execute(
                f"""
                SELECT dp_id, ra_j2000_deg, dec_j2000_deg, coordinate_status
                FROM targets
                WHERE dp_id IN ({placeholders})
                  AND ra_j2000_deg IS NOT NULL
                  AND dec_j2000_deg IS NOT NULL
                ORDER BY dp_id, row_id
                """,
                chunk,
            )
            for dp_id, ra_deg, dec_deg, status in rows:
                ra_deg, dec_deg = float(ra_deg), float(dec_deg)
                # dp_id is not declared unique; keep the first usable row.
                if dp_id not in positions and _usable(ra_deg, dec_deg):
                    positions[dp_id] = TeltargPosition(ra_deg, dec_deg, status)
        return positions
    finally:
        connection.close()


def apply_teltarg(
    observations: Sequence[Observation], positions: dict[str, TeltargPosition]
) -> list[Observation]:
    """Centre each search on its TELTARG position, keeping ObsCore as fallback."""
    updated = []
    for observation in observations:
        position = positions.get(observation.eso_dp_id)
        if position is None:
            updated.append(
                dataclasses.replace(
                    observation,
                    search_ra_deg=observation.ra_deg,
                    search_dec_deg=observation.dec_deg,
                    position_source="tap",
                    teltarg_status=None,
                    teltarg_offset_arcsec=None,
                )
            )
            continue
        updated.append(
            dataclasses.replace(
                observation,
                search_ra_deg=position.ra_deg,
                search_dec_deg=position.dec_deg,
                position_source="teltarg",
                teltarg_status=position.status,
                teltarg_offset_arcsec=angular_separation_arcsec(
                    observation.ra_deg,
                    observation.dec_deg,
                    position.ra_deg,
                    position.dec_deg,
                ),
            )
        )
    return updated
