from __future__ import annotations

import subprocess
import time
import hashlib
import re
import tempfile
import json
import os
from datetime import datetime, timezone
from hmac import compare_digest
from pathlib import Path
from threading import Lock
from threading import Thread
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPDigestAuthHandler, HTTPPasswordMgrWithDefaultRealm, build_opener

from flask import Flask, Response, jsonify, render_template, request
from werkzeug.serving import make_server

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STATUS_FILE = DATA_DIR / "phones.json"
DEFAULT_CONFIG_FILE = Path("/opt/dnd-monitor/config/users.json")
LOCAL_CONFIG_FILE = BASE_DIR / "config" / "users.json"


def resolve_config_file() -> Path:
    if DEFAULT_CONFIG_FILE.exists():
        return DEFAULT_CONFIG_FILE
    if LOCAL_CONFIG_FILE.exists():
        return LOCAL_CONFIG_FILE
    if DEFAULT_CONFIG_FILE.parent.exists():
        return DEFAULT_CONFIG_FILE
    return LOCAL_CONFIG_FILE


CONFIG_FILE = resolve_config_file()

state_lock = Lock()


EVENT_MAP = {
    "dnd-on": {"dnd": True},
    "dnd-off": {"dnd": False},
    "connected": {"connected": True},
    "disconnected": {"connected": False},
}

WEBHOOK_USER = "root"
WEBHOOK_PASSWORD = "lbs2021"
WEBHOOK_KEY = "DND"
DND_COOLDOWN_SECONDS = 5
READONLY_USERNAME = os.getenv("READONLY_USERNAME", "")
READONLY_PASSWORD = os.getenv("READONLY_PASSWORD", "")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATUS_FILE.touch(exist_ok=True)
    if STATUS_FILE.stat().st_size == 0:
        STATUS_FILE.write_text("{}", encoding="utf-8")


ensure_dirs()


def load_statuses() -> dict[str, dict]:
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, FileNotFoundError):
        return {}


def save_statuses(statuses: dict[str, dict]) -> None:
    STATUS_FILE.write_text(
        json.dumps(statuses, indent=2, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )


def load_user_config():
    config_candidates = [CONFIG_FILE]
    fallback = LOCAL_CONFIG_FILE if CONFIG_FILE == DEFAULT_CONFIG_FILE else DEFAULT_CONFIG_FILE
    config_candidates.append(fallback)

    raw = None
    for config_file in config_candidates:
        if not config_file.exists():
            continue
        try:
            raw = json.loads(config_file.read_text(encoding="utf-8"))
            break
        except json.JSONDecodeError:
            continue

    raw = raw or {}
    users = raw.get("users", {})

    parsed_users: dict[str, dict] = {}
    for mac_raw, value in users.items():
        mac = str(mac_raw).upper()

        if isinstance(value, dict):
            name = str(value.get("name") or mac)
            order = value.get("id")
        else:
            name = str(value)
            order = None

        parsed_users[mac] = {
            "name": name,
            "id": order if isinstance(order, int) else None,
        }

    return parsed_users, layout(raw, parsed_users)


def layout(payload, users):
    # Legacy IDs are sorting keys, not physical positions.
    if "slots" not in payload:
        return sorted(users, key=lambda mac: (
            users[mac]["id"] if users[mac]["id"] is not None else 1_000_000,
            users[mac]["name"].lower(), mac,
        ))
    slots = payload["slots"]
    if not isinstance(slots, list):
        raise ValueError("Ungültige Platzliste.")
    seen = set()
    for mac in slots:
        if mac is None:
            continue
        if not isinstance(mac, str) or mac not in users or mac in seen:
            raise ValueError("Doppeltes oder unbekanntes Telefon im Raster.")
        seen.add(mac)
    return slots


def current_config():
    users, slots = load_user_config()
    statuses = load_statuses()
    for mac in sorted(statuses):
        if mac not in users:
            users[mac] = {"name": mac, "id": None}
    return {"users": users, "slots": slots}, statuses


def save_user_config(users, slots):
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {"users": users, "slots": slots}
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=CONFIG_FILE.parent, delete=False
    ) as tmp:
        json.dump(payload, tmp, indent=2, ensure_ascii=False)
    os.replace(tmp.name, CONFIG_FILE)


MAC_PATTERN = re.compile(r"[0-9A-F]{2}(?:[:-]?[0-9A-F]{2}){5}")


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Doppelte Felder in der JSON-Datei.")
    return result


def validate_users(payload):
    if not isinstance(payload, dict) or "users" not in payload or set(payload) - {"users", "slots"}:
        raise ValueError("Eine JSON-Datei mit dem Feld users auswählen.")
    entries = payload["users"]
    if not isinstance(entries, dict):
        raise ValueError("Die Telefonliste ist leer oder ungültig.")
    users = {}
    for key, entry in entries.items():
        mac = normalize_mac(key)
        if not MAC_PATTERN.fullmatch(mac) or mac in users:
            raise ValueError(f"Ungültige oder doppelte MAC-Adresse: {key}")
        if isinstance(entry, str):
            entry = {"name": entry}
        if not isinstance(entry, dict) or set(entry) - {"name", "id"}:
            raise ValueError(f"Ungültiger Eintrag für {mac}")
        name, order = entry.get("name"), entry.get("id")
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            raise ValueError(f"Name für {mac} muss 1 bis 120 Zeichen enthalten.")
        name.encode("utf-8")
        if order is not None and type(order) is not int:
            raise ValueError(f"Ungültige ID für {mac}")
        users[mac] = {"name": name.strip(), "id": order}
    return users


def next_free_user_id(users: dict[str, dict], start: int = 101) -> int:
    used_ids = {
        entry.get("id")
        for entry in users.values()
        if isinstance(entry.get("id"), int)
    }
    next_id = start
    while next_id in used_ids:
        next_id += 1
    return next_id


def ensure_user(mac: str, users: dict[str, dict], slots) -> dict:
    if mac not in users:
        users[mac] = {
            "name": mac,
            "id": next_free_user_id(users),
        }
        save_user_config(users, slots)

    return users[mac]


def normalize_mac(mac: str) -> str:
    return mac.strip().upper()


def get_display_name(mac: str, user_config: dict[str, dict]) -> str:
    return user_config.get(mac, {}).get("name", mac)


def upsert_phone(statuses: dict[str, dict], mac: str) -> dict:
    if mac not in statuses:
        statuses[mac] = {
            "mac": mac,
            "dnd": False,
            "connected": False,
            "last_event": "created",
            "updated_at": utc_now_iso(),
        }

    return statuses[mac]


def request_ip() -> str | None:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        first_ip = forwarded.split(",", 1)[0].strip()
        if first_ip:
            return first_ip

    return request.remote_addr


def trigger_dnd_webhook(ip: str) -> tuple[bool, str, int | None]:
    url = f"http://{ip}/command.htm?{urlencode({'key': WEBHOOK_KEY})}"

    password_mgr = HTTPPasswordMgrWithDefaultRealm()
    password_mgr.add_password(None, url, WEBHOOK_USER, WEBHOOK_PASSWORD)
    auth_handler = HTTPDigestAuthHandler(password_mgr)
    opener = build_opener(auth_handler)

    try:
        with opener.open(url, timeout=5) as response:
            return True, "ok", getattr(response, "status", 200)
    except HTTPError as exc:
        return False, f"http_error:{exc.code}", exc.code
    except URLError as exc:
        return False, f"url_error:{exc.reason}", None


def parse_iso_datetime(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def is_in_cooldown(phone: dict, now: datetime) -> tuple[bool, int]:
    last_triggered = str(phone.get("last_dnd_trigger_at") or "").strip()
    if not last_triggered:
        return False, 0

    last_dt = parse_iso_datetime(last_triggered)
    if last_dt is None:
        return False, 0

    delta_seconds = (now - last_dt).total_seconds()
    if delta_seconds >= DND_COOLDOWN_SECONDS:
        return False, 0

    remaining = int(DND_COOLDOWN_SECONDS - delta_seconds)
    if (DND_COOLDOWN_SECONDS - delta_seconds) > remaining:
        remaining += 1

    return True, max(remaining, 1)


def tile_status(phone: dict) -> str:
    if not phone or not phone.get("updated_at"):
        return "unknown"
    if phone.get("connected"):
        return "busy"
    if phone.get("dnd"):
        return "dnd"
    return "free"


def build_phone_payload():
    with state_lock:
        config, statuses = current_config()
    user_config = config["users"]
    phones = []
    for position, mac in enumerate(config["slots"]):
        if mac is None:
            continue
        phone = statuses.get(mac, {})
        phones.append(
            {
                "mac": mac,
                "dnd": bool(phone.get("dnd", False)),
                "connected": bool(phone.get("connected", False)),
                "last_event": phone.get("last_event", "config-only"),
                "updated_at": phone.get("updated_at"),
                **phone,
                "position": position,
                "display_name": get_display_name(mac, user_config),
                "status": tile_status(phone),
            }
        )

    return phones, len(config["slots"])


def phones_response():
    phones, size = build_phone_payload()
    response = jsonify(phones=phones, size=size, updated_at=utc_now_iso())
    response.cache_control.no_store = True
    return response


def update_status(event: str):
    change = EVENT_MAP.get(event)
    if change is None:
        return jsonify({"ok": False, "error": "unknown event"}), 404

    mac_raw = request.args.get("mac", "")
    if not mac_raw:
        return jsonify({"ok": False, "error": "missing mac"}), 400

    mac = normalize_mac(mac_raw)
    if not MAC_PATTERN.fullmatch(mac):
        return jsonify(ok=False, error="invalid mac"), 400

    with state_lock:
        user_config, slots = load_user_config()
        ensure_user(mac, user_config, slots)
        statuses = load_statuses()
        phone = upsert_phone(statuses, mac)
        phone.update(change)
        phone["last_event"] = event

        incoming_ip = request_ip()
        if incoming_ip and incoming_ip != str(phone.get("ip") or ""):
            phone["ip"] = incoming_ip

        phone["updated_at"] = utc_now_iso()
        save_statuses(statuses)

    return jsonify({"ok": True, "mac": mac, "event": event, "state": phone})


def trigger_phone_dnd(mac: str):
    normalized_mac = normalize_mac(mac)

    with state_lock:
        statuses = load_statuses()
        phone = statuses.get(normalized_mac)

        if not phone:
            return jsonify({"ok": False, "error": "unknown mac"}), 404

        ip = str(phone.get("ip") or "").strip()
        if not ip:
            return jsonify({"ok": False, "error": "missing ip for mac"}), 400

        now = datetime.now(timezone.utc)
        in_cooldown, remaining_seconds = is_in_cooldown(phone, now)
        if in_cooldown:
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "cooldown active",
                        "mac": normalized_mac,
                        "ip": ip,
                        "retry_after": remaining_seconds,
                    }
                ),
                429,
            )

        phone["last_dnd_trigger_at"] = now.isoformat()
        save_statuses(statuses)

    ok, detail, status_code = trigger_dnd_webhook(ip)
    if not ok:
        return (
            jsonify({
                "ok": False,
                "error": "webhook failed",
                "detail": detail,
                "mac": normalized_mac,
                "ip": ip,
            }),
            502,
        )

    return jsonify(
        {
            "ok": True,
            "mac": normalized_mac,
            "ip": ip,
            "webhook_status": status_code,
            "cooldown_seconds": DND_COOLDOWN_SECONDS,
        }
    )


def _request_port() -> int | None:
    port = request.environ.get("SERVER_PORT")
    if port is None:
        return None
    try:
        return int(port)
    except (TypeError, ValueError):
        return None


def create_app(*, read_only: bool = False, readonly_port: int | None = None) -> Flask:
    flask_app = Flask(__name__)

    def is_read_only_request() -> bool:
        if read_only:
            return True
        if readonly_port is None:
            return False
        return _request_port() == readonly_port

    def is_readonly_auth_valid() -> bool:
        auth = request.authorization
        if auth is None or auth.type.lower() != "basic":
            return False
        return compare_digest(auth.username or "", READONLY_USERNAME) and compare_digest(
            auth.password or "",
            READONLY_PASSWORD,
        )

    def readonly_auth_required_response() -> Response:
        return Response(
            "Authentication required",
            401,
            {"WWW-Authenticate": 'Basic realm="DND Monitor 5001"'},
        )

    @flask_app.before_request
    def enforce_readonly_auth():
        if not is_read_only_request():
            return None
        if request.path.startswith("/status/") or request.path.startswith("/api/"):
            return None
        if is_readonly_auth_valid():
            return None
        return readonly_auth_required_response()

    @flask_app.get("/")
    def dashboard():
        return render_template("index.html", read_only=is_read_only_request())

    @flask_app.get("/api/phones")
    def phones_api():
        return phones_response()

    @flask_app.get("/status/<event>")
    def status_endpoint(event: str):
        return update_status(event)

    @flask_app.post("/api/phones/<mac>/dnd")
    def dnd_endpoint(mac: str):
        if is_read_only_request():
            return jsonify({"ok": False, "error": "read only mode"}), 403
        return trigger_phone_dnd(mac)

    return flask_app


def check_main():
    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=BASE_DIR, check=True, capture_output=True,
            text=True, timeout=20, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        ).stdout.strip()

    if git("branch", "--show-current") != "main":
        return "branch"
    git("fetch", "--no-tags", "--no-write-fetch-head",
        "https://github.com/dataklo/dnd-monitor.git",
        "+refs/heads/main:refs/dnd-monitor/latest")
    target = git("rev-parse", "refs/dnd-monitor/latest")
    if target == git("rev-parse", "HEAD"):
        return "current"
    git("merge-base", "--is-ancestor", "HEAD", target)
    git("diff", "--quiet", "HEAD", "--")
    return "available"


class UpdateCheck:
    def __init__(self):
        self.lock = Lock()
        self.until = 0
        self.status = "idle"

    def refresh(self):
        try:
            status = check_main()
        except (OSError, subprocess.SubprocessError):
            status = "error"
        with self.lock:
            self.status = status
            self.until = time.monotonic() + (60 if status == "error" else 300)

    def get(self, *, force=False):
        with self.lock:
            expired = time.monotonic() >= self.until
            if self.status != "checking" and (expired or (force and self.status != "starting")):
                self.status = "checking"
                Thread(target=self.refresh, daemon=True).start()
            return self.status

    def claim(self):
        with self.lock:
            if self.status != "available" or time.monotonic() >= self.until:
                return False
            self.status = "starting"
            self.until = time.monotonic() + 15
            return True


def installed_version():
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"], cwd=BASE_DIR,
            capture_output=True, text=True, timeout=3, check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unbekannt"


def create_admin_app() -> Flask:
    version = installed_version()
    flask_app = Flask(__name__)

    @flask_app.get("/")
    def settings():
        response = Response(render_template("settings.html", version=version))
        response.cache_control.no_store = True
        return response

    @flask_app.get("/api/status")
    def admin_status():
        with state_lock:
            config, statuses = current_config()
        return jsonify({mac: tile_status(statuses.get(mac, {})) for mac in config["users"]})

    updates = UpdateCheck()

    def update_state():
        status = DATA_DIR / "update-state"
        try:
            with status.open() as stream:
                stamp = os.fstat(stream.fileno()).st_mtime
                value = stream.read().strip()
        except FileNotFoundError:
            return "idle", 0
        if value == "running" and time.time() - stamp > 330:
            value = "failed"
        return value, stamp

    @flask_app.post("/api/update")
    def start_update():
        # A browser from another origin cannot send this header without CORS.
        if request.headers.get("X-DND-Update") != "start":
            return jsonify(error="Ungültige Anfrage."), 403
        if update_state()[0] == "running" or not updates.claim():
            return jsonify(error="Kein neues Update bereit."), 409
        try:
            subprocess.run(["systemctl", "start", "--no-block", "dnd-monitor-update.service"],
                           timeout=5, check=True)
        except (OSError, subprocess.SubprocessError):
            return jsonify(error="Update-Dienst konnte nicht starten."), 503
        return jsonify(ok=True), 202

    @flask_app.get("/api/update")
    def update_status_info():
        state, stamp = update_state()
        check = "running" if state == "running" else updates.get(
            force=request.headers.get("X-DND-Update") == "check"
        )
        response = jsonify(state=state, stamp=stamp, check=check, version=version)
        response.cache_control.no_store = True
        return response

    @flask_app.route("/api/config", methods=["GET", "PUT", "POST"])
    def configuration():
        if request.method in ("POST", "PUT"):
            if not request.is_json or not request.content_length or request.content_length > 1048576:
                return jsonify(error="JSON bis 1 MB erforderlich."), 400
            try:
                payload = json.loads(request.data, object_pairs_hook=unique_fields)
                users = validate_users(payload)
                slots = layout(payload, users)
            except (json.JSONDecodeError, UnicodeError, RecursionError):
                return jsonify(error="Ungültige JSON-Datei."), 400
            except ValueError as exc:
                return jsonify(error=str(exc)), 400
            if request.method == "POST":
                return jsonify(users=users, slots=slots)  # Importvorschau

        with state_lock:
            current, _ = current_config()
            revision = hashlib.sha256(json.dumps(current, sort_keys=True).encode()).hexdigest()
            if request.method == "PUT":
                if not request.if_match.contains(revision):
                    return jsonify(error="Konfiguration geändert. Bitte Seite neu laden."), 409
                save_user_config(users, slots)
                return jsonify(ok=True)
            response = jsonify(current)
            response.set_etag(revision)
            response.cache_control.no_store = True
            return response

    return flask_app


app = create_app(read_only=False, readonly_port=5001)
readonly_app = create_app(read_only=True)
admin_app = create_admin_app()


if __name__ == "__main__":
    ensure_dirs()
    # Bind all listeners before serving so systemd detects port conflicts.
    dashboard = make_server("0.0.0.0", 5000, app, threaded=True)
    readonly = make_server("0.0.0.0", 5001, readonly_app, threaded=True)
    admin = make_server("0.0.0.0", 80, admin_app, threaded=True)
    for server in (readonly, admin):
        Thread(target=server.serve_forever, daemon=True).start()
    dashboard.serve_forever()
