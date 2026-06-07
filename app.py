from flask import Flask, request, jsonify, send_from_directory, send_file
import subprocess
import os
import datetime
import shutil
import time

from database import (
    init_schema,
    STATUS_NEW,
    STATUS_FLASHED,
    STATUS_SN_WRITTEN,
    STATUS_ASSEMBLED,
    STATUS_OK,
    STATUS_FAIL,
    STATUS_REWORK,
    log_history,
    get_sn_record,
    get_sn_history,
    get_latest_test_report,
    get_test_reports,
    get_test_report_by_id,
    save_test_report,
    upsert_sn,
    ensure_counter,
    increment_sn_counter,
)
from config_store import (
    BASE,
    REPORTS_DIR,
    DEFAULT_CONFIG,
    load_config,
    get_request_station_id,
    set_global_config,
    save_station_hardware,
    firmware_path,
    get_firmware_status,
    save_firmware_file,
    remove_firmware_file,
    config_api_dict,
    list_stations,
    upsert_station,
    seed_defaults,
)

app = Flask(__name__)
os.makedirs(REPORTS_DIR, exist_ok=True)

PRODUCTION_TRANSITIONS = {
    STATUS_NEW: {"flash": STATUS_FLASHED},
    STATUS_FLASHED: {"inject": STATUS_ASSEMBLED},
}

# SN deja sorti du poste production (ne plus afficher sur l'ecran prod)
PRODUCTION_SLOT_DONE = frozenset({
    STATUS_ASSEMBLED,
    STATUS_SN_WRITTEN,
    STATUS_OK,
    STATUS_FAIL,
    STATUS_REWORK,
})

REWORK_TRANSITIONS = {
    STATUS_FAIL: {"start": STATUS_REWORK},
    STATUS_REWORK: {"flash": STATUS_FLASHED},
    STATUS_FLASHED: {"inject": STATUS_ASSEMBLED},
}

TEST_TRANSITIONS = {
    STATUS_ASSEMBLED: {"pass": STATUS_OK, "fail": STATUS_FAIL},
    STATUS_SN_WRITTEN: {"pass": STATUS_OK, "fail": STATUS_FAIL},
}

STEP_LABELS = {
    STATUS_NEW: "SN genere — pret pour flash",
    STATUS_FLASHED: "Firmware programme — injecter le SN",
    STATUS_SN_WRITTEN: "Produit en ligne — test non valide",
    STATUS_ASSEMBLED: "Produit en ligne — test non valide",
    STATUS_OK: "Test PASS — produit conforme (verrouille)",
    STATUS_FAIL: "Test FAIL — a envoyer en rework",
    STATUS_REWORK: "En rework — flasher le firmware",
    # STATUS_FLASHED label shared: firmware done, inject SN next
}


def init_app_data():
    init_schema()
    seed_defaults()


try:
    init_app_data()
except Exception as exc:
    print(f"[WARN] Initialisation MySQL: {exc}")


def get_allowed_actions(sn, mode="production"):
    rec = get_sn_record(sn)
    status = rec["status"] if rec else STATUS_NEW
    if rec and rec["locked"]:
        return []
    if mode == "rework":
        return list(REWORK_TRANSITIONS.get(status, {}).keys())
    if mode == "test":
        return list(TEST_TRANSITIONS.get(status, {}).keys())
    actions = list(PRODUCTION_TRANSITIONS.get(status, {}).keys())
    if status == STATUS_NEW and "flash" not in actions:
        actions.append("flash")
    return actions


def format_sn(prefix, year_yy, week, counter):
    return f"{prefix}{year_yy:02d}{week:02d}{counter:05d}"


def sn_info_dict(sn, yy, week, counter):
    rec = get_sn_record(sn)
    status = rec["status"] if rec else STATUS_NEW
    return {
        "sn": sn,
        "prefix": load_config().get("sn_prefix", "MA"),
        "year": yy,
        "week": week,
        "counter": counter,
        "status": status,
        "locked": bool(rec["locked"]) if rec else False,
        "attempts": rec["attempts"] if rec else 0,
        "step_label": STEP_LABELS.get(status, status),
        "allowed_actions": get_allowed_actions(sn, "production"),
        "serial_accessible": status in (STATUS_NEW, STATUS_FLASHED, STATUS_SN_WRITTEN, STATUS_REWORK),
    }


def get_current_sn_info():
    """SN actif pour le poste production — saute les numeros deja termines."""
    prefix = load_config().get("sn_prefix", "MA")
    for _ in range(500):
        yy, week, counter = ensure_counter()
        sn = format_sn(prefix, yy, week, counter)
        rec = get_sn_record(sn)
        if not rec or rec["status"] not in PRODUCTION_SLOT_DONE:
            return sn_info_dict(sn, yy, week, counter)
        increment_sn_counter()
    raise RuntimeError("Aucun SN production disponible (compteur bloque)")


def full_sn_info(sn):
    rec = get_sn_record(sn)
    if not rec:
        return {
            "sn": sn,
            "status": "UNKNOWN",
            "locked": False,
            "attempts": 0,
            "step_label": "SN inconnu",
            "allowed_actions": [],
            "serial_accessible": False,
            "history": [],
            "test_reports": [],
        }
    if rec["status"] in (STATUS_FAIL, STATUS_REWORK, STATUS_FLASHED):
        mode = "rework"
    elif rec["status"] in (STATUS_ASSEMBLED, STATUS_SN_WRITTEN):
        mode = "test"
    else:
        mode = "production"
    return {
        "sn": sn,
        "status": rec["status"],
        "locked": bool(rec["locked"]),
        "attempts": rec["attempts"],
        "created_at": rec.get("created_at"),
        "updated_at": rec.get("updated_at"),
        "step_label": STEP_LABELS.get(rec["status"], rec["status"]),
        "allowed_actions": get_allowed_actions(sn, mode),
        "serial_accessible": rec["status"] in (STATUS_NEW, STATUS_FLASHED, STATUS_SN_WRITTEN, STATUS_REWORK),
        "history": get_sn_history(sn),
        "test_reports": get_test_reports(sn),
        "latest_report": get_latest_test_report(sn),
    }


def test_lookup_info(sn):
    info = full_sn_info(sn)
    status = info["status"]
    cfg = load_config()

    eligibility = "blocked"
    message = ""

    if status == "UNKNOWN":
        eligibility = "unknown"
        message = "SN inconnu — ce produit n'a pas ete programme en production"
    elif status in (STATUS_NEW, STATUS_FLASHED):
        eligibility = "not_ready"
        message = "Production non terminee — flash et injection SN requis avant test"
    elif status in (STATUS_ASSEMBLED, STATUS_SN_WRITTEN):
        eligibility = "ready"
        message = (
            "Scan valide — realisez le test (le firmware enregistre PASS/FAIL sur la carte en NVS), "
            "puis saisissez le meme verdict ici pour la base de donnees."
        )
    elif status == STATUS_OK:
        eligibility = "already_pass"
        message = "Test deja valide PASS — produit conforme, SN verrouille"
    elif status == STATUS_FAIL:
        eligibility = "failed"
        message = "Test FAIL enregistre — envoyer le produit en rework atelier"
    elif status == STATUS_REWORK:
        eligibility = "in_rework"
        message = "Produit en rework — terminer flash + injection atelier, puis re-tester"

    info.update({
        "eligibility": eligibility,
        "message": message,
        "testeur": cfg.get("testeur", ""),
        "station": cfg.get("test_station", ""),
        "known_defects": cfg.get("known_defects", DEFAULT_CONFIG["known_defects"]),
        "can_test": eligibility == "ready",
        "can_view_report": info.get("latest_report") is not None,
    })
    return info


def get_esptool_base_cmd():
    if shutil.which("esptool.py"):
        return ["esptool.py"]
    if shutil.which("esptool"):
        return ["esptool"]
    return ["python", "-m", "esptool"]


def list_com_ports():
    try:
        from serial.tools import list_ports
        return [p.device for p in list_ports.comports()]
    except ImportError:
        return []


def require_port():
    cfg = load_config()
    port = cfg.get("port")
    station = cfg.get("station_id") or get_request_station_id() or "?"
    if not port:
        raise RuntimeError(f"Port COM non configure pour le poste {station}. Allez dans CONFIG.")
    return port


def run_flash():
    cfg = load_config()
    fw = firmware_path(cfg.get("firmware_name"))
    if not fw or not os.path.exists(fw):
        return False, "Firmware introuvable dans bin_prod. Chargez un .bin dans CONFIG."
    port = require_port()
    timeout = cfg.get("timeout", 30)
    if timeout > 300:
        timeout = timeout / 1000
    chip = str(cfg.get("chip", "esp32s3")).replace("-", "").lower()
    cmd = get_esptool_base_cmd() + [
        "--chip", chip,
        "--port", port,
        "--baud", str(cfg.get("baud", 115200)),
        "write-flash",
        str(cfg.get("flash_addr", "0x10000")),
        fw,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=int(timeout))
    return result.returncode == 0, (result.stdout or "") + (result.stderr or "")


def open_serial_port(port, baud, timeout):
    """Open COM without toggling DTR/RTS (avoids ESP32 reset on connect/disconnect)."""
    try:
        import serial
    except ImportError:
        return None, "pyserial non installe (pip install pyserial)"
    ser = serial.Serial()
    ser.port = port
    ser.baudrate = baud
    ser.timeout = timeout
    ser.dtr = False
    ser.rts = False
    ser.open()
    ser.dtr = False
    ser.rts = False
    return ser, None


def close_serial_port(ser):
    if not ser or not ser.is_open:
        return
    try:
        ser.dtr = False
        ser.rts = False
    except Exception:
        pass
    ser.close()


INJECT_MAX_ATTEMPTS = 3


def _inject_sn_once(port, baud, timeout, command, expect):
    ser, err = open_serial_port(port, baud, timeout)
    if err:
        return False, err
    try:
        time.sleep(0.3)
        ser.reset_input_buffer()
        ser.write(command.encode("utf-8"))
        ser.flush()
        deadline = time.time() + timeout
        lines = []
        while time.time() < deadline:
            if ser.in_waiting:
                line = ser.readline().decode("utf-8", errors="replace").strip()
                if line:
                    lines.append(line)
                    if expect in line:
                        return True, "\n".join(lines)
            time.sleep(0.05)
        return False, f"Reponse '{expect}' non recue.\n" + ("\n".join(lines) if lines else "(aucune reponse)")
    finally:
        close_serial_port(ser)


def inject_sn_to_device(sn):
    cfg = load_config()
    port = require_port()
    baud = int(cfg.get("baud", 115200))
    timeout = float(cfg.get("inject_timeout", 5))
    command = cfg.get("sn_cmd", "SN_WRITE:{sn}\n").format(sn=sn)
    expect = cfg.get("sn_expect", "OK")

    logs = []
    for attempt in range(1, INJECT_MAX_ATTEMPTS + 1):
        if attempt > 1:
            time.sleep(0.5)
            logs.append(f"--- Tentative {attempt}/{INJECT_MAX_ATTEMPTS} ---")
        ok, detail = _inject_sn_once(port, baud, timeout, command, expect)
        logs.append(detail)
        if ok:
            if attempt > 1:
                logs.insert(0, f"Injection reussie a la tentative {attempt}/{INJECT_MAX_ATTEMPTS}")
            return True, "\n".join(logs)

    logs.append(f"Echec apres {INJECT_MAX_ATTEMPTS} tentatives.")
    return False, "\n".join(logs)


def check_rework_pin(pin):
    configured = load_config().get("rework_pin", DEFAULT_CONFIG["rework_pin"])
    if not configured:
        return True
    return str(pin) == str(configured)


def transition_sn(sn, action, mode="production", operator="", details=""):
    rec = get_sn_record(sn)
    from_status = rec["status"] if rec else STATUS_NEW
    if rec and rec["locked"]:
        return False, "SN verrouille definitivement", from_status

    maps = {"production": PRODUCTION_TRANSITIONS, "rework": REWORK_TRANSITIONS, "test": TEST_TRANSITIONS}
    transitions = maps.get(mode, {})
    allowed = transitions.get(from_status, {})
    if action not in allowed:
        return False, f"Action '{action}' interdite depuis '{from_status}'", from_status

    to_status = allowed[action]
    locked = to_status == STATUS_OK
    increment = action == "fail" and mode == "test"
    upsert_sn(sn, to_status, locked=locked, increment_attempts=increment)
    log_history(sn, action, from_status, to_status, True, details, operator)
    return True, to_status, to_status


def api_error(message, code=400, **extra):
    resp = {"success": False, "error": message}
    resp.update(extra)
    return jsonify(resp), code


def _pdf_text(text):
    """Helvetica core font: keep PDF-safe Latin-1 text."""
    return str(text or "").encode("latin-1", errors="replace").decode("latin-1")


def generate_report_pdf(sn, report):
    try:
        from fpdf import FPDF
    except ImportError:
        return None, "fpdf2 non installe (pip install fpdf2)"

    rec = get_sn_record(sn)
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 12, "RAPPORT DE TEST - SMART RECLOSER", new_x="LMARGIN", new_y="NEXT", align="C")
    pdf.ln(4)
    pdf.set_font("Helvetica", size=11)

    lines = [
        ("Numero de serie", sn),
        ("Resultat", report["result"]),
        ("Operateur", report.get("operator", "")),
        ("Poste", report.get("station", "")),
        ("Date", report.get("timestamp", "")),
        ("Statut produit", rec["status"] if rec else ""),
    ]
    if report.get("defect_code"):
        lines.append(("Code defaut", report["defect_code"]))
    if report.get("defect_detail"):
        lines.append(("Detail defaut", report["defect_detail"]))
    if report.get("notes"):
        lines.append(("Notes", report["notes"]))

    content_width = pdf.w - pdf.l_margin - pdf.r_margin
    label_width = 50

    for label, value in lines:
        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(label_width, 8, _pdf_text(label) + " :", new_x="RIGHT", new_y="TOP")
        pdf.set_font("Helvetica", size=10)
        value_width = max(content_width - label_width, 20)
        pdf.multi_cell(value_width, 8, _pdf_text(value))
        pdf.ln(1)

    pdf.ln(4)
    pdf.set_font("Helvetica", "I", 9)
    pdf.multi_cell(content_width, 6, _pdf_text("Document genere automatiquement - production ESP32"))

    out = os.path.join(REPORTS_DIR, f"{sn}_{report['id']}.pdf")
    pdf.output(out)
    return out, None


# =========================
# HTML PAGES
# =========================
@app.route("/")
@app.route("/index.html")
def index():
    return send_from_directory(BASE, "index.html")


@app.route("/test.html")
def test_page():
    return send_from_directory(BASE, "test.html")


@app.route("/config.html")
def config_page():
    return send_from_directory(BASE, "config.html")


@app.route("/rework.html")
def rework_page():
    return send_from_directory(BASE, "rework.html")


@app.route("/nav.css")
def nav_css():
    return send_from_directory(BASE, "nav.css")


@app.route("/station.js")
def station_js():
    return send_from_directory(BASE, "station.js")


# =========================
# CONFIG API
# =========================
@app.route("/ports")
def ports():
    return jsonify({"ports": list_com_ports()})


@app.route("/stations", methods=["GET", "POST"])
def stations_api():
    if request.method == "GET":
        return jsonify({"stations": list_stations(active_only=False)})

    data = request.get_json(silent=True) or {}
    station_id = (data.get("station_id") or "").strip()
    station_type = (data.get("station_type") or "").strip()
    if not station_id or station_type not in ("production", "test", "rework"):
        return api_error("station_id et station_type requis")
    upsert_station(data)
    return jsonify({"success": True, "stations": list_stations(active_only=False)})


@app.route("/config", methods=["GET", "POST"])
def config():
    station_id = request.args.get("station") or request.form.get("station_id") or get_request_station_id()

    if request.method == "GET":
        return jsonify(config_api_dict(station_id))

    if request.form.get("remove_firmware") == "1":
        remove_firmware_file()
        return jsonify({"success": True, "firmware": None, "firmware_ready": False})

    global_updates = {}
    for key in ("sn_prefix", "sn_cmd", "sn_expect", "chip", "flash_addr"):
        val = request.form.get(key)
        if val:
            if key == "sn_prefix":
                global_updates[key] = val.strip().upper()
            elif key == "chip":
                global_updates[key] = val.strip().replace("-", "").lower()
            else:
                global_updates[key] = val
    val = request.form.get("inject_timeout")
    if val:
        global_updates["inject_timeout"] = float(val)
    if "rework_pin" in request.form:
        global_updates["rework_pin"] = request.form.get("rework_pin", "").strip()
    defects = request.form.get("known_defects")
    if defects is not None and defects != "":
        global_updates["known_defects"] = [d.strip() for d in defects.split("\n") if d.strip()]

    fw_file = request.files.get("firmware")
    if fw_file and fw_file.filename:
        save_firmware_file(fw_file)
        global_updates.pop("firmware_name", None)
    if global_updates:
        set_global_config(global_updates)

    target_station = (request.form.get("station_id") or station_id or "").strip()
    port = request.form.get("port")
    baud = request.form.get("baud")
    timeout = request.form.get("timeout")
    testeur = request.form.get("testeur")
    if target_station and any(v is not None and v != "" for v in (port, baud, timeout, testeur)):
        save_station_hardware(
            target_station,
            port=port if port else None,
            baud=baud if baud else None,
            timeout=timeout if timeout else None,
            testeur=testeur if testeur else None,
        )

    cfg = load_config(target_station)
    firmware_name = get_firmware_status(cfg)
    return jsonify({
        "success": True,
        "firmware": firmware_name,
        "firmware_ready": firmware_name is not None,
    })


@app.route("/config/firmware/remove", methods=["POST"])
def remove_firmware_route():
    remove_firmware_file()
    return jsonify({"success": True, "firmware": None, "firmware_ready": False})


# =========================
# SN API
# =========================
@app.route("/sn/current")
def sn_current():
    return jsonify(get_current_sn_info())


@app.route("/sn")
def sn_lookup():
    sn = request.args.get("value", "").strip()
    if not sn:
        return api_error("SN vide")
    return jsonify(full_sn_info(sn))


# =========================
# PRODUCTION API
# =========================
def production_action(action, hw_func=None):
    data = request.get_json(silent=True) or {}
    sn = (data.get("sn") or "").strip() or get_current_sn_info()["sn"]
    operator = data.get("operator", "production")
    rec = get_sn_record(sn)
    from_status = rec["status"] if rec else STATUS_NEW
    if rec and rec["locked"]:
        return api_error("SN verrouille", sn=sn)

    log_details = ""
    if hw_func:
        try:
            ok, log_details = hw_func(sn)
        except subprocess.TimeoutExpired:
            log_history(sn, action, from_status, from_status, False, "Timeout", operator)
            return api_error("Timeout flash", sn=sn)
        except Exception as e:
            log_history(sn, action, from_status, from_status, False, str(e), operator)
            return api_error(str(e), sn=sn)
        if not ok:
            log_history(sn, action, from_status, from_status, False, log_details, operator)
            return jsonify({"success": False, "error": f"Echec {action}", "sn": sn, "log": log_details})

    ok, result, to_status = transition_sn(sn, action, "production", operator, log_details)
    if not ok:
        return api_error(result, sn=sn)

    next_info = None
    if action == "inject" and to_status == STATUS_ASSEMBLED:
        increment_sn_counter()
        next_info = get_current_sn_info()

    payload = {
        "success": True,
        "sn": sn,
        "status": to_status,
        "log": log_details,
        **full_sn_info(sn),
    }
    if next_info:
        payload["next_production_sn"] = next_info["sn"]
        payload["production_ready"] = next_info
    return jsonify(payload)


@app.route("/production/flash", methods=["POST"])
def production_flash():
    return production_action("flash", lambda sn: run_flash())


@app.route("/production/inject", methods=["POST"])
def production_inject():
    return production_action("inject", lambda sn: inject_sn_to_device(sn))


@app.route("/flash", methods=["POST"])
def flash_legacy():
    return production_flash()


# =========================
# TEST API
# =========================
@app.route("/test/lookup")
def test_lookup():
    sn = request.args.get("sn", "").strip()
    if not sn:
        return api_error("SN requis")
    return jsonify(test_lookup_info(sn))


@app.route("/test/pass", methods=["POST"])
def test_pass():
    data = request.get_json(silent=True) or {}
    sn = (data.get("sn") or "").strip()
    if not sn:
        return api_error("SN requis")

    info = test_lookup_info(sn)
    if not info["can_test"]:
        return api_error(info["message"], sn=sn, eligibility=info["eligibility"])

    cfg = load_config()
    operator = cfg.get("testeur", "Operateur Test")
    station = cfg.get("test_station") or cfg.get("station_id") or "TEST-01"
    notes = (data.get("notes") or "").strip()

    ok, result, to_status = transition_sn(sn, "pass", "test", operator, notes)
    if not ok:
        return api_error(result, sn=sn)

    report_id, ts = save_test_report(sn, "PASS", operator, station, notes=notes)
    report = {
        "id": report_id, "sn": sn, "result": "PASS",
        "operator": operator, "station": station, "notes": notes, "timestamp": ts,
    }
    pdf_path, pdf_err = generate_report_pdf(sn, report)

    return jsonify({
        "success": True, "sn": sn, "status": to_status,
        "report": report, "pdf_url": f"/test/report/{report_id}/pdf" if pdf_path else None,
        "pdf_error": pdf_err, **test_lookup_info(sn),
    })


@app.route("/test/fail", methods=["POST"])
def test_fail():
    data = request.get_json(silent=True) or {}
    sn = (data.get("sn") or "").strip()
    defect_code = (data.get("defect_code") or "").strip()
    defect_detail = (data.get("defect_detail") or "").strip()
    notes = (data.get("notes") or "").strip()

    if not sn:
        return api_error("SN requis")
    if not defect_code:
        return api_error("Selectionnez un defaut")

    is_other = "autre" in defect_code.lower()
    if is_other and not defect_detail:
        return api_error("Precisez le defaut dans le champ 'Autre defaut'")

    info = test_lookup_info(sn)
    if not info["can_test"]:
        return api_error(info["message"], sn=sn)

    cfg = load_config()
    operator = cfg.get("testeur", "Operateur Test")
    station = cfg.get("test_station") or cfg.get("station_id") or "TEST-01"
    detail = defect_detail if is_other else defect_code

    ok, result, to_status = transition_sn(sn, "fail", "test", operator, detail)
    if not ok:
        return api_error(result, sn=sn)

    report_id, ts = save_test_report(sn, "FAIL", operator, station, defect_code, detail, notes)
    report = {
        "id": report_id, "sn": sn, "result": "FAIL", "operator": operator, "station": station,
        "defect_code": defect_code, "defect_detail": detail, "notes": notes, "timestamp": ts,
    }
    pdf_path, pdf_err = generate_report_pdf(sn, report)

    return jsonify({
        "success": True, "sn": sn, "status": to_status,
        "report": report, "pdf_url": f"/test/report/{report_id}/pdf" if pdf_path else None,
        "pdf_error": pdf_err, **test_lookup_info(sn),
    })


@app.route("/test/report/<int:report_id>/pdf")
def test_report_pdf(report_id):
    report = get_test_report_by_id(report_id)
    if not report:
        return api_error("Rapport introuvable", 404)

    sn = report["sn"]
    path = os.path.join(REPORTS_DIR, f"{sn}_{report_id}.pdf")
    if not os.path.exists(path):
        path, err = generate_report_pdf(sn, report)
        if err:
            return api_error(err, 500)
    return send_file(path, as_attachment=True, download_name=f"rapport_{sn}.pdf")


# =========================
# REWORK API
# =========================
def require_rework_auth(data):
    return check_rework_pin(data.get("pin", ""))


@app.route("/rework/start", methods=["POST"])
def rework_start():
    data = request.get_json(silent=True) or {}
    if not require_rework_auth(data):
        return api_error("Code technicien invalide", 403)
    sn = (data.get("sn") or "").strip()
    if not sn:
        return api_error("SN requis")
    rec = get_sn_record(sn)
    if not rec:
        return api_error("SN inconnu")
    if rec["locked"]:
        return api_error("SN verrouille")
    if rec["status"] != STATUS_FAIL:
        return api_error(f"Rework impossible (etat: {rec['status']}, attendu: FAIL)")
    ok, result, _ = transition_sn(sn, "start", "rework", data.get("operator", "technicien"), "Ouverture rework")
    if not ok:
        return api_error(result, sn=sn)
    return jsonify({"success": True, **full_sn_info(sn)})


def rework_action(action, hw_func=None):
    data = request.get_json(silent=True) or {}
    if not require_rework_auth(data):
        return api_error("Code technicien invalide", 403)
    sn = (data.get("sn") or "").strip()
    if not sn:
        return api_error("SN requis")
    rec = get_sn_record(sn)
    if not rec or rec["locked"]:
        return api_error("SN invalide ou verrouille", sn=sn)
    if action not in REWORK_TRANSITIONS.get(rec["status"], {}):
        return api_error(
            f"Action '{action}' interdite depuis '{rec['status']}'",
            sn=sn,
            **full_sn_info(sn),
        )

    from_status = rec["status"]
    log_details = ""
    if hw_func:
        try:
            ok, log_details = hw_func(sn)
        except subprocess.TimeoutExpired:
            return api_error("Timeout flash", sn=sn)
        except Exception as e:
            return api_error(str(e), sn=sn)
        if not ok:
            log_history(sn, f"rework_{action}", from_status, from_status, False, log_details, "technicien")
            return jsonify({"success": False, "error": f"Echec {action}", "sn": sn, "log": log_details})

    ok, result, to_status = transition_sn(sn, action, "rework", "technicien", log_details)
    if not ok:
        return api_error(result, sn=sn)

    msg = ""
    if action == "inject" and to_status == STATUS_ASSEMBLED:
        msg = "Pret pour re-test sur poste TEST"

    return jsonify({
        "success": True, "sn": sn, "status": to_status,
        "log": log_details, "message": msg, **full_sn_info(sn),
    })


@app.route("/rework/flash", methods=["POST"])
def rework_flash():
    return rework_action("flash", lambda sn: run_flash())


@app.route("/rework/inject", methods=["POST"])
def rework_inject():
    return rework_action("inject", lambda sn: inject_sn_to_device(sn))


@app.route("/rework", methods=["POST"])
def rework_legacy():
    return rework_flash()


if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)
