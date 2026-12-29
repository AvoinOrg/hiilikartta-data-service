# Preparing a GeoPackage for calculation tests

[The converter](../tests/data/gpkg_to_testdata.py) creates a ZIP of GeoJSON polygons for `POST /calculation`. It **replaces all source properties** with test values. Use it for controlled fixtures. To test real zoning differences, prepare a file that preserves the individual [feature inputs](calculation_2026_03.md#inputs).

## Create a fixture

Run this from the repository root in an environment with the project dependencies.

```bash
python tests/data/gpkg_to_testdata.py \
    tests/data/test_data_2026_04_15.gpkg \
    /tmp/hiilikartta-example.zip \
    --zoning-code AK \
    --landuse 20,40,30,10
```

The four percentages mean 20% built, 40% new open vegetation, 30% new tree vegetation and 10% existing cover. The calculator looks up new vegetation rates using `AK` and the region with the largest overlap. Forest curves depend on the inventory and the request's `forestry_scenario`.

| Option | Effect on every output feature |
| --- | --- |
| `--zoning-code CODE` | Required short code for the rate table. |
| `--landuse built,new_open,new_tree,existing` | Four percentages totaling 100. Omit to use 100% existing cover. |
| `--layer LAYER_NAME` | Read that layer. The default is the first layer reported by Fiona. |
| `--name-prefix PREFIX` | Generate names such as `test-area-1`, with `test-area` as the default prefix. |

The converter requires a declared source CRS. It reprojects to EPSG:4326, keeps polygons and multipolygons, attempts `buffer(0)` repairs and drops remaining invalid geometries. This reprojection matters because the [upload handler](../app/main.py) assigns EPSG:4326 to uploaded coordinates as supplied.

Each feature gets a fresh UUID, name, zoning code, area in hectares calculated in EPSG:3067, display properties and any requested shares. The backend recomputes area from the geometry. The converter calls the ZIP entry `file` to match the existing fixture. The API requires the multipart field `file` and a GeoPandas-readable archive.

## Check the result

1. Follow the [upload and polling example](../README.md#typical-client-flow) with the new ZIP. Check that the area count, geometry, shares, scenario and `soil_valid_area_ha` match the intended case.
2. Check expected stocks against an independent calculation using the source data and [model formulas](calculation_2026_03.md). A response copied from the calculator alone cannot establish that a new value is correct.
3. For an automated regression, use [the API tests](../tests/api/main_test.py) as a template. The existing test reads [the small polygon](../tests/data/test-data-small-polygon.zip) and [its expected report](../tests/data/test-data-small-polygon-results.geojson). Pass the new paths into parameterized helpers or add a separate test. Preserve the matching IDs when updating a pair because regenerating a ZIP creates new ones.
4. The API fixture freezes the calculation year at 2026 and allows a 15% margin for nonzero numeric values. Its totals helper assumes non-overlapping features. Use focused [calculator tests](../tests/modules/calculator/) for exact formula checks, missing measurements and boundary cases.
