import json
from datetime import datetime
from unittest.mock import AsyncMock

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import box

from app.calculator import calculator
from app.utils import data_loader

CO2 = 44 / 12
RATES = ";".join(("Maakunta", "Lyhenne", *data_loader.SEQUESTRATION_RATE_COLUMNS))
SHARES = dict(
    landuse_built=55,
    landuse_existing=8,
    landuse_new_open_vegetation=19,
    landuse_new_tree_vegetation=18,
)


@pytest.fixture
def rate_file(monkeypatch, tmp_path):
    path = tmp_path / "rates.csv"
    path.write_text(
        f"{RATES}\n01;A;0,2;0.3;0,1;0,1\n01;ENsl;0;0,3;0.1;0.2\n",
        encoding="utf-8-sig",
    )
    monkeypatch.setattr(data_loader, "LANDUSE_SEQUESTRATION_FILE", path)
    monkeypatch.setattr(data_loader, "landuse_sequestration_df", None)
    return path


@pytest.fixture
def calculate(monkeypatch, rate_file):
    class Clock(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 1, 1)

    monkeypatch.setattr(calculator, "datetime", Clock)
    monkeypatch.setattr(calculator, "_CURVE_TABLE_CACHE", {})
    key = dict(Region=1, Maingroup=2, Soiltype=3, Drainage=4, Fertility=5, Species=6)
    curve = dict(key, Scen=1, InitAge=20)
    biomass = dict(curve, **{f"year{i}": 10 + i for i in range(60)})
    soil = dict(curve, **{f"year{i}": 102 - i for i in range(60)})
    monkeypatch.setattr(
        data_loader,
        "bm_curve_df",
        pd.DataFrame([biomass, dict(biomass, Maingroup=4)]),
    )
    monkeypatch.setattr(
        data_loader,
        "soil_curve_df",
        pd.DataFrame([soil, dict(soil, Species=7, year2=0)]),
    )
    forest = dict(key, kuvio=1, Age=20, Carbon=10)
    variables = [
        forest,
        # No variables for segment 2.
        dict(forest, kuvio=3, Age=None),
        dict(forest, kuvio=4, Species=8),  # No curve.
        dict(forest, kuvio=5, Drainage=None),
        dict(forest, kuvio=6, Species=7),  # Zero curve denominator.
    ]
    rows = [list(row.values()) for row in variables]
    monkeypatch.setattr(
        calculator,
        "fetch_variables_for_ids",
        AsyncMock(return_value=(rows, list(forest))),
    )

    async def run(areas, raster_rows, zoning_code="A", **props):
        features = []
        for i, ha in enumerate(areas):
            x = 400000 + i * 1000
            geom = box(x, 6700000, x + ha * 100, 6700100)
            features.append(dict(geometry=geom, zoning_code=zoning_code, **props))
        zone = gpd.GeoDataFrame(features, crs=3067)
        monkeypatch.setattr(
            calculator,
            "fetch_natcode_for_regions",
            AsyncMock(return_value=[(i + 1, "01") for i in range(len(areas))]),
        )
        fetch = AsyncMock(return_value=raster_rows)
        monkeypatch.setattr(
            calculator, "fetch_segment_areas_and_raster_sum_for_regions", fetch
        )
        model = calculator.CarbonCalculator(zone.to_crs(4326).__geo_interface__)
        result = await model.calculate()
        assert fetch.await_args.kwargs["simplify_calcs"] is (sum(areas) > 5)
        return json.loads(result["areas"]), _totals(result)

    return run


def _totals(result):
    return json.loads(result["totals"])["features"][0]["properties"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ha,loss", [(6.03223, 0), (1.25, 30)])
async def test_field_stock_and_planned_shares(calculate, ha, loss):
    areas, total = await calculate(
        [ha],
        [(1, None, ha, ha * 96, ha)],
        **SHARES,
        soil_change_new_vegetation_pct=loss,
    )
    calculator.fetch_variables_for_ids.assert_not_awaited()
    for props in (areas["features"][0]["properties"], total):
        assert props["soil_valid_area_ha"] == pytest.approx(ha)
        for year in (2026, *range(2030, 2081, 5)):
            assert props[f"ground_carbon_ha_nochange_{year}"] == pytest.approx(352)
            assert props[f"ground_carbon_total_nochange_{year}"] == pytest.approx(
                ha * 352
            )
            assert props[f"bio_carbon_total_nochange_{year}"] == 0
            elapsed = year - 2026
            soil = 352
            if elapsed:
                soil = (
                    352 * (0.08 + 0.37 * (1 - loss / 100)) + 0.37 * 0.1 * CO2 * elapsed
                )
            assert props[f"ground_carbon_total_planned_{year}"] == pytest.approx(
                ha * soil
            )
            assert props[f"bio_carbon_ha_planned_{year}"] == pytest.approx(
                (0.19 * 0.2 + 0.18 * 0.3) * CO2 * elapsed
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("ha,biomass_ha", [(2, 0.01), (6, 0)])
async def test_only_matched_forest_changes_in_mixed_polygon(calculate, ha, biomass_ha):
    # A boundary fragment can contain no biomass center in simplified mode.
    rows = [(1, 1, biomass_ha, 0.01 * 80, 0.01)]
    rows.extend((1, i, 0.1, 0.1 * 50, 0.1) for i in range(2, 7))
    rows.append((1, None, ha - 0.51, (ha - 0.51) * 96, ha - 0.51))
    _, total = await calculate([ha], rows, **SHARES)
    stable = 0.5 * 50 + (ha - 0.51) * 96
    base = stable + 0.01 * 80
    for year, factor in [(2026, 0.97), (2030, 0.93), (2080, 0.43)]:
        projected = stable + 0.01 * 80 * factor
        planned = projected
        if year > 2026:
            planned = 0.08 * projected + 0.37 * (base + ha * 0.1 * (year - 2026))
        assert total[f"ground_carbon_total_nochange_{year}"] == pytest.approx(
            projected * CO2
        )
        assert total[f"ground_carbon_total_planned_{year}"] == pytest.approx(
            planned * CO2
        )


@pytest.mark.asyncio
async def test_valid_zero_nodata_and_partial_coverage_survive_worker_totals(calculate):
    areas, total = await calculate(
        [1, 1, 1, 1],
        [(1, None, 1, 0, 1), (2, 1, 1, None, None), (3, None, 0.25, 24, 0.25)],
    )
    props = [feature["properties"] for feature in areas["features"]]
    assert [p["soil_valid_area_ha"] for p in props] == [1, 0, 0.25, 0]
    assert [p["ground_carbon_ha_nochange_2030"] for p in props] == pytest.approx(
        [0, 0, 88, 0]
    )
    assert props[1]["bio_carbon_total_nochange_2030"] == pytest.approx(19 * CO2)
    assert total["soil_valid_area_ha"] == 1.25
    assert total["ground_carbon_total_nochange_2030"] == pytest.approx(88)

    # The worker rebuilds the plan from stored report features. Older
    # features have no coverage field, so the aggregate becomes unknown.
    for legacy_count in (0, 1, len(props)):
        for feature in props[:legacy_count]:
            feature.pop("soil_valid_area_ha", None)
        worker = calculator.CarbonCalculator(areas, sort_col="none")
        saved = _totals(await worker.calculate_totals())
        assert saved.get("soil_valid_area_ha") == (None if legacy_count else 1.25)
        assert saved["ground_carbon_total_nochange_2030"] == pytest.approx(88)


@pytest.mark.asyncio
@pytest.mark.parametrize("built", [0, 100])
async def test_powerline_tree_biomass_uses_curve_and_soil_uses_rates(calculate, built):
    _, total = await calculate(
        [1],
        [(1, 1, 1, 96, 1)],
        zoning_code="ENsl",
        landuse_built=built,
        landuse_existing=0,
        landuse_new_open_vegetation=0,
        landuse_new_tree_vegetation=100 - built,
    )
    share = 1 - built / 100
    assert total["bio_carbon_total_planned_2030"] == pytest.approx(share * 4 * CO2)
    assert total["ground_carbon_total_planned_2030"] == pytest.approx(
        share * (96 + 0.2 * 4) * CO2
    )


def test_all_rate_columns_accept_mixed_decimals_and_zero(rate_file):
    rate_file.write_text(
        f"{RATES}\n01;A;0,1;0,1;0,1;0,1\n01;B;0;0;0;0\n01;C;0.2;0.2;0.2;0.2\n"
    )
    df = data_loader.get_landuse_sequestration_df()
    for col in data_loader.SEQUESTRATION_RATE_COLUMNS:
        assert df[col].tolist() == [0.1, 0, 0.2]


@pytest.mark.parametrize("column", data_loader.SEQUESTRATION_RATE_COLUMNS)
@pytest.mark.parametrize("invalid", ["", "bad", "1,2.3", "NaN", "inf", "-inf"])
def test_invalid_rates_fail_before_caching(rate_file, column, invalid):
    values = ["0"] * 4
    values[data_loader.SEQUESTRATION_RATE_COLUMNS.index(column)] = invalid
    rate_file.write_text(f"{RATES}\n01;A;{';'.join(values)}\n")
    with pytest.raises(ValueError, match=column):
        data_loader.get_landuse_sequestration_df()
    assert data_loader.landuse_sequestration_df is None


@pytest.mark.parametrize(
    "rows,reason",
    [
        ("", "no data rows"),
        ("01;A;0,2;0,2;0,1;0,1;\n", "more fields than the header"),
    ],
)
def test_malformed_rate_table_fails_before_caching(rate_file, rows, reason):
    rate_file.write_text(f"{RATES}\n{rows}")
    with pytest.raises(ValueError, match=reason) as exc:
        data_loader.get_landuse_sequestration_df()
    assert rate_file.name in str(exc.value)
    assert data_loader.landuse_sequestration_df is None
