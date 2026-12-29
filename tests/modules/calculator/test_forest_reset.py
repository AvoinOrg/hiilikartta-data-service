import json
from datetime import datetime
from unittest.mock import AsyncMock

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import box

from app.calculator import calculator
from app.utils import data_loader


async def _calculate(
    monkeypatch,
    *,
    scenario=1,
    carbon=92.58,
    age=53,
    residual=1.615,
    current_year=2026,
    missing_zero=None,
):
    class Clock(datetime):
        @classmethod
        def now(cls):
            return cls(current_year, 1, 1)

    monkeypatch.setattr(calculator, "datetime", Clock)
    key = dict(Region=1, Maingroup=2, Soiltype=3, Drainage=4, Fertility=5, Species=6)

    def curve(init_age, start):
        years = {f"year{i}": start + i for i in range(86)}
        return dict(key, Scen=scenario, InitAge=init_age, **years)

    biomass = [dict(curve(50, 17), MaxCarbon=120)]
    soil = [curve(50, 80)]
    if missing_zero != "biomass":
        biomass.append(dict(curve(0, 0), year0=residual, year59=97.78, MaxCarbon=120))
    if missing_zero != "soil":
        soil.append(curve(0, 40))
    monkeypatch.setattr(calculator, "_CURVE_TABLE_CACHE", {})
    monkeypatch.setattr(data_loader, "bm_curve_df", pd.DataFrame(biomass))
    monkeypatch.setattr(data_loader, "soil_curve_df", pd.DataFrame(soil))
    monkeypatch.setattr(calculator, "get_landuse_sequestration_df", pd.DataFrame)
    monkeypatch.setattr(
        calculator, "fetch_natcode_for_regions", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(
        calculator,
        "fetch_segment_areas_and_raster_sum_for_regions",
        AsyncMock(return_value=[(1, 7, 2.0, 2.0 * 63, 2.0)]),
    )
    variables = dict(key, kuvio=7, Age=age, Carbon=carbon)
    monkeypatch.setattr(
        calculator,
        "fetch_variables_for_ids",
        AsyncMock(return_value=([list(variables.values())], list(variables))),
    )
    zone = gpd.GeoDataFrame(
        [
            dict(
                geometry=box(400000, 6700000, 400200, 6700100),
                zoning_code="M",
                landuse_existing=50,
                landuse_built=50,
                landuse_new_open_vegetation=0,
                landuse_new_tree_vegetation=0,
            )
        ],
        crs=3067,
    )
    model = calculator.CarbonCalculator(
        zone.to_crs(4326).__geo_interface__, forestry_scenario=scenario
    )
    result = await model.calculate()
    return [
        json.loads(result[layer])["features"][0]["properties"]
        for layer in ("areas", "totals")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("residual", [1.615, 1e-12, 0])
@pytest.mark.parametrize("current_year", [2021, 2026])
async def test_cut_projects_absolute_post_harvest_stock(
    monkeypatch, residual, current_year
):
    reports = await _calculate(
        monkeypatch, residual=residual, current_year=current_year
    )
    current_stock = residual if current_year == 2021 else 5
    for props in reports:
        for year, stock in [(current_year, current_stock), (2030, 9), (2080, 97.78)]:
            for case in ("nochange", "planned"):
                share = 0.5 if case == "planned" and year > current_year else 1
                per_ha = stock * share * 44 / 12
                assert props[f"bio_carbon_ha_{case}_{year}"] == pytest.approx(per_ha)
                assert props[f"bio_carbon_total_{case}_{year}"] == pytest.approx(
                    2 * per_ha
                )
        # Soil still scales the 2023 raster stock from year2 on the reset row.
        assert props["ground_carbon_ha_nochange_2080"] == pytest.approx(
            63 * 99 / 42 * 44 / 12
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario, carbon, missing_zero",
    [
        (1, 75, None),  # Less than two thirds of MaxCarbon.
        (1, 92.58, "biomass"),
        (1, 92.58, "soil"),
        (2, 92.58, None),
        (3, 92.58, None),
    ],
)
async def test_without_reset_scales_measured_stocks(
    monkeypatch, scenario, carbon, missing_zero
):
    reports = await _calculate(
        monkeypatch, scenario=scenario, carbon=carbon, missing_zero=missing_zero
    )
    # Age 53 starts at year3 on the age-50 row, so 2080 uses year62.
    for props in reports:
        assert props["bio_carbon_ha_nochange_2080"] == pytest.approx(
            carbon * 79 / 20 * 44 / 12
        )
        assert props["ground_carbon_ha_nochange_2080"] == pytest.approx(
            63 * 142 / 85 * 44 / 12
        )


@pytest.mark.asyncio
async def test_age_zero_bucket_without_cut_still_scales_measured_stock(monkeypatch):
    reports = await _calculate(monkeypatch, age=3, carbon=4)
    for props in reports:
        assert props["bio_carbon_ha_nochange_2080"] == pytest.approx(
            4 * 62 / 3 * 44 / 12
        )
