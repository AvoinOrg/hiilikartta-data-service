import pytest
from sqlalchemy.sql import text

from app.db.gis import (
    _build_segment_areas_and_raster_sum_query,
    _build_weighted_raster_sum_ha_by_segment_query,
    _build_weighted_raster_sum_ha_query,
    fetch_weighted_raster_sum_ha_by_segment_for_regions,
    fetch_variables_for_ids,
    fetch_rasters_for_regions,
    fetch_bio_carbon_for_regions,
    fetch_ground_carbon_for_regions,
)
from app.db.connection import get_async_context_gis_db

# Constants
TEST_WKT = "POLYGON ((323383.0893000001 6823223.647, 323394.52799999993 6823222.464000002, 323405.9667999996 6823221.2809000015, 323412.03610000014 6823279.966600001, 323475.19799999986 6823273.434300002, 323469.12849999964 6823214.748599999, 323430.8428999996 6823218.7082, 323428.0423999997 6823191.629799999, 323399.5087000001 6823186.453400001, 323399.9550000001 6823183.9936, 323356.17059999984 6823176.0506, 323283.85250000004 6823162.931200001, 323275.90950000007 6823206.715599999, 323314.7742999997 6823213.766199999, 323314.1496000001 6823217.209899999, 323322.0208999999 6823218.637800001, 323321.2742999997 6823222.753400002, 323318.0575000001 6823241.262600001, 323322.8071999997 6823287.1844, 323323.01300000027 6823289.173700001, 323389.1588000003 6823282.332699999, 323383.0893000001 6823223.647))"
TEST_CRS = "3067"


# Test for fetch_variables_for_region
@pytest.mark.asyncio
async def test_fetch_variables_for_ids():
    async with get_async_context_gis_db() as session:
        rows, column_names = await fetch_variables_for_ids(["100", "2"], session)
        assert rows is not None
        assert isinstance(column_names, list)


@pytest.mark.asyncio
async def test_fetch_rasters_for_regions():
    async with get_async_context_gis_db() as session:
        rows = await fetch_rasters_for_regions([TEST_WKT, TEST_WKT], TEST_CRS, session)
        assert rows is not None


@pytest.mark.asyncio
async def test_fetch_bio_carbon_for_regions():
    async with get_async_context_gis_db() as session:
        result = await fetch_bio_carbon_for_regions(
            [TEST_WKT, TEST_WKT], TEST_CRS, session
        )
        assert result is not None
    # Add more assertions based on expected results


# # Test for fetch_ground_carbon_for_region
@pytest.mark.asyncio
async def test_fetch_ground_carbon_for_regions():
    async with get_async_context_gis_db() as session:
        result = await fetch_ground_carbon_for_regions(
            [TEST_WKT, TEST_WKT], TEST_CRS, session
        )
        assert result is not None


@pytest.mark.asyncio
async def test_fetch_weighted_raster_sum_ha_by_segment_for_regions():
    async with get_async_context_gis_db() as session:
        result = await fetch_weighted_raster_sum_ha_by_segment_for_regions(
            "hiilikartta_kasvillisuudenhiili_2021_tcha",
            [TEST_WKT, TEST_WKT],
            TEST_CRS,
            session,
        )
        assert result is not None


def test_build_weighted_raster_sum_ha_by_segment_query_binds_grid_to_ha():
    statement, params = _build_weighted_raster_sum_ha_by_segment_query(
        "hiilikartta_maaperanhiili_2023_tcha",
        f"('{TEST_WKT}')",
        int(TEST_CRS),
        simplify_calcs=True,
    )

    assert "grid_to_ha" in statement._bindparams
    assert params["grid_to_ha"] == pytest.approx(0.0256)
    assert "CAST(:grid_to_ha AS double precision)" in str(statement)


def test_build_weighted_raster_sum_ha_by_segment_query_uses_bbox_predicate():
    statement, _ = _build_weighted_raster_sum_ha_by_segment_query(
        "hiilikartta_maaperanhiili_2023_tcha",
        f"('{TEST_WKT}')",
        int(TEST_CRS),
        simplify_calcs=True,
    )

    sql = str(statement)
    assert "ST_ConvexHull(r.rast) && sp.sample_point" in sql
    assert "AND ST_Intersects(r.rast, sp.sample_point)" in sql


def test_build_weighted_raster_sum_ha_by_segment_query_reuses_exact_geometry():
    statement, _ = _build_weighted_raster_sum_ha_by_segment_query(
        "hiilikartta_maaperanhiili_2023_tcha",
        f"('{TEST_WKT}')",
        int(TEST_CRS),
        simplify_calcs=False,
    )

    sql = str(statement)
    assert sql.count("ST_Intersection((p).geom, g.geom)") == 1
    assert "segment_intersections AS" in sql
    assert "ST_PointOnSurface(si.intersect_geom) AS sample_point" in sql
    assert "WHERE NOT ST_IsEmpty(si.intersect_geom)" in sql
    assert "ST_ConvexHull(r.rast) && sp.sample_point" in sql


def test_build_weighted_raster_sum_ha_query_binds_grid_to_ha():
    statement, params = _build_weighted_raster_sum_ha_query(
        "hiilikartta_maaperanhiili_2023_tcha",
        f"('{TEST_WKT}')",
        int(TEST_CRS),
        simplify_calcs=True,
    )

    assert "grid_to_ha" in statement._bindparams
    assert params["grid_to_ha"] == pytest.approx(0.0256)
    assert "CAST(:grid_to_ha AS double precision)" in str(statement)


@pytest.mark.asyncio
@pytest.mark.parametrize("simplify", [False, True])
async def test_soil_keeps_partial_last_row_across_segment_boundary(simplify):
    # The polygon extends 2 m past a 28 x 32 soil raster. Its first 1 m
    # overlaps a segment, and its last 4 m overlap only part of cell row 32.
    wkt = (
        "POLYGON ((400255 6699500, 400450 6699500, 400450 6700000, "
        "400255 6700000, 400255 6699500))"
    )
    query, params = _build_segment_areas_and_raster_sum_query(
        "soil", f"('{wkt}'),('{wkt}')", 3067, simplify
    )
    # Shadow the source tables with synthetic rasters in a read-only query.
    statement = text(f"""
        WITH soil AS (
            SELECT ST_AddBand(
                ST_MakeEmptyRaster(28, 32, 400000, 6700000, 16, -16, 0, 0, 3067),
                '32BF'::text, 96, 'NaN'::double precision
            ) AS rast
        ),
        luke_mvmisegmentit_id_kokomaa AS (
            SELECT ST_AddBand(
                ST_MakeEmptyRaster(16, 32, 400000, 6700000, 16, -16, 0, 0, 3067),
                '32BSI'::text, 7, 2147483647
            ) AS rast
        )
        SELECT * FROM ({str(query).strip().rstrip(";")}) AS result
        """)
    async with get_async_context_gis_db() as session:
        rows = (await session.execute(statement, params)).fetchall()

    assert len(rows) == 4
    for order_num, segment_id, biomass_ha, soil_tc, soil_ha in rows:
        assert order_num in (1, 2)
        assert segment_id in (7, None)
        expected_ha = (1 if segment_id == 7 else 192) * 500 / 10000
        assert soil_ha == pytest.approx(expected_ha)
        assert soil_tc == pytest.approx(96 * expected_ha)
        if segment_id == 7:
            assert biomass_ha == pytest.approx(0 if simplify else expected_ha)
