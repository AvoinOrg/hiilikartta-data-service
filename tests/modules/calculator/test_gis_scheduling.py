import asyncio

import pytest

from app.calculator import calculator
from app.config import get_settings
from app.db.errors import GisRetryLaterError


@pytest.mark.asyncio
@pytest.mark.parametrize("local,distributed,peak", [(1, 5, 1), (3, 1, 1), (2, 2, 2)])
async def test_initial_queries_respect_both_limits(
    monkeypatch, local, distributed, peak
):
    settings = get_settings()
    monkeypatch.setattr(settings, "gis_local_max_concurrent", local)
    monkeypatch.setattr(settings, "gis_distributed_max_concurrent", distributed)
    active = maximum = 0

    async def query(*args, **kwargs):
        nonlocal active, maximum
        if active >= min(local, distributed):
            raise GisRetryLaterError("No slot available")
        active += 1
        maximum = max(maximum, active)
        try:
            await asyncio.sleep(0)
            return "raster" if "simplify_calcs" in kwargs else "region"
        finally:
            active -= 1

    monkeypatch.setattr(calculator, "fetch_natcode_for_regions", query)
    monkeypatch.setattr(
        calculator, "fetch_segment_areas_and_raster_sum_for_regions", query
    )
    region, raster = await calculator._fetch_region_and_raster_rows([], False)
    assert (region, raster) == ("region", "raster")
    assert maximum == peak


@pytest.mark.asyncio
@pytest.mark.parametrize("local", [1, 2])
async def test_capacity_error_leaves_no_queries_running(monkeypatch, local):
    settings = get_settings()
    monkeypatch.setattr(settings, "gis_local_max_concurrent", local)
    monkeypatch.setattr(settings, "gis_distributed_max_concurrent", 2)
    failure = GisRetryLaterError("GIS at capacity", retry_in_seconds=12)
    calls = []

    async def region(*args):
        await asyncio.sleep(0)
        raise failure

    async def raster(*args, **kwargs):
        calls.append("started")
        try:
            await asyncio.Future()
        finally:
            calls.append("released")

    monkeypatch.setattr(calculator, "fetch_natcode_for_regions", region)
    monkeypatch.setattr(
        calculator, "fetch_segment_areas_and_raster_sum_for_regions", raster
    )
    with pytest.raises(GisRetryLaterError) as exc:
        await asyncio.wait_for(calculator._fetch_region_and_raster_rows([], True), 2)
    assert exc.value is failure
    assert calls == ([] if local == 1 else ["started", "released"])
