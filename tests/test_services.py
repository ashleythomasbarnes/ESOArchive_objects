from __future__ import annotations

from astropy.table import Table

from eso_object_types.models import SearchTarget
from eso_object_types.services import (
    build_eso_query,
    build_simbad_alias_query,
    build_simbad_query,
    map_simbad_results,
)


def targets() -> list[SearchTarget]:
    return [
        SearchTarget(
            search_key="q00000001",
            ra_deg=10.0,
            dec_deg=-20.0,
            radius_deg=2.0 / 3600.0,
            observation_ids=("ESO-A", "ESO-B"),
        ),
        SearchTarget(
            search_key="q00000002",
            ra_deg=11.0,
            dec_deg=-20.0,
            radius_deg=1.0 / 3600.0,
            observation_ids=("ESO-C",),
        ),
    ]


def test_queries_are_batched_and_constrained() -> None:
    eso = build_eso_query(50)
    assert "TOP 50" in eso
    assert "dataproduct_type = 'spectrum'" in eso
    assert "ORDER BY dp_id" in eso

    simbad = build_simbad_query()
    assert "TAP_UPLOAD.targets" in simbad
    assert "u.radius_deg" in simbad
    assert "otypedef" in simbad
    assert "b.sp_type" in simbad
    assert "b.morph_type" in simbad
    assert "d.path" in simbad
    assert "d.is_candidate" in simbad

    names = build_simbad_query(by_name=True)
    assert "i.id = u.target_name" in names
    assert "i.oidref = b.oid" in names
    assert "CONTAINS" not in names
    assert "separation_arcsec" in names

    aliases = build_simbad_alias_query()
    assert "TAP_UPLOAD.objects" in aliases
    assert "ident" in aliases


def test_simbad_mapping_expands_consolidated_observations() -> None:
    table = Table(
        rows=[
            (
                "q00000001",
                100,
                "Target",
                10.0,
                -20.0,
                "Star",
                "Star",
                "A star",
                "* > Star",
                0,
                "B0 V",
                None,
                0.25,
            )
        ],
        names=(
            "search_key",
            "oid",
            "main_id",
            "ra",
            "dec",
            "otype",
            "label",
            "description",
            "path",
            "is_candidate",
            "sp_type",
            "morph_type",
            "separation_arcsec",
        ),
    )
    result = map_simbad_results(targets(), table)
    assert len(result.objects) == 1
    assert {match.eso_dp_id for match in result.matches} == {"ESO-A", "ESO-B"}
    assert result.objects[0].catalog_object_id == "100"
    assert result.objects[0].primary_type_path == "* > Star"
    assert result.objects[0].spectral_type == "B0 V"
    fallback = map_simbad_results(
        targets(), table, match_method="target_name_fallback"
    )
    assert all(match.match_method == "target_name_fallback" for match in fallback.matches)


def test_name_matches_without_simbad_position_are_skipped() -> None:
    names = ("search_key", "oid", "main_id", "ra", "dec", "otype", "separation_arcsec")
    table = Table(
        rows=[
            ("q00000001", 100, "GRB 211204A", 0.0, 0.0, "gB", 0.0),
            ("q00000002", 200, "Target", 11.0, -20.0, "Star", 0.5),
        ],
        names=names,
        masked=True,
    )
    for column in ("ra", "dec", "separation_arcsec"):
        table[column].mask[0] = True
    result = map_simbad_results(targets(), table, match_method="target_name_fallback")
    assert [obj.catalog_object_id for obj in result.objects] == ["200"]
    assert [match.eso_dp_id for match in result.matches] == ["ESO-C"]


def test_empty_catalog_results() -> None:
    for table in (None, Table()):
        result = map_simbad_results(targets(), table)
        assert result.objects == ()
        assert result.matches == ()


def test_name_lookup_uploads_literal_identifiers() -> None:
    from types import SimpleNamespace
    from eso_object_types.services import SimbadClient

    calls = []

    def query_tap(query, **kwargs):
        calls.append((query, kwargs))
        return None

    client = SimbadClient.__new__(SimbadClient)
    client.client = SimpleNamespace(hardlimit=200000, query_tap=query_tap)
    result = client.query_name_batch([
        SearchTarget("name-1", 10.0, -20.0, 1 / 3600, ("ESO-A",), "A' name_%")
    ])
    assert result.objects == ()
    query, kwargs = calls[0]
    assert "A' name_%" not in query
    assert kwargs["targets"]["target_name"][0] == "A' name_%"
    assert kwargs["targets"]["ra_deg"][0] == 10.0


def test_name_lookup_uploads_alternate_names_under_one_key() -> None:
    from types import SimpleNamespace
    from eso_object_types.services import SimbadClient

    calls = []
    client = SimbadClient.__new__(SimbadClient)
    client.client = SimpleNamespace(
        hardlimit=200000, query_tap=lambda query, **kwargs: calls.append(kwargs)
    )
    client.query_name_batch([
        SearchTarget(
            "name-1", 10.0, -20.0, 1 / 3600, ("ESO-A",), "STD",
            alternate_names=("eps Aqr",),
        )
    ])
    upload = calls[0]["targets"]
    assert list(upload["search_key"]) == ["name-1", "name-1"]
    assert list(upload["target_name"]) == ["STD", "eps Aqr"]


def test_simbad_falls_back_to_tabledata_on_non_ascii_char() -> None:
    from types import SimpleNamespace
    from eso_object_types.services import SimbadClient

    def binary_query_tap(query, **kwargs):
        raise UnicodeDecodeError("ascii", b"O6I\xce\xa0", 3, 4, "not ascii")

    calls = []

    def run_async(query, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(to_table=lambda: None)

    client = SimbadClient.__new__(SimbadClient)
    client.client = SimpleNamespace(
        hardlimit=200000,
        timeout=3600,
        query_tap=binary_query_tap,
        tap=SimpleNamespace(run_async=run_async),
    )
    targets = [
        SearchTarget(f"k{i}", 10.0, -20.0, 1 / 3600, ("ESO-A",)) for i in range(1001)
    ]
    result = client.query_batch(targets)
    assert result.objects == ()
    (kwargs,) = calls
    assert kwargs["FORMAT"] == "votable/td"
    assert kwargs["RESPONSEFORMAT"] == "votable/td"
    assert kwargs["maxrec"] == 200000
    assert len(kwargs["uploads"]["targets"]) == 1001


def test_eso_fetch_requests_maxrec_equal_to_limit() -> None:
    from eso_object_types.services import EsoClient

    calls = []

    class FakeResult:
        def to_table(self) -> Table:
            return Table(
                names=(
                    "dp_id", "obs_publisher_did", "target_name", "s_ra",
                    "s_dec", "s_fov", "s_region", "instrument_name",
                    "access_url",
                ),
                rows=[("ESO-A", "ivo://x", "T", 10.0, -20.0, 0.001, None,
                       "UVES", None)],
            )

    class FakeService:
        def search(self, query, maxrec=None):
            calls.append((query, maxrec))
            return FakeResult()

    client = EsoClient.__new__(EsoClient)
    client.service = FakeService()
    observations = client.fetch_observations(50_000, 2.0)

    assert len(observations) == 1
    assert calls[0][1] == 50_000
    assert "TOP 50000" in calls[0][0]
