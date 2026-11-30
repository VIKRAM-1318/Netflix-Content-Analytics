"""Stdlib smoke tests for the Netflix ETL pipeline and SQL suite.

Runs without the real dataset: every test uses tiny inline fixtures.
Run from the repo root:

    python -m unittest discover -s tests -v

The SQL checks execute the shipped DDL and the SQLite-compatible shipped
queries against the fixture tables in an in-memory database. The one query
that uses EXTRACT(MONTH ...) is PostgreSQL/MySQL/BigQuery-only and is
checked textually instead (no TO_CHAR anywhere in the file).
"""

import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import generate_netflix_bg  # noqa: E402
import process_netflix_data as etl  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
SQL_FILE = REPO_ROOT / "SQL" / "netflix_analytics_queries.sql"

RAW_COLUMNS = [
    "show_id", "type", "title", "director", "cast", "country",
    "date_added", "release_year", "rating", "duration",
    "listed_in", "description",
]


def tiny_raw_frame():
    """6 raw rows (one duplicate show_id) covering the edge cases."""
    return pd.DataFrame(
        [
            ["s1", "Movie", "Film One", "Dir A", "Cast A", "United States",
             "September 25, 2021", 2020, "PG-13", "90 min", "Documentaries", "Desc 1"],
            ["s2", "TV Show", "Show Two", None, "Cast B", "South Africa",
             "September 24, 2021", 2021, "TV-MA", "2 Seasons",
             "International TV Shows, TV Dramas", "Desc 2"],
            ["s3", "Movie", "Shifted Film", "Dir C", None, None,
             "September 24, 2021", 2019, "74 min", None, "Comedies", "Desc 3"],
            ["s4", "TV Show", "Show Four", "Dir D", "Cast D", "India, United States",
             "September 24, 2021", 2021, "TV-MA", "1 Season", "TV Dramas", "Desc 4"],
            ["s5", "Movie", "No Date Film", "Dir E", "Cast E", "",
             "", 2018, None, "100 min", "Dramas, Comedies", "Desc 5"],
            ["s1", "Movie", "Film One DUPLICATE", "Dir A", "Cast A", "United States",
             "September 25, 2021", 2020, "PG-13", "90 min", "Documentaries", "Desc 1"],
        ],
        columns=RAW_COLUMNS,
    )


def extract_query(sql_text, marker, start_kw="SELECT"):
    """Return the first statement starting with start_kw after a -- marker."""
    start = sql_text.index(marker)
    sel = sql_text.index(start_kw, start)
    end = sql_text.index(";", sel)
    return sql_text[sel:end]


class TestTextCleaning(unittest.TestCase):
    def test_newlines_and_whitespace_stripped(self):
        df = pd.DataFrame({"title": ["  A\nB\rC  ", None], "n": [1, 2]})
        out = etl.clean_text_columns(df)
        self.assertEqual(out["title"].iloc[0], "A B C")
        self.assertTrue(pd.isna(out["title"].iloc[1]))


class TestDurationShift(unittest.TestCase):
    def test_numeric_rating_moves_to_duration(self):
        df = pd.DataFrame({
            "duration": [None, "90 min"],
            "rating": ["74 min", "PG-13"],
        })
        fixed = etl.fix_duration_rating_shift(df)
        self.assertEqual(fixed, 1)
        self.assertEqual(df["duration"].iloc[0], "74 min")
        self.assertEqual(df["rating"].iloc[0], "Not Rated")

    def test_non_duration_rating_is_not_moved_and_does_not_crash(self):
        df = pd.DataFrame({"duration": [None], "rating": ["TV-MA"]})
        fixed = etl.fix_duration_rating_shift(df)
        self.assertEqual(fixed, 0)
        self.assertEqual(df["rating"].iloc[0], "TV-MA")
        self.assertEqual(df["duration"].iloc[0], "Unknown")


class TestDurationValue(unittest.TestCase):
    def test_extracts_numbers_and_zeroes_garbage(self):
        series = pd.Series(["90 min", "2 Seasons", "Unknown", None, "74 min", "1 Season"])
        self.assertListEqual(
            etl.extract_duration_value(series).tolist(), [90, 2, 0, 0, 74, 1]
        )


class TestSchemaValidation(unittest.TestCase):
    def test_missing_column_raises_with_name(self):
        df = tiny_raw_frame().drop(columns=["listed_in"])
        with self.assertRaisesRegex(ValueError, "listed_in"):
            etl.validate_schema(df)

    def test_full_schema_passes(self):
        etl.validate_schema(tiny_raw_frame())  # must not raise


class TestBridges(unittest.TestCase):
    def test_genre_bridge_explodes_and_strips(self):
        df = pd.DataFrame({
            "show_id": ["s1", "s2"],
            "listed_in": ["Dramas,  Comedies", "Horror,, Thrillers"],
        })
        bridge = etl.build_genre_bridge(df)
        self.assertEqual(len(bridge), 4)
        self.assertNotIn("", bridge["genre"].tolist())
        self.assertIn("Comedies", bridge["genre"].tolist())

    def test_country_bridge_keeps_unknown_marker(self):
        df = pd.DataFrame({
            "show_id": ["s1", "s2"],
            "country": ["India, United States", "Unknown"],
        })
        bridge = etl.build_country_bridge(df)
        self.assertEqual(len(bridge), 3)
        self.assertIn("Unknown", bridge["country"].tolist())


class TestFullPipeline(unittest.TestCase):
    def test_pipeline_on_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            raw = tmp / "netflix_titles.csv"
            tiny_raw_frame().to_csv(raw, index=False)
            summary = etl.clean_netflix_data(raw, tmp)
            self.assertEqual(summary["status"], "processed")
            self.assertEqual(summary["rows_out"], 5)  # duplicate s1 removed
            self.assertEqual(summary["duration_shifts_fixed"], 1)

            titles = pd.read_csv(tmp / "Titles.csv")
            self.assertEqual(len(titles), 5)
            self.assertListEqual(list(titles.columns), etl.FACT_COLUMNS)
            # Averages use the same formulas as the SQL/DAX: movies 88.0 min,
            # TV shows 1.5 seasons.
            movies = titles[titles["type"] == "Movie"]
            shows = titles[titles["type"] == "TV Show"]
            self.assertEqual(len(movies), 3)
            self.assertEqual(len(shows), 2)
            self.assertAlmostEqual(movies["duration_value"].mean(), 88.0)
            self.assertAlmostEqual(shows["duration_value"].mean(), 1.5)
            self.assertEqual(len(pd.read_csv(tmp / "Genre.csv")), 7)
            # s5's blank country is imputed to 'Unknown', so it still
            # contributes a bridge row: 1+1+1+2+1 = 6.
            self.assertEqual(len(pd.read_csv(tmp / "Country.csv")), 6)

    def test_missing_raw_without_cleaned_tables_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                etl.clean_netflix_data(Path(tmp) / "netflix_titles.csv", Path(tmp))

    def test_missing_raw_with_cleaned_tables_reports_shapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            raw = tmp / "netflix_titles.csv"
            tiny_raw_frame().to_csv(raw, index=False)
            etl.clean_netflix_data(raw, tmp)
            raw.unlink()
            summary = etl.clean_netflix_data(raw, tmp)
            self.assertEqual(summary["status"], "already_cleaned")


class TestSqlSuite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = SQL_FILE.read_text(encoding="utf-8")

    def test_no_oracle_only_functions(self):
        self.assertNotIn("TO_CHAR", self.sql)
        self.assertNotIn("TO_DATE", self.sql)

    def test_dialect_claim_matches_file(self):
        self.assertIn("PostgreSQL", self.sql)
        self.assertIn("CREATE INDEX", self.sql)

    def test_ddl_and_shipped_queries_run_on_fixture(self):
        con = sqlite3.connect(":memory:")
        # Strip comments first (full-line and trailing inline): two header
        # comments contain semicolons, which would corrupt a naive split
        # on ";". No string literal in this file contains "--".
        code_lines = []
        for line in self.sql.splitlines():
            if "--" in line:
                line = line.split("--", 1)[0]
            if line.strip():
                code_lines.append(line)
        code = "\n".join(code_lines)
        ddl = [s for s in code.split(";") if "CREATE TABLE" in s or "CREATE INDEX" in s]
        for stmt in ddl:
            con.execute(stmt)
        con.executemany(
            "INSERT INTO titles VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                ("s1", "Movie", "Film One", "Dir A", "Cast A", "United States",
                 "2021-09-25", 2020, "PG-13", "90 min", 90, 2021, "Desc 1"),
                ("s2", "TV Show", "Show Two", "Unknown", "Cast B", "South Africa",
                 "2021-09-24", 2021, "TV-MA", "2 Seasons", 2, 2021, "Desc 2"),
                ("s3", "Movie", "Shifted Film", "Dir C", "Unknown", "Unknown",
                 "2021-09-24", 2019, "Not Rated", "74 min", 74, 2021, "Desc 3"),
                ("s4", "TV Show", "Show Four", "Dir D", "Cast D", "India",
                 "2021-09-24", 2021, "TV-MA", "1 Season", 1, 2021, "Desc 4"),
                ("s5", "Movie", "No Date Film", "Dir E", "Cast E", "Unknown",
                 None, 2018, "Not Rated", "100 min", 100, None, "Desc 5"),
            ],
        )
        con.executemany(
            "INSERT INTO genre VALUES (?,?)",
            [("s1", "Documentaries"), ("s2", "International TV Shows"),
             ("s2", "TV Dramas"), ("s3", "Comedies"), ("s4", "TV Dramas"),
             ("s5", "Dramas"), ("s5", "Comedies")],
        )
        con.executemany(
            "INSERT INTO country VALUES (?,?)",
            [("s1", "United States"), ("s2", "South Africa"), ("s3", "Unknown"),
             ("s4", "India"), ("s4", "United States")],
        )

        # Shipped catalog-split query, verbatim from the file.
        row = con.execute(
            extract_query(self.sql, "Total Catalog Size")
        ).fetchone()
        self.assertEqual(row, (5, 3, 2, 60.0, 40.0))

        # Shipped YoY query, verbatim from the file (LAG is SQLite-supported).
        rows = con.execute(
            extract_query(self.sql, "Year-over-Year", start_kw="WITH")
        ).fetchall()
        self.assertEqual(rows[0][1], 4)  # 4 titles added in 2021

        # Seasonality query is EXTRACT-based: not runnable in SQLite.
        # It is verified textually (CASE month names, no TO_CHAR) above.
        self.assertIn("EXTRACT(MONTH FROM date_added)", self.sql)
        con.close()


class TestBackgroundGenerator(unittest.TestCase):
    def test_small_render_produces_correct_size_png(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "bg.png"
            result = generate_netflix_bg.generate_background(
                width=64, height=36, output_path=out
            )
            self.assertTrue(result.exists())
            from PIL import Image

            with Image.open(result) as img:
                self.assertEqual(img.size, (64, 36))
                self.assertEqual(img.mode, "RGB")


if __name__ == "__main__":
    unittest.main()
