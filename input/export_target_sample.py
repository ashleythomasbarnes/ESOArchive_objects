#!/usr/bin/env python3
"""Export the first rows, or a random sample, of the prepared target database to CSV."""
from __future__ import annotations

import argparse
import csv
from pathlib import Path
import random
import sqlite3

HERE = Path(__file__).resolve().parent
DEFAULT_DB = HERE / "targetkeywords_allp3spectra_20261014T162800Z.sqlite"
CHUNK = 900  # stays below SQLite's bound-parameter limit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DEFAULT_DB)
    parser.add_argument("--rows", type=int, default=1000)
    parser.add_argument("--random", action="store_true", help="sample rows uniformly instead of taking the first ones")
    parser.add_argument("--seed", type=int, default=1, help="random seed, for a reproducible sample")
    parser.add_argument("--output", type=Path, help="default: <database stem>_<first|random><rows>.csv beside the database")
    args = parser.parse_args()

    database = args.database.resolve()
    label = f"random{args.rows}_seed{args.seed}" if args.random else f"first{args.rows}"
    output = args.output or database.with_name(f"{database.stem}_{label}.csv")
    connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
    try:
        if args.random:
            row_ids = [row_id for (row_id,) in connection.execute("SELECT row_id FROM targets")]
            chosen = sorted(random.Random(args.seed).sample(row_ids, min(args.rows, len(row_ids))))
            chunks = [chosen[i:i + CHUNK] for i in range(0, len(chosen), CHUNK)]
            queries = [
                (f"SELECT * FROM targets WHERE row_id IN ({','.join('?' * len(chunk))}) ORDER BY row_id", chunk)
                for chunk in chunks
            ]
        else:
            queries = [("SELECT * FROM targets ORDER BY row_id LIMIT ?", (args.rows,))]

        count = 0
        with output.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            for index, (sql, params) in enumerate(queries):
                cursor = connection.execute(sql, params)
                columns = [description[0] for description in cursor.description]
                if index == 0:
                    writer.writerow(columns)
                for row in cursor:
                    writer.writerow(row)
                    count += 1
    finally:
        connection.close()
    print(f"Wrote {count} rows, {len(columns)} columns to {output}")


if __name__ == "__main__":
    main()
