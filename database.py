import os
import datetime
from contextlib import contextmanager

import pymysql
import pymysql.cursors

BASE = os.path.dirname(os.path.abspath(__file__))

STATUS_NEW = "NEW"
STATUS_FLASHED = "FLASHED"
STATUS_SN_WRITTEN = "SN_WRITTEN"
STATUS_ASSEMBLED = "ASSEMBLED"
STATUS_OK = "OK"
STATUS_FAIL = "FAIL"
STATUS_REWORK = "REWORK"


def _parse_env_value(raw):
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        val = val[1:-1]
    return val


def _load_db_env():
    env_path = os.path.join(BASE, "db.env")
    if not os.path.exists(env_path):
        return
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            os.environ[key.strip()] = _parse_env_value(val)


_load_db_env()


def db_settings():
    return {
        "host": os.environ.get("MYSQL_HOST", "127.0.0.1"),
        "port": int(os.environ.get("MYSQL_PORT", "3306")),
        "user": os.environ.get("MYSQL_USER", "smart_recloser"),
        "password": os.environ.get("MYSQL_PASSWORD", ""),
        "database": os.environ.get("MYSQL_DATABASE", "smart_recloser"),
        "charset": "utf8mb4",
        "cursorclass": pymysql.cursors.DictCursor,
        "autocommit": False,
    }


def get_connection():
    _load_db_env()
    return pymysql.connect(**db_settings())


@contextmanager
def db_cursor(commit=False):
    conn = get_connection()
    try:
        cur = conn.cursor()
        yield cur
        if commit:
            conn.commit()
        else:
            conn.rollback()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _row_to_dict(row):
    return dict(row) if row else None


def _now():
    return datetime.datetime.now()


def init_schema():
    schema_path = os.path.join(BASE, "schema.sql")
    if not os.path.exists(schema_path):
        return
    with open(schema_path, "r", encoding="utf-8") as f:
        sql = f.read()
    statements = [s.strip() for s in sql.split(";") if s.strip()]
    conn = get_connection()
    try:
        cur = conn.cursor()
        for stmt in statements:
            head = stmt.lstrip().upper()
            if head.startswith("CREATE DATABASE") or head.startswith("USE "):
                continue
            cur.execute(stmt)
        conn.commit()
    finally:
        conn.close()


def log_history(sn, action, from_status, to_status, success, details="", operator=""):
    with db_cursor(commit=True) as c:
        c.execute(
            """
            INSERT INTO sn_history
                (sn, action, from_status, to_status, success, details, operator, timestamp)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (sn, action, from_status, to_status, 1 if success else 0, details, operator, _now()),
        )


def get_sn_record(sn):
    with db_cursor() as c:
        c.execute("SELECT * FROM sn_table WHERE sn=%s", (sn,))
        row = c.fetchone()
    if not row:
        return None
    rec = _row_to_dict(row)
    rec["locked"] = bool(rec["locked"])
    if rec.get("created_at"):
        rec["created_at"] = rec["created_at"].isoformat()
    if rec.get("updated_at"):
        rec["updated_at"] = rec["updated_at"].isoformat()
    return rec


def get_sn_history(sn, limit=50):
    with db_cursor() as c:
        c.execute(
            """
            SELECT action, from_status, to_status, success, details, operator, timestamp
            FROM sn_history WHERE sn=%s ORDER BY id DESC LIMIT %s
            """,
            (sn, limit),
        )
        rows = c.fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["success"] = bool(d["success"])
        if d.get("timestamp"):
            d["timestamp"] = d["timestamp"].isoformat()
        out.append(d)
    return out


def get_latest_test_report(sn):
    with db_cursor() as c:
        c.execute("SELECT * FROM test_reports WHERE sn=%s ORDER BY id DESC LIMIT 1", (sn,))
        row = c.fetchone()
    if not row:
        return None
    rec = _row_to_dict(row)
    if rec.get("timestamp"):
        rec["timestamp"] = rec["timestamp"].isoformat()
    return rec


def get_test_reports(sn):
    with db_cursor() as c:
        c.execute("SELECT * FROM test_reports WHERE sn=%s ORDER BY id DESC", (sn,))
        rows = c.fetchall()
    out = []
    for r in rows:
        d = dict(r)
        if d.get("timestamp"):
            d["timestamp"] = d["timestamp"].isoformat()
        out.append(d)
    return out


def save_test_report(sn, result, operator, station, defect_code="", defect_detail="", notes=""):
    ts = _now()
    with db_cursor(commit=True) as c:
        c.execute(
            """
            INSERT INTO test_reports
                (sn, result, operator, station, defect_code, defect_detail, notes, timestamp)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (sn, result, operator, station, defect_code, defect_detail, notes, ts),
        )
        report_id = c.lastrowid
    return report_id, ts.isoformat()


def get_test_report_by_id(report_id):
    with db_cursor() as c:
        c.execute("SELECT * FROM test_reports WHERE id=%s", (report_id,))
        row = c.fetchone()
    if not row:
        return None
    rec = _row_to_dict(row)
    if rec.get("timestamp"):
        rec["timestamp"] = rec["timestamp"].isoformat()
    return rec


def upsert_sn(sn, status, locked=False, increment_attempts=False):
    now = _now()
    existing = get_sn_record(sn)
    with db_cursor(commit=True) as c:
        if existing:
            attempts = existing["attempts"] + (1 if increment_attempts else 0)
            locked_val = 1 if locked else int(existing["locked"])
            c.execute(
                "UPDATE sn_table SET status=%s, locked=%s, attempts=%s, updated_at=%s WHERE sn=%s",
                (status, locked_val, attempts, now, sn),
            )
        else:
            c.execute(
                """
                INSERT INTO sn_table (sn, status, locked, attempts, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (sn, status, 1 if locked else 0, 0, now, now),
            )


def get_iso_year_week():
    iso = datetime.datetime.now().isocalendar()
    return iso[0] % 100, iso[1]


def ensure_counter():
    yy, week = get_iso_year_week()
    with db_cursor(commit=True) as c:
        c.execute("SELECT year_yy, week, counter FROM sn_counter WHERE id=1 FOR UPDATE")
        row = c.fetchone()
        if not row or row["year_yy"] != yy or row["week"] != week:
            c.execute(
                """
                INSERT INTO sn_counter (id, year_yy, week, counter)
                VALUES (1, %s, %s, 1)
                ON DUPLICATE KEY UPDATE year_yy=VALUES(year_yy), week=VALUES(week), counter=1
                """,
                (yy, week),
            )
            counter = 1
        else:
            counter = row["counter"]
    return yy, week, counter


def increment_sn_counter():
    yy, week, counter = ensure_counter()
    with db_cursor(commit=True) as c:
        c.execute("UPDATE sn_counter SET counter = counter + 1 WHERE id = 1")
    return yy, week, counter + 1
