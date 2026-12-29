from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

from app.utils.logger import get_logger

logger = get_logger(__name__)

data_path = Path("data")

DEFAULT_FORESTRY_SCENARIO = 1
BIOMASS_CURVE_FILE = data_path / "Hiilikartta_Veg_20260415.csv"
SOIL_CURVE_FILE = data_path / "Hiilikartta_Soil_20260415.csv"
LANDUSE_SEQUESTRATION_FILE = (
    data_path
    / "Hiilikartta_Kasvillisuuden_ja_maaperan_hiilensidonta_kayttotarkoitusluokittain_20260420.csv"
)
SEQUESTRATION_COL_VEG_OPEN = "Uusi_avoin_kasvillisuus_kasvillisuuden_hiilensidonta_t_C"
SEQUESTRATION_COL_VEG_TREE = (
    "Uusi_puustoinen_kasvillisuus_kasvillisuuden_hiilensidonta_t_C"
)
SEQUESTRATION_COL_SOIL_OPEN = "Uusi_avoin_kasvillisuus_maaperan_hiilensidonta_t_C"
SEQUESTRATION_COL_SOIL_TREE = "Uusi_puustoinen_kasvillisuus_maaperan_hiilensidonta_t_C"

SEQUESTRATION_RATE_COLUMNS = (
    SEQUESTRATION_COL_VEG_OPEN,
    SEQUESTRATION_COL_VEG_TREE,
    SEQUESTRATION_COL_SOIL_OPEN,
    SEQUESTRATION_COL_SOIL_TREE,
)
CURVE_KEY_COLUMNS = [
    "Scen",
    "Region",
    "Maingroup",
    "Soiltype",
    "Drainage",
    "Fertility",
    "Species",
    "InitAge",
]

bm_curve_df: pd.DataFrame | None = None
soil_curve_df: pd.DataFrame | None = None
landuse_sequestration_df = None


def _load_curve_file(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, sep=";", decimal=",", encoding="utf-8-sig")
    df.columns = [str(col).strip() for col in df.columns]
    df = df.drop_duplicates().copy()

    missing_cols = [col for col in CURVE_KEY_COLUMNS if col not in df.columns]
    if missing_cols:
        raise ValueError(f"{path} is missing required columns: {missing_cols}")

    duplicate_mask = df.duplicated(subset=CURVE_KEY_COLUMNS, keep=False)
    if duplicate_mask.any():
        sample_keys = (
            df.loc[duplicate_mask, CURVE_KEY_COLUMNS]
            .drop_duplicates()
            .head(5)
            .to_dict("records")
        )
        logger.warning(
            f"{path} contains duplicate curve rows for keys (keeping first): {sample_keys}"
        )
        df = df.drop_duplicates(subset=CURVE_KEY_COLUMNS, keep="first")

    return df


def _curve_scenarios(df: pd.DataFrame) -> tuple[int, ...]:
    return tuple(sorted(df["Scen"].dropna().astype(int).unique().tolist()))


def _scenario_label(scenarios: Iterable[int]) -> str:
    return "(" + ", ".join(str(item) for item in scenarios) + ")"


def validate_forestry_scenario(forestry_scenario: int) -> int:
    scenario = int(forestry_scenario)
    valid_scenarios = get_available_forestry_scenarios()
    if scenario not in valid_scenarios:
        raise ValueError(
            "forestry_scenario must be one of "
            f"{_scenario_label(valid_scenarios)}, got {scenario}"
        )
    return scenario


def load_bm_curves() -> None:
    global bm_curve_df
    bm_curve_df = _load_curve_file(BIOMASS_CURVE_FILE)


def load_soil_curves() -> None:
    global soil_curve_df
    soil_curve_df = _load_curve_file(SOIL_CURVE_FILE)


def load_landuse_sequestration():
    global landuse_sequestration_df
    df = pd.read_csv(
        LANDUSE_SEQUESTRATION_FILE,
        sep=";",
        encoding="utf-8-sig",
        dtype=str,
    )
    if df.empty:
        raise ValueError(f"{LANDUSE_SEQUESTRATION_FILE} has no data rows")
    # Pandas treats extra fields in the first record as an implicit index,
    # shifting every rate into the wrong column even if the values are numeric.
    if not isinstance(df.index, pd.RangeIndex):
        raise ValueError(
            f"{LANDUSE_SEQUESTRATION_FILE} has more fields than the header "
            "in its first data row"
        )
    df.columns = df.columns.str.strip()
    for col in SEQUESTRATION_RATE_COLUMNS:
        if col not in df:
            raise ValueError(f"{LANDUSE_SEQUESTRATION_FILE} is missing {col}")
        # A single coefficient column can contain both decimal conventions.
        rates = pd.to_numeric(
            df[col].str.strip().str.replace(",", ".", regex=False), errors="coerce"
        )
        invalid = ~np.isfinite(rates)
        if invalid.any():
            raise ValueError(
                f"Invalid rate in {LANDUSE_SEQUESTRATION_FILE}, "
                f"column {col}, row {invalid.argmax() + 2}"
            )
        df[col] = rates
    df["Maakunta"] = df["Maakunta"].astype(int)
    df["Lyhenne"] = df["Lyhenne"].str.strip()
    landuse_sequestration_df = df.set_index(["Maakunta", "Lyhenne"])


def get_bm_curve_df() -> pd.DataFrame:
    if (bm_curve_df is None) or (len(bm_curve_df) == 0):
        load_bm_curves()
    return bm_curve_df


def get_soil_curve_df() -> pd.DataFrame:
    if (soil_curve_df is None) or (len(soil_curve_df) == 0):
        load_soil_curves()
    return soil_curve_df


def get_available_forestry_scenarios() -> tuple[int, ...]:
    biomass_scenarios = _curve_scenarios(get_bm_curve_df())
    soil_scenarios = _curve_scenarios(get_soil_curve_df())
    if biomass_scenarios != soil_scenarios:
        raise ValueError(
            "Biomass and soil curve files expose different Scen values: "
            f"biomass={_scenario_label(biomass_scenarios)}, "
            f"soil={_scenario_label(soil_scenarios)}"
        )
    return biomass_scenarios


def get_landuse_sequestration_df() -> pd.DataFrame:
    if (landuse_sequestration_df is None) or (len(landuse_sequestration_df) == 0):
        load_landuse_sequestration()
    return landuse_sequestration_df


def unload_files():
    global bm_curve_df
    global soil_curve_df
    global landuse_sequestration_df
    bm_curve_df = None
    soil_curve_df = None
    landuse_sequestration_df = None
