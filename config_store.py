import json
import os
import datetime

from flask import request

from database import BASE

BIN_DIR = os.path.join(BASE, "bin_prod")
CONFIG_FILE = os.path.join(BASE, "config.json")
REPORTS_DIR = os.path.join(BASE, "reports")
os.makedirs(BIN_DIR, exist_ok=True)

DEFAULT_CONFIG = {
    "port": "",
    "baud": 115200,
    "timeout": 30,
    "chip": "esp32s3",
    "flash_addr": "0x10000",
    "sn_prefix": "MA",
    "sn_cmd": "SN_WRITE:{sn}\n",
    "sn_expect": "OK",
    "inject_timeout": 5,
    "rework_pin": "1234",
    "testeur": "Operateur Test",
    "test_station": "TEST-01",
    "known_defects": [
        "Le produit ne s'allume pas",
        "Bouton TEST defaillant",
        "Bouton RESET defaillant",
        "LCD segment manquant",
        "LCD completement eteint",
        "Defaut logique securite",
        "Mesure incorrecte",
        "Communication interne",
        "Autre defaut",
    ],
}

GLOBAL_KEYS = {
    "chip", "flash_addr", "sn_prefix", "sn_cmd", "sn_expect",
    "inject_timeout", "rework_pin", "known_defects", "firmware_name",
}

DEFAULT_STATIONS = [
    {
        "station_id": "PROD-01",
        "station_type": "production",
        "label": "Poste production",
        "port_com": "COM3",
        "baud": 115200,
        "flash_timeout": 30,
        "testeur": None,
    },
    {
        "station_id": "TEST-01",
        "station_type": "test",
        "label": "Poste test",
        "port_com": "COM4",
        "baud": 115200,
        "flash_timeout": 30,
        "testeur": "Operateur Test",
    },
    {
        "station_id": "REWORK-01",
        "station_type": "rework",
        "label": "Poste rework",
        "port_com": "COM5",
        "baud": 115200,
        "flash_timeout": 30,
        "testeur": None,
    },
]


def _now():
    return datetime.datetime.now()


def get_request_station_id():
    sid = (request.headers.get("X-Station-Id") or request.args.get("station") or "").strip()
    return sid or None


def _import_db():
    from database import db_cursor
    return db_cursor


def _encode_value(value):
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    if value is None:
        return ""
    return str(value)


def _decode_value(raw):
    if raw is None or raw == "":
        return ""
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw


def get_global_config():
    cfg = {}
    with _import_db()() as c:
        c.execute("SELECT config_key, config_value FROM config_global")
        for row in c.fetchall():
            cfg[row["config_key"]] = _decode_value(row["config_value"])
    return cfg


def set_global_config(updates):
    now = _now()
    with _import_db()(commit=True) as c:
        for key, value in updates.items():
            if key not in GLOBAL_KEYS:
                continue
            c.execute(
                """
                INSERT INTO config_global (config_key, config_value)
                VALUES (%s, %s)
                ON DUPLICATE KEY UPDATE config_value=VALUES(config_value)
                """,
                (key, _encode_value(value)),
            )


def list_stations(active_only=True):
    with _import_db()() as c:
        if active_only:
            c.execute(
                "SELECT * FROM stations WHERE active=1 ORDER BY station_type, station_id"
            )
        else:
            c.execute("SELECT * FROM stations ORDER BY station_type, station_id")
        rows = c.fetchall()
    out = []
    for row in rows:
        d = dict(row)
        d["active"] = bool(d["active"])
        for k in ("created_at", "updated_at"):
            if d.get(k):
                d[k] = d[k].isoformat()
        out.append(d)
    return out


def get_station(station_id):
    if not station_id:
        return None
    with _import_db()() as c:
        c.execute("SELECT * FROM stations WHERE station_id=%s", (station_id,))
        row = c.fetchone()
    if not row:
        return None
    d = dict(row)
    d["active"] = bool(d["active"])
    return d


def upsert_station(data):
    station_id = data["station_id"].strip()
    now = _now()
    with _import_db()(commit=True) as c:
        c.execute("SELECT station_id FROM stations WHERE station_id=%s", (station_id,))
        exists = c.fetchone()
        if exists:
            c.execute(
                """
                UPDATE stations
                SET station_type=%s, label=%s, port_com=%s, baud=%s, flash_timeout=%s,
                    testeur=%s, active=%s, updated_at=%s
                WHERE station_id=%s
                """,
                (
                    data["station_type"],
                    data.get("label") or station_id,
                    data.get("port_com"),
                    int(data.get("baud") or 115200),
                    int(data.get("flash_timeout") or 30),
                    data.get("testeur"),
                    1 if data.get("active", True) else 0,
                    now,
                    station_id,
                ),
            )
        else:
            c.execute(
                """
                INSERT INTO stations
                    (station_id, station_type, label, port_com, baud, flash_timeout,
                     testeur, active, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    station_id,
                    data["station_type"],
                    data.get("label") or station_id,
                    data.get("port_com"),
                    int(data.get("baud") or 115200),
                    int(data.get("flash_timeout") or 30),
                    data.get("testeur"),
                    1 if data.get("active", True) else 0,
                    now,
                    now,
                ),
            )


def seed_defaults():
    global_cfg = get_global_config()
    if not global_cfg:
        defaults = {k: v for k, v in DEFAULT_CONFIG.items() if k in GLOBAL_KEYS}
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                legacy = json.load(f)
            for key in GLOBAL_KEYS:
                if key in legacy:
                    defaults[key] = legacy[key]
        set_global_config(defaults)

    if not list_stations(active_only=False):
        legacy = {}
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                legacy = json.load(f)
        for st in DEFAULT_STATIONS:
            item = dict(st)
            if item["station_id"] == "PROD-01" and legacy.get("port"):
                item["port_com"] = legacy["port"]
                item["baud"] = legacy.get("baud", item["baud"])
                item["flash_timeout"] = legacy.get("timeout", item["flash_timeout"])
            if item["station_id"] == "TEST-01":
                item["testeur"] = legacy.get("testeur", item["testeur"])
                if legacy.get("test_station"):
                    item["station_id"] = legacy["test_station"]
                    item["label"] = legacy["test_station"]
            upsert_station(item)


def load_config(station_id=None):
    station_id = station_id or get_request_station_id()
    cfg = {**DEFAULT_CONFIG, **get_global_config()}
    station = get_station(station_id) if station_id else None
    if station:
        cfg["station_id"] = station["station_id"]
        cfg["station_type"] = station["station_type"]
        cfg["station_label"] = station["label"]
        cfg["port"] = station.get("port_com") or ""
        cfg["baud"] = station.get("baud") or 115200
        cfg["timeout"] = station.get("flash_timeout") or 30
        if station.get("testeur"):
            cfg["testeur"] = station["testeur"]
        if station["station_type"] == "test":
            cfg["test_station"] = station["station_id"]
    return cfg


def save_station_hardware(station_id, port=None, baud=None, timeout=None, testeur=None):
    station = get_station(station_id)
    if not station:
        raise ValueError(f"Poste inconnu: {station_id}")
    data = dict(station)
    if port is not None:
        data["port_com"] = port
    if baud is not None:
        data["baud"] = int(baud)
    if timeout is not None:
        data["flash_timeout"] = int(timeout)
    if testeur is not None:
        data["testeur"] = testeur
    upsert_station(data)


def firmware_path(name=None, cfg=None):
    if name is None:
        if cfg is None:
            cfg = load_config()
        name = cfg.get("firmware_name")
    if not name:
        return None
    return os.path.join(BIN_DIR, os.path.basename(name))


def get_firmware_status(cfg=None):
    if cfg is None:
        cfg = load_config()
    name = cfg.get("firmware_name")
    path = firmware_path(name)
    if path and os.path.exists(path):
        return os.path.basename(name)
    if name:
        set_global_config({"firmware_name": ""})
    return None


def save_firmware_file(file_storage):
    filename = os.path.basename(file_storage.filename)
    dest = os.path.join(BIN_DIR, filename)
    file_storage.save(dest)
    set_global_config({"firmware_name": filename})
    return filename


def remove_firmware_file():
    cfg = load_config()
    path = firmware_path(cfg.get("firmware_name"))
    if path and os.path.exists(path):
        os.remove(path)
    set_global_config({"firmware_name": ""})


def config_api_dict(station_id=None):
    cfg = load_config(station_id)
    firmware_name = get_firmware_status(cfg)
    timeout = cfg.get("timeout", 30)
    if timeout and timeout > 300:
        timeout = int(timeout / 1000)
    return {
        "station_id": cfg.get("station_id"),
        "station_type": cfg.get("station_type"),
        "station_label": cfg.get("station_label"),
        "stations": list_stations(),
        "port": cfg.get("port"),
        "baud": cfg.get("baud"),
        "timeout": timeout,
        "chip": cfg.get("chip"),
        "flash_addr": cfg.get("flash_addr"),
        "firmware": firmware_name,
        "firmware_ready": firmware_name is not None,
        "sn_prefix": cfg.get("sn_prefix"),
        "sn_cmd": cfg.get("sn_cmd"),
        "sn_expect": cfg.get("sn_expect"),
        "inject_timeout": cfg.get("inject_timeout"),
        "rework_pin_set": bool(cfg.get("rework_pin")),
        "testeur": cfg.get("testeur"),
        "test_station": cfg.get("test_station"),
        "known_defects": cfg.get("known_defects", DEFAULT_CONFIG["known_defects"]),
    }
