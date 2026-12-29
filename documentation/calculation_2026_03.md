# How Hiilikartta calculates carbon stocks

This guide describes the 2026 model in [the backend calculator](../app/calculator/calculator.py). The [2025](calculation_2025.md) and [2024](calculation_2024.md) guides describe earlier models.

## Reading a report

Each point is the **stock** stored in vegetation or soil in that year. To find the change between two years, subtract the earlier stock from the later one. To estimate the effect of a plan, compare the two series **in the same year**, using the same forestry scenario.

| Report series | Meaning |
| --- | --- |
| `nochange` · Ilman kaavaa | Existing land use continues. Forests still follow the selected management scenario. |
| `planned` · Kaava | The plan changes land cover after the calculation year. The share left in its existing use still follows the same forestry scenario. |

Both series start at the same modeled stock. The first point is the worker's calendar year. Later points are the five-year milestones from 2030 through 2080 that are strictly later than that year. A run in 2026 reports 2026, 2030, 2035 and so on. A run in 2030 starts at 2030 and next reports 2035.

The plan's `forestry_scenario` selects the `Scen` rows in both forest tables. Each selection produces **both** report series.

| ID | Management | How the model treats an unusually high inventory stock |
| --- | --- | --- |
| `1` (default) | Managed forest · talousmetsä | May infer a harvest in 2021 under the [rule below](#when-the-model-infers-a-harvest). |
| `2` | No logging | Uses scenario 2 curves directly without the harvest test. |
| `3` | Recreational forest · virkistysmetsä | Uses scenario 3 curves directly without the harvest test. |

Source stocks use tonnes of carbon per hectare (tC/ha). Multiply by hectares and by `44/12` to express the stored carbon as tonnes of CO₂ (tCO₂). A stock of 96 tC/ha equals 352 tCO₂/ha. Annual rates have an additional time unit, such as tC/ha/year.

## Inputs

[Upload a plan](../README.md#typical-client-flow) as a zipped vector dataset. Supply polygon or multipolygon coordinates in **EPSG:4326** (longitude, latitude). The [upload handler](../app/main.py) assigns this CRS even when the file declares another one. Reproject other data before uploading. The service filters out non-polygons, attempts to repair invalid geometries with `buffer(0)` and computes area in EPSG:3067. It recalculates area from the geometry.

Each feature needs a `zoning_code`. Provide a stable `id` to identify the feature in the report. The optional percentages describe shares of the whole feature. They do not locate the buildings or new vegetation within it.

| Property | Finnish alias | Default | Effect in future planned years |
| --- | --- | ---: | --- |
| `landuse_built` | `rakennettu` | 0 | Contributes zero vegetation and soil stock. |
| `landuse_existing` | `aiempi_maanpeite` | 100 | Retains this fraction of the projected no-plan stocks. |
| `landuse_new_open_vegetation` | `uusi_avoin_kasvipeite` | 0 | Retains a share of the 2023 soil and accrues open-cover uptake. |
| `landuse_new_tree_vegetation` | `uusi_puustoinen_kasvipeite` | 0 | Retains a share of the 2023 soil and accrues tree-cover uptake. |
| `soil_change_new_vegetation_pct` | `maaperan_muutos_uuden_kasvipeitteen_alueilla` | 0 | Reduces the soil inherited by **both** new vegetation shares. A value of 30 retains 70% of that stock. |

Omit all four land-use properties to keep 100% existing cover. If you include any, supply all four for every feature, including zeros. Each must be between 0 and 100. The calculator accepts totals within 0.000001 percentage points of 100 as supplied, normalizes larger deviations up to 0.01 points, and rejects larger discrepancies. The soil-loss percentage is separate from the sum and ranges from 0 to 100.

The calculator also accepts each Finnish alias with its first letter capitalized. A usable English value takes precedence. Use numeric values or dot decimals for feature properties. The comma-decimal support described below applies to the model files.

## The no-plan calculation

### How much land contributes

The [GIS query](../app/db/gis.py) uses two aligned 16 m raster grids in EPSG:3067. Tiles within each layer must be non-overlapping. The two layers can have different tile boundaries.

| Source | Use |
| --- | --- |
| `luke_mvmisegmentit_id_kokomaa` | Assigns cells to forest segments. |
| `luke_mvmisegmentit_muuttujat_kokomaa` | Supplies 2021 segment `Age`, `Carbon` in tC/ha and the attributes used to select curves. |
| `hiilikartta_maaperanhiili_2023_tcha` | Supplies 2023 soil stock in tC/ha, including land outside forest segments. |
| `maakunta` | Selects the region for new vegetation rates by greatest intersection area. |

The worker looks up the region and reads the rasters in sequence when either [GIS concurrency limit](../README.md#operational-behavior-gis-throttling) is one. With at least two slots configured at both levels, it runs the two queries in parallel. Both paths use the same area and stock calculations.

The query clips each grid with a one-cell margin to avoid dropping partially covered rows, joins cells by feature and grid coordinates, and measures overlap against the original geometry. A cell can contribute soil without a forest segment, or biomass without a valid soil sample.

- **Soil** always uses the exact area inside the polygon, including partial cells.
- **Biomass** uses the exact area up to and including 5 ha. Above 5 ha it counts 0.0256 ha for each cell whose center lies inside or on the boundary. The threshold uses the sum of input areas in one calculator call. The [worker](../app/saq_worker.py) normally submits one feature at a time.

The 2021 vegetation raster is a legacy source. The current model takes biomass from the segment inventory.

### Selecting a forest curve

The calculator matches biomass and soil independently using `(Scen, Region, Maingroup, Soiltype, Drainage, Fertility, Species)`. The segment supplies `Region`. The feature's `maakunta` lookup is used separately for changed-land rates.

For each matched key, choose the largest `InitAge` no greater than the stand's 2021 age. If that age is below every available bucket, choose the smallest. For a reporting year `y`, read the column at

```text
offset(y) = Age − InitAge + (y − 2021)
```

Clamp each lookup to the first or last available column if necessary. For example, a stand aged 53 in 2021 on an `InitAge = 50` row uses `year3` in 2021, `year5` in 2023 and `year62` in 2080. The year number is a position on the row.

### Ordinary biomass projection

For each segment, scale its 2021 inventory by the change on its biomass curve `B`.

```text
biomass(y) in tC/ha = Carbon × B(offset(y)) / B(offset(2021))
```

If the denominator is zero or negative, keep the measured stock constant. Without usable inventory carbon or a matched biomass curve, the segment contributes no ordinary biomass. Multiply the projected tC/ha by the segment hectares inside the feature and by `44/12`, then sum across segments.

### When the model infers a harvest

Only scenario 1 compares the 2021 inventory with the originally matched biomass row. The model requires a usable `Carbon` and `MaxCarbon` and both comparisons must pass.

```text
Carbon ≥ (2/3) × MaxCarbon
Carbon ≥ 3 × B(offset(2021))
```

This is a modeling assumption. The inventory contains no observed harvest date. The rule treats 2021 as the point immediately before a cut and starts regrowth that same year. This can affect even the first reported stock.

The switch requires an `InitAge = 0` row for **both** biomass and soil under the same key. If either is missing, keep the original matches. If both exist, set `offset(y) = y − 2021` on the two new rows.

Use the regeneration row's **absolute** biomass at that offset. Its `year0` value is the residual after removal. Never multiply the pre-cut stock by the ratio of mature biomass to this small residual. For example, with 92.58 tC/ha in the inventory, a residual of 1.615 and `year59` of 97.78, the 2080 stock is **97.78 tC/ha**. The formula also works with a zero residual.

### Soil inside and outside forest

First sum the valid 2023 soil cells across the entire polygon. Call this stock `S2023`. For each segment `i` with a matched soil curve `Sᵢ`, let `S2023ᵢ` be the portion of that same baseline inside the segment. Both stocks below are in tCO₂.

```text
S2023           = Σ(cell tC/ha × overlap ha) × 44/12
scaleᵢ(y)       = Sᵢ(offsetᵢ(y)) / Sᵢ(offsetᵢ(2023))
soil_nochange(y) = S2023 + Σ S2023ᵢ × (scaleᵢ(y) − 1)
```

Adding only the change counts each portion of the baseline once. After a modeled harvest the 2023 denominator is `year2` on the regeneration soil row. Soil remains anchored to the raster even when biomass restarts.

Use a scale of one where the 2023 curve value is non-positive or the segment, age, required attributes or soil curve are unavailable. A missing biomass match alone does not prevent a soil projection. On an undisturbed field with no matched forest, soil stays at its 2023 stock. The supplied rates describe newly established vegetation and provide no annual change for an unchanged field.

## The planned calculation

For the calculation year, copy both no-plan stocks. In later years the built share contributes zero, existing land follows its projected stocks, and new vegetation starts with the retained share of **2023** soil. The model distributes these shares proportionally over the feature.

Use the `natcode` of the region with the largest overlap as integer `Maakunta` and the trimmed `zoning_code` as `Lyhenne`. The first matching row supplies four annual rates. If there is no match, all four rates are zero. The plan's construction and retention rules still apply.

Let `A` be the feature area in hectares, `e` the existing fraction, `o` the new open fraction and `t` the new tree fraction. Divide the input percentages by 100. Convert each source rate to tCO₂/ha/year by multiplying by `44/12`. The rates `v_open` and `v_tree` apply to biomass, and `s_open` and `s_tree` to soil.

```text
years = reporting year − calculation year
retention = 1 − soil_change_new_vegetation_pct / 100

bio_planned(y)  = e × bio_nochange(y)
                + A × years × (o × v_open + t × v_tree)

soil_planned(y) = e × soil_nochange(y)
                + (o + t) × retention × S2023
                + A × years × (o × s_open + t × s_tree)
```

The annual terms use the full planned area of each new cover type, including parts without soil observations. The retention factor applies only to the inherited stock.

**Powerlines.** For `ENsl` and `ENslja`, replace just the `A × years × t × v_tree` term with `t × Σ(segment ha × (P(years) − P(0))) × 44/12`. Select the biomass curve `P` using the forestry scenario, the segment's age bucket and `Maingroup = 4`. Read it from `year0` at plan start. Segments without a matching powerline curve contribute zero to this term. The open vegetation and soil terms are unchanged.

### Worked example for a field

Take one hectare of field without forest segments. Its 2023 soil raster averages 96 tC/ha. A plan calculated in 2026 assigns 55% to buildings, 8% to existing cover, 19% to new open vegetation and 18% to new tree cover. There is no additional soil loss on new vegetation. Both new cover types have a soil rate of 0.1 tC/ha/year.

| Step | Calculation | Soil stock or uptake |
| --- | --- | ---: |
| 2026, both series | `96 × 44/12` | 352 tCO₂ |
| 2080, no plan | Unchanged field | 352 tCO₂ |
| Retained after construction | `352 × (0.08 + 0.19 + 0.18)` | 158.4 tCO₂ |
| Uptake over 54 years | `54 × (0.19 + 0.18) × 0.1 × 44/12` | 7.326 tCO₂ |
| 2080, with plan | `158.4 + 7.326` | **165.726 tCO₂** |

## Reading the API fields

The [API](../app/main.py) includes `forestry_scenario` at plan level and in finished report metadata. In a finished `GET /calculation` response, `data.areas` contains a GeoJSON feature per successful calculation and `data.totals` contains a single aggregate feature. `GET /plan` and `GET /plan/external` expose the report under `report_data`.

| Example property | Meaning |
| --- | --- |
| `bio_carbon_total_nochange_2080` | Vegetation stock without the plan, in tCO₂ |
| `ground_carbon_total_planned_2080` | Soil stock with the plan, in tCO₂ |
| `ground_carbon_ha_planned_2080` | Planned soil stock divided by the full area in hectares, in tCO₂/ha |
| `area` | Area in m². Individual features also include `area_ha`, `natcode` and the resolved percentages. |
| `soil_valid_area_ha` | Hectares with valid 2023 soil measurements, including measured zeros |

Both stock types have `total` and `ha` fields for each year and series. Add biomass and soil for the combined stock using the same unit, series and year.

**Check coverage before interpreting a zero.** NoData and non-finite soil cells add neither stock nor coverage. Zero coverage means no valid observations. With partial coverage, only the measured part contributes to the baseline. The per-hectare denominator remains the full feature area. Compare `soil_valid_area_ha` with `area / 10000`. Older saved features may lack coverage, in which case the worker omits it from the aggregate too.

**Check the feature count.** The worker can skip a timed-out feature or one that exhausts its retries. Compare the number of returned features with `total_indices`. Plan totals sum the returned stocks and coverage, while plan area is the geometric union. Overlapping features count their shared stock twice and their shared area once. Use non-overlapping features for plan totals.

Stored reports keep their original values. Recalculate to apply a newer model or updated source tables.

## Model files and checks

The [loader](../app/utils/data_loader.py) reads three private semicolon-delimited files from `/app/data`. The API and worker load them at startup.

| File | Contents |
| --- | --- |
| `Hiilikartta_Veg_20260415.csv` | Biomass keys, `InitAge`, `MaxCarbon` and `year0` through `year85` |
| `Hiilikartta_Soil_20260415.csv` | Soil keys, `InitAge` and `year0` through `year85` |
| `Hiilikartta_Kasvillisuuden_ja_maaperan_hiilensidonta_kayttotarkoitusluokittain_20260420.csv` | `Maakunta`, `Luokka_jarjestys`, `Luokka`, `Lyhenne` and the four annual rates below |

| Cover | Biomass rate column | Soil rate column |
| --- | --- | --- |
| Open | `Uusi_avoin_kasvillisuus_kasvillisuuden_hiilensidonta_t_C` | `Uusi_avoin_kasvillisuus_maaperan_hiilensidonta_t_C` |
| Tree | `Uusi_puustoinen_kasvillisuus_kasvillisuuden_hiilensidonta_t_C` | `Uusi_puustoinen_kasvillisuus_maaperan_hiilensidonta_t_C` |

The curve tables must expose the same scenario IDs. They use decimal commas. Duplicate curve keys including `InitAge` keep the first row. The annual rate loader accepts comma and dot decimals, including mixed conventions within a column. Zero is valid. An empty table, extra fields, a missing rate column or an empty, malformed or non-finite rate fails loading before the table is cached.

Regression checks cover [harvest timing and fallback](../tests/modules/calculator/test_forest_reset.py), [field stock and planned shares](../tests/modules/calculator/test_soil_stock.py), [raster boundaries](../tests/modules/db/test_gis.py) and [report delivery](../tests/api/main_test.py).
