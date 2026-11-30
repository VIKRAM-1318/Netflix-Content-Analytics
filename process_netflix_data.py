"""
Netflix Content Analytics - Data Cleaning & Star Schema Pipeline.

Cleans raw netflix_titles.csv, fixes duration/rating shifts, strips newlines,
and normalizes multi-value genres and countries into Star Schema bridge tables.

Usage:
    python process_netflix_data.py
    python process_netflix_data.py --input path/to/netflix_titles.csv --output-dir out/

If the raw file is missing but cleaned tables already exist in the output
directory, the pipeline reports their shapes and exits successfully instead
of crashing, so a fresh checkout can be inspected without the Kaggle download.
The raw file itself is git-ignored; download it from:
    https://www.kaggle.com/datasets/shivamb/netflix-shows
"""

import argparse
import logging
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

# Columns the raw Kaggle file must contain. Anything missing is a hard error
# with the names listed, instead of a bare KeyError halfway through the run.
REQUIRED_COLUMNS = [
    "show_id", "type", "title", "director", "cast", "country",
    "date_added", "release_year", "rating", "duration",
    "listed_in", "description",
]

# Columns of the fact table written to Titles.csv. Kept stable so the
# committed CSVs, the SQL suite and the Power BI model stay in sync.
FACT_COLUMNS = [
    "show_id", "type", "title", "director", "cast", "country",
    "date_added", "release_year", "rating", "duration",
    "duration_value", "year_added", "description",
]

# A rating value that is really a misplaced duration, e.g. "74 min" or
# "2 Seasons" (the known Louis C.K. stand-up shift in this dataset).
DURATION_PATTERN = re.compile(r"^\d+\s*(min|mins|Season|Seasons)$", re.IGNORECASE)
# Leading integer of a duration string: "90 min" -> 90, "2 Seasons" -> 2.
DURATION_VALUE_PATTERN = re.compile(r"(\d+)")


def validate_schema(df: pd.DataFrame) -> None:
    """Fail fast with a readable error if the raw file lacks columns."""
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(
            "Raw dataset is missing required columns: " + ", ".join(missing)
            + ". Expected the Kaggle 'netflix-shows' schema "
            "(https://www.kaggle.com/datasets/shivamb/netflix-shows)."
        )


def clean_text_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Replace embedded newlines/carriage returns and trim whitespace.

    Vectorized str.replace (not a row-wise apply) so this stays fast on
    the full 8,807-row catalog.
    """
    for col in df.select_dtypes(include=["object"]).columns:
        df[col] = (
            df[col]
            .str.replace("\n", " ", regex=False)
            .str.replace("\r", " ", regex=False)
            .str.strip()
        )
    return df


def fix_duration_rating_shift(df: pd.DataFrame) -> int:
    """Repair rows whose duration leaked into the rating column.

    Only rows whose rating actually looks like a duration ("74 min") are
    moved; a null-duration row with a genuine rating is left alone and
    warned about instead of crashing the later numeric parse.
    Returns the number of rows repaired.
    """
    null_duration = df["duration"].isnull()
    if not null_duration.any():
        return 0
    null_idx = df.index[null_duration]
    looks_like_duration = df.loc[null_idx, "rating"].astype(str).str.match(
        DURATION_PATTERN
    )
    repairable = null_idx[looks_like_duration.fillna(False).to_numpy()]
    if len(repairable):
        logger.info("Fixing duration/rating shift for %d affected record(s)...", len(repairable))
        df.loc[repairable, "duration"] = df.loc[repairable, "rating"]
        df.loc[repairable, "rating"] = "Not Rated"
    unrepairable = null_idx.difference(repairable)
    if len(unrepairable):
        logger.warning(
            "%d row(s) have a null duration and a non-duration rating; "
            "duration set to 'Unknown' so parsing can continue.",
            len(unrepairable),
        )
        df.loc[unrepairable, "duration"] = "Unknown"
    return len(repairable)


def extract_duration_value(duration: pd.Series) -> pd.Series:
    """Parse '90 min' -> 90, '2 Seasons' -> 2; anything unparseable -> 0.

    The old code did ``.str.split(' ').str[0].astype(float)`` which raised
    ValueError on any non-numeric first token (e.g. 'Unknown', 'TV-MA').
    """
    numeric = duration.astype(str).str.extract(DURATION_VALUE_PATTERN, expand=False)
    return pd.to_numeric(numeric, errors="coerce").fillna(0).astype(int)


def _split_bridge(df: pd.DataFrame, source_col: str, out_col: str) -> pd.DataFrame:
    """Explode a comma-separated column into a (show_id, value) bridge table.

    Tokens are stripped and empty strings dropped, so 'Drama,  Comedy'
    and 'Drama,,Comedy' do not create blank or padded rows.
    """
    bridge = df[["show_id", source_col]].copy()
    bridge[out_col] = bridge[source_col].str.split(",")
    bridge = bridge.explode(out_col)
    bridge[out_col] = bridge[out_col].str.strip()
    bridge = bridge[["show_id", out_col]].dropna()
    bridge = bridge[bridge[out_col] != ""]
    return bridge


def build_genre_bridge(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize listed_in into the Genre bridge table."""
    return _split_bridge(df, "listed_in", "genre")


def build_country_bridge(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize country into the Country bridge table.

    'Unknown' is kept as an explicit marker row (the committed
    Country.csv contains it) and analysis queries exclude it, matching
    SQL/netflix_analytics_queries.sql.
    """
    return _split_bridge(df, "country", "country")


def clean_netflix_data(
    raw_path: Path, output_dir: Path
) -> dict:
    """Run the full ETL pipeline. Returns a summary dict of row counts."""
    raw_path = Path(raw_path)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    fact_file = output_dir / "Titles.csv"
    genre_file = output_dir / "Genre.csv"
    country_file = output_dir / "Country.csv"

    logger.info("=" * 60)
    logger.info("NETFLIX CONTENT ANALYTICS ETL & NORMALIZATION PIPELINE")
    logger.info("=" * 60)
    logger.info("Working directory: %s", output_dir)

    if not raw_path.exists():
        logger.info("Raw file not found: %s", raw_path.name)
        if fact_file.exists() and genre_file.exists() and country_file.exists():
            summary = {
                "titles": pd.read_csv(fact_file).shape,
                "genres": pd.read_csv(genre_file).shape,
                "countries": pd.read_csv(country_file).shape,
            }
            logger.info("Existing cleaned Star Schema tables found:")
            for name, shape in summary.items():
                logger.info("    %s: %s", name, shape)
            logger.info(
                "To reprocess from raw data, download 'netflix_titles.csv' from "
                "https://www.kaggle.com/datasets/shivamb/netflix-shows"
            )
            return {"status": "already_cleaned", **summary}
        raise FileNotFoundError(
            f"Raw dataset '{raw_path.name}' not found in {raw_path.parent}.\n"
            "Download from: https://www.kaggle.com/datasets/shivamb/netflix-shows"
        )

    logger.info("Step 1: Loading raw Netflix titles from '%s'...", raw_path.name)
    df = pd.read_csv(raw_path)
    logger.info("  Initial records: %d rows, %d columns", df.shape[0], df.shape[1])
    validate_schema(df)

    logger.info("Step 2: Cleaning newlines, carriage returns, and extra whitespace...")
    df = clean_text_columns(df)

    fixed = fix_duration_rating_shift(df)

    logger.info("Step 3: Imputing missing categorical metadata...")
    df["director"] = df["director"].fillna("Unknown")
    df["cast"] = df["cast"].fillna("Unknown")
    df["country"] = df["country"].fillna("Unknown")
    df["rating"] = df["rating"].fillna("Not Rated")

    logger.info("Step 4: Standardizing date_added and extracting release year...")
    df["date_added"] = df["date_added"].astype(str).str.strip()
    df["date_added_parsed"] = pd.to_datetime(
        df["date_added"], format="%B %d, %Y", errors="coerce"
    )
    unparsed = int(df["date_added_parsed"].isna().sum())
    if unparsed:
        logger.warning("%d date_added value(s) could not be parsed; year_added left null.", unparsed)
    df["year_added"] = df["date_added_parsed"].dt.year.astype("Int64")

    logger.info("Step 5: Extracting numeric duration values...")
    df["duration_value"] = extract_duration_value(df["duration"])

    initial_len = len(df)
    df = df.drop_duplicates(subset=["show_id"], keep="first")
    if len(df) < initial_len:
        logger.info("  Removed %d duplicate record(s).", initial_len - len(df))

    fact_df = df[FACT_COLUMNS].rename(columns={"date_added_parsed": "date_added"})
    fact_df.to_csv(fact_file, index=False)
    logger.info("[SAVED] Fact Table '%s' with shape %s", fact_file.name, fact_df.shape)

    logger.info("Step 6: Generating Genre Bridge Table (1-to-Many)...")
    genres_df = build_genre_bridge(df)
    genres_df.to_csv(genre_file, index=False)
    logger.info("[SAVED] Genre Bridge Table '%s' with shape %s", genre_file.name, genres_df.shape)

    logger.info("Step 7: Generating Country Bridge Table (1-to-Many)...")
    countries_df = build_country_bridge(df)
    countries_df.to_csv(country_file, index=False)
    logger.info("[SAVED] Country Bridge Table '%s' with shape %s", country_file.name, countries_df.shape)

    logger.info("[SUCCESS] Netflix Content Analytics ETL pipeline completed successfully!")
    return {
        "status": "processed",
        "rows_in": initial_len,
        "rows_out": len(fact_df),
        "duration_shifts_fixed": fixed,
        "titles": fact_df.shape,
        "genres": genres_df.shape,
        "countries": countries_df.shape,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Clean raw Netflix titles and build the Star Schema CSVs."
    )
    base_dir = Path(__file__).resolve().parent
    parser.add_argument(
        "--input", type=Path, default=base_dir / "netflix_titles.csv",
        help="Raw Kaggle CSV (default: netflix_titles.csv next to this script).",
    )
    parser.add_argument(
        "--output-dir", type=Path, default=base_dir,
        help="Directory for Titles.csv / Genre.csv / Country.csv (default: script dir).",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    try:
        clean_netflix_data(args.input, args.output_dir)
    except (FileNotFoundError, ValueError) as exc:
        logger.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
