from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RunConfig:
    limit: int = 50
    min_radius_arcsec: float = 1.0
    simbad_batch_size: int = 50_000
    simbad_alias_batch_size: int = 10_000
    retries: int = 5
    eso_endpoint: str = "https://archive.eso.org/tap_obs"
    simbad_endpoint: str = "https://simbad.cds.unistra.fr/simbad/sim-tap"
    output_dir: str = "output"
    target_keywords_db: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, values: dict[str, Any]) -> "RunConfig":
        allowed = cls.__dataclass_fields__
        return cls(**{key: value for key, value in values.items() if key in allowed})

    def validate(self) -> None:
        if self.limit < 1:
            raise ValueError("limit must be at least 1")
        if self.min_radius_arcsec <= 0:
            raise ValueError("min_radius_arcsec must be positive")
        if not 1 <= self.simbad_batch_size <= 200_000:
            raise ValueError("simbad_batch_size must be between 1 and 200000")
        if not 1 <= self.simbad_alias_batch_size <= 200_000:
            raise ValueError(
                "simbad_alias_batch_size must be between 1 and 200000"
            )
        if self.retries < 1:
            raise ValueError("retries must be at least 1")
        if self.target_keywords_db is not None and not Path(
            self.target_keywords_db
        ).is_file():
            raise ValueError(
                f"target keywords database not found: {self.target_keywords_db}; "
                "pass --target-keywords-db PATH, or --tap-only to search at "
                "ObsCore positions"
            )


@dataclass(frozen=True)
class Observation:
    eso_dp_id: str
    obs_publisher_did: str | None
    target_name: str | None
    ra_deg: float
    dec_deg: float
    s_fov_deg: float | None
    s_region: str | None
    search_radius_deg: float
    instrument_name: str | None
    access_url: str | None
    healpix_order10: int
    # Cone centre actually searched: TELTARG when usable, otherwise ObsCore.
    search_ra_deg: float | None = None
    search_dec_deg: float | None = None
    position_source: str = "tap"
    teltarg_status: str | None = None
    teltarg_offset_arcsec: float | None = None
    # TELTARG keywords from the prepared input; None when it has no row.
    teltarg_targtrak: str | None = None
    solar_system_tracking: bool | None = None
    teltarg_targname: str | None = None
    teltarg_targname_usable: bool | None = None
    teltarg_object: str | None = None
    teltarg_obj_sptype: str | None = None
    teltarg_obj_mv: float | None = None

    def __post_init__(self) -> None:
        if self.search_ra_deg is None or self.search_dec_deg is None:
            object.__setattr__(self, "search_ra_deg", self.ra_deg)
            object.__setattr__(self, "search_dec_deg", self.dec_deg)
        if self.position_source not in {"teltarg", "tap"}:
            raise ValueError(f"invalid position_source: {self.position_source!r}")


@dataclass(frozen=True)
class SearchTarget:
    search_key: str
    ra_deg: float
    dec_deg: float
    radius_deg: float
    observation_ids: tuple[str, ...]
    target_name: str | None = None
    # Further names for the same SIMBAD name query (TELTARG OBJECT, TARG.NAME).
    alternate_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class CatalogObject:
    catalog: str
    catalog_object_id: str
    preferred_name: str | None
    ra_deg: float
    dec_deg: float
    primary_type_code: str | None
    primary_type_label: str | None
    primary_type_description: str | None
    primary_type_path: str | None = None
    primary_type_is_candidate: bool | None = None
    spectral_type: str | None = None
    morphological_type: str | None = None


@dataclass(frozen=True)
class ObjectMatch:
    eso_dp_id: str
    catalog: str
    catalog_object_id: str
    separation_arcsec: float
    match_method: str = "position"


@dataclass(frozen=True)
class BatchResult:
    objects: tuple[CatalogObject, ...]
    matches: tuple[ObjectMatch, ...]


@dataclass(frozen=True)
class CatalogAlias:
    catalog: str
    catalog_object_id: str
    alias: str


@dataclass(frozen=True)
class BestObject:
    run_id: str
    eso_dp_id: str
    best_object_key: str | None
    best_object_name: str | None
    broad_category: str
    subcategory: str | None
    classification_detail: str | None
    confidence: str
    match_method: str
    target_name_variant: str | None
    separation_arcsec: float | None
    normalized_separation: float | None
    candidate_group_count: int
    runner_up_margin: float | None
    supporting_catalogs: str | None
    raw_catalog_types: str | None
    alias_complete: bool
    ranking_version: str
    taxonomy_version: str


@dataclass(frozen=True)
class BestObjectMember:
    run_id: str
    eso_dp_id: str
    catalog: str
    catalog_object_id: str
    member_role: str
