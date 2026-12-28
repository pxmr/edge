#!/usr/bin/env python3
"""Umami CSV export -> view table in analytics.db.

Umami is the system of record; this tool is a second view over its data. The
script reads one export, writes one local table, and touches nothing else.

    ssh ... 'docker exec umami-db-1 psql ... --csv -c "COPY (...) TO STDOUT"' \
      > data/umami/views.csv
    python3 scripts/umami-import.py --src data/umami/views.csv --db data/analytics.db
"""

import argparse
import csv
import os
import sqlite3
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "data", "umami", "views.csv")
DB = os.path.join(ROOT, "data", "analytics.db")

SCHEMA = """
DROP TABLE IF EXISTS view;
CREATE TABLE view (
  id              INTEGER PRIMARY KEY,
  ts_ms           INTEGER NOT NULL,
  service         TEXT    NOT NULL,
  path            TEXT    NOT NULL,
  query           TEXT,
  title           TEXT,
  referrer_domain TEXT,
  referrer_path   TEXT,
  session         TEXT,
  visit_id        TEXT,
  device          TEXT,
  browser         TEXT,
  os              TEXT,
  screen          TEXT,
  language        TEXT,
  country         TEXT,
  region          TEXT,
  city            TEXT,
  distinct_id     TEXT,
  entry_referrer  TEXT,
  depth           INTEGER,
  signature       TEXT
);
CREATE INDEX IF NOT EXISTS view_ts          ON view (ts_ms);
CREATE INDEX IF NOT EXISTS view_service_ts  ON view (service, ts_ms);
CREATE INDEX IF NOT EXISTS view_session     ON view (session);
CREATE INDEX IF NOT EXISTS view_visit       ON view (visit_id, ts_ms);
CREATE INDEX IF NOT EXISTS view_path        ON view (path, ts_ms);
"""

COLUMNS = [
    "service", "created_at", "url_path", "url_query", "page_title",
    "referrer_domain", "referrer_path", "session_id", "visit_id",
    "device", "browser", "os", "screen", "language",
    "country", "region", "city", "distinct_id",
]


def ts_ms(value: str) -> int:
    # "2026-10-30 13:53:11.808+00"
    return int(datetime.fromisoformat(value.replace(" ", "T")).timestamp() * 1000)


def text(value: str):
    value = (value or "").strip()
    return value or None


def main(src: str, db: str) -> None:
    if not os.path.exists(src):
        sys.exit(f"missing {src}")
    parent = os.path.dirname(os.path.abspath(db))
    os.makedirs(parent, exist_ok=True)

    conn = sqlite3.connect(db)
    conn.executescript(SCHEMA)

    rows = []
    with open(src, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rows.append((
                ts_ms(row["created_at"]),
                row["service"],
                row["url_path"],
                text(row["url_query"]),
                text(row["page_title"]),
                text(row["referrer_domain"]),
                text(row["referrer_path"]),
                text(row["session_id"]),
                text(row["visit_id"]),
                text(row["device"]),
                text(row["browser"]),
                text(row["os"]),
                text(row["screen"]),
                text(row["language"]),
                text(row["country"]),
                text(row["region"]),
                text(row["city"]),
                text(row["distinct_id"]),
            ))

    # The referrer is stored on the landing action. Repeat the visit's entry
    # referrer on every action so a referrer filter covers the whole visit.
    entry_by_visit: dict[str, tuple[int, int, str | None]] = {}
    for i, row in enumerate(rows):
        visit = row[8]
        if not visit:
            continue
        ts, ref = row[0], row[5]
        current = entry_by_visit.get(visit)
        if current is None or ts < current[0] or (ts == current[0] and i < current[1]):
            entry_by_visit[visit] = (ts, i, ref)
    rows = [
        (*row, entry_by_visit.get(row[8], (0, 0, None))[2] if row[8] else None)
        for row in rows
    ]

    conn.executemany(
        "INSERT INTO view (ts_ms, service, path, query, title, referrer_domain, "
        "referrer_path, session, visit_id, device, browser, os, screen, language, "
        "country, region, city, distinct_id, entry_referrer) VALUES ("
        + ",".join("?" * 19)
        + ")",
        rows,
    )

    # Depth belongs to the session, not to the current filter or window. Compute
    # it once so a depth filter is stable.
    conn.execute(
        "CREATE TEMP TABLE session_depth AS "
        "SELECT session, COUNT(*) AS depth FROM view "
        "WHERE session IS NOT NULL GROUP BY session"
    )
    conn.execute(
        "UPDATE view SET depth = "
        "(SELECT depth FROM session_depth WHERE session_depth.session = view.session)"
    )
    conn.execute("DROP TABLE session_depth")
    conn.commit()

    total = conn.execute("select count(*) from view").fetchone()[0]
    sessions = conn.execute("select count(distinct session) from view").fetchone()[0]
    print(f"views={total} sessions={sessions}")
    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", default=SRC, help="CSV export path")
    parser.add_argument("--db", default=DB, help="SQLite database path")
    args = parser.parse_args()
    main(args.src, args.db)
