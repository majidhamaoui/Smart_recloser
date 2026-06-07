"""
Migration ponctuelle : production.db (SQLite) + config.json -> MySQL.
Usage : python migrate_sqlite.py
"""
import json
import os
import sqlite3
import datetime

import pymysql

BASE = os.path.dirname(os.path.abspath(__file__))
SQLITE_DB = os.path.join(BASE, "production.db")
CONFIG_FILE = os.path.join(BASE, "config.json")

from database import init_schema, log_history, upsert_sn, save_test_report, ensure_counter
from config_store import seed_defaults, set_global_config, upsert_station, DEFAULT_STATIONS


def _parse_ts(value):
    if not value:
        return datetime.datetime.now()
    if isinstance(value, datetime.datetime):
        return value
    try:
        return datetime.datetime.fromisoformat(value)
    except ValueError:
        return datetime.datetime.now()


def migrate_sqlite():
    if not os.path.exists(SQLITE_DB):
        print("Aucun production.db — rien a migrer.")
        return

    conn = sqlite3.connect(SQLITE_DB)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()

    c.execute("SELECT * FROM sn_table")
    for row in c.fetchall():
        upsert_sn(
            row["sn"],
            row["status"],
            locked=bool(row["locked"]),
            increment_attempts=False,
        )

    c.execute("SELECT * FROM sn_counter WHERE id=1")
    counter_row = c.fetchone()
    if counter_row:
        from database import db_cursor
        with db_cursor(commit=True) as cur:
            cur.execute(
                """
                INSERT INTO sn_counter (id, year_yy, week, counter)
                VALUES (1, %s, %s, %s)
                ON DUPLICATE KEY UPDATE year_yy=VALUES(year_yy), week=VALUES(week), counter=VALUES(counter)
                """,
                (counter_row["year_yy"], counter_row["week"], counter_row["counter"]),
            )
    else:
        ensure_counter()

    c.execute("SELECT * FROM sn_history ORDER BY id")
    for row in c.fetchall():
        log_history(
            row["sn"],
            row["action"],
            row["from_status"],
            row["to_status"],
            bool(row["success"]),
            row["details"] or "",
            row["operator"] or "",
        )

    c.execute("SELECT * FROM test_reports ORDER BY id")
    for row in c.fetchall():
        save_test_report(
            row["sn"],
            row["result"],
            row["operator"] or "",
            row["station"] or "",
            row["defect_code"] or "",
            row["defect_detail"] or "",
            row["notes"] or "",
        )

    conn.close()
    print("Migration SQLite terminee.")


def migrate_config_json():
    if not os.path.exists(CONFIG_FILE):
        return
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        legacy = json.load(f)

    global_keys = {
        "chip", "flash_addr", "sn_prefix", "sn_cmd", "sn_expect",
        "inject_timeout", "rework_pin", "known_defects", "firmware_name",
    }
    updates = {k: legacy[k] for k in global_keys if k in legacy}
    if updates:
        set_global_config(updates)

    for st in DEFAULT_STATIONS:
        item = dict(st)
        if item["station_id"] == "PROD-01":
            item["port_com"] = legacy.get("port", item["port_com"])
            item["baud"] = legacy.get("baud", item["baud"])
            item["flash_timeout"] = legacy.get("timeout", item["flash_timeout"])
        if item["station_type"] == "test":
            item["testeur"] = legacy.get("testeur", item["testeur"])
            if legacy.get("test_station"):
                item["station_id"] = legacy["test_station"]
                item["label"] = legacy["test_station"]
        upsert_station(item)
    print("Migration config.json terminee.")


if __name__ == "__main__":
    print("Initialisation schema MySQL...")
    init_schema()
    seed_defaults()
    migrate_config_json()
    migrate_sqlite()
    print("OK.")
