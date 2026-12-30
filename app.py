from __future__ import annotations

import socket
import ssl
from concurrent.futures import ThreadPoolExecutor
from ipaddress import IPv4Address, IPv4Network
import subprocess
import time
import hashlib
import re
import secrets
import tempfile
import json
import os
from datetime import datetime, timedelta, timezone
from hmac import compare_digest
from http.client import RemoteDisconnected
from http.cookiejar import CookieJar
from pathlib import Path
from threading import Event, Lock, Thread
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import (
    HTTPCookieProcessor, HTTPDigestAuthHandler, HTTPPasswordMgrWithDefaultRealm, HTTPRedirectHandler,
    HTTPSHandler, ProxyHandler, build_opener,
)

from flask import Flask, Response, jsonify, render_template, request
from werkzeug.serving import make_server

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STATUS_FILE = DATA_DIR / "phones.json"
PHONE_LOGIN_FILE = DATA_DIR / "phone-login.json"
LOGIN_COOKIE = "dnd_phone_access"
LOGIN_PATH = "/api/phone-login"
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
    "redirection-on": {"call_forwarding": True},
    "redirection-off": {"call_forwarding": False},
    "offhook": {},
    "onhook": {},
    "incoming": {"ringing": True},
    "missed": {"ringing": False},
    "connected": {"connected": True, "ringing": False},
    "disconnected": {"connected": False, "ringing": False},
}

WEBHOOK_USER = "root"
WEBHOOK_PASSWORD = "lbs2021"
WEBHOOK_KEY = "DND"
DND_COOLDOWN_SECONDS = 5
DND_CONFIRM_SECONDS = 2
POLL_TIMEOUT = timedelta(minutes=3)
DIALING_TIMEOUT = timedelta(minutes=2)
SHOW_LAST_SEEN_AFTER = timedelta(minutes=10)
READONLY_USERNAME = os.getenv("READONLY_USERNAME", "")
READONLY_PASSWORD = os.getenv("READONLY_PASSWORD", "")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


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


# Persisted reachability and device details survive a restart, live calls do not.
awaiting_status = set(load_statuses())


def reset_live_status(phone):
    phone.update(dnd=None, connected=None, ringing=False)
    phone.pop("dialing_since", None)


def save_statuses(statuses: dict[str, dict]) -> None:
    write_private_json(STATUS_FILE, statuses)


def write_private_json(path: Path, payload: dict) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as tmp:
        json.dump(payload, tmp, indent=2, ensure_ascii=False, sort_keys=True)
    os.replace(tmp.name, path)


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

        if not isinstance(value, dict):
            value = {"name": str(value)}
        order = value.get("id")
        parsed_users[mac] = {
            "name": str(value.get("name") or mac),
            "allow_dnd": value.get("allow_dnd") is True,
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
        if isinstance(mac, dict) and set(mac) == {"heading"}:
            title = mac["heading"]
            if not isinstance(title, str) or not title.strip() or len(title) > 60:
                raise ValueError("Überschrift muss 1 bis 60 Zeichen enthalten.")
            title.encode("utf-8")
            mac["heading"] = title.strip()
            continue
        if not isinstance(mac, str) or mac not in users or mac in seen:
            raise ValueError("Doppeltes oder unbekanntes Telefon im Raster.")
        seen.add(mac)
    return slots


def current_config():
    users, slots = load_user_config()
    statuses = load_statuses()
    for mac in sorted(statuses):
        if mac in awaiting_status:
            reset_live_status(statuses[mac])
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
        if not isinstance(entry, dict) or set(entry) - {"name", "id", "allow_dnd", "use_poll"}:
            raise ValueError(f"Ungültiger Eintrag für {mac}")
        name, order = entry.get("name"), entry.get("id")
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            raise ValueError(f"Name für {mac} muss 1 bis 120 Zeichen enthalten.")
        name.encode("utf-8")
        if order is not None and type(order) is not int:
            raise ValueError(f"Ungültige ID für {mac}")
        allow_dnd = entry.get("allow_dnd", False)
        if not isinstance(allow_dnd, bool):
            raise ValueError(f"Ungültige DND-Freigabe für {mac}")
        # Accept the retired flag in older exports without carrying it forward.
        if "use_poll" in entry and not isinstance(entry["use_poll"], bool):
            raise ValueError(f"Ungültige Poll-Einstellung für {mac}")
        users[mac] = {"name": name.strip(), "id": order, "allow_dnd": allow_dnd}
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
            "ringing": False,
            "call_forwarding": False,
            "last_event": "created",
            "updated_at": utc_now_iso(),
        }

    return statuses[mac]


FIRMWARE_NUMBER = r"[0-9]{1,5}(?:\.[0-9]{1,5}){2,3}"
SNOM_FIRMWARE = re.compile(
    rf"\bsnom\s*[a-z0-9]{{1,20}}(?:-SIP)?[ /]+({FIRMWARE_NUMBER})(?=$|[\s;)])",
    re.IGNORECASE | re.ASCII,
)


def reported_firmware():
    # Snom includes the phone version before the bootloader version in its HTTP user agent.
    match = SNOM_FIRMWARE.search(request.headers.get("User-Agent", ""))
    if match:
        return match.group(1)
    values = request.args.getlist("fw")
    if len(values) == 1:
        value = values[0].strip()
        if re.fullmatch(FIRMWARE_NUMBER, value):
            return value
        match = SNOM_FIRMWARE.fullmatch(value)
        if match:
            return match.group(1)
    return None


def public_phone_state(phone):
    return {key: value for key, value in phone.items() if key != "firmware_version"}


def request_ip() -> str | None:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        first_ip = forwarded.split(",", 1)[0].strip()
        if first_ip:
            return first_ip

    return request.remote_addr


def phone_url(ip: str, page: str = "", auth: str = "") -> str:
    return f"https://{auth}{ip}/{page}"


class PhoneRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Keep the phone's certificate exception on this device and HTTPS only.
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc not in (req.host, req.host + ":443"):
            return None
        if target.path == "/command.htm":
            return None  # A redirect must not trigger a second command.
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class PhoneDigestAuthHandler(HTTPDigestAuthHandler):
    def http_error_401(self, req, fp, code, msg, headers):
        # A first 401 is the normal Digest challenge. Do not let urllib
        # recursively re-submit an already rejected Authorization header.
        if req.has_header(self.auth_header):
            return None
        # Digest needs only the headers. Release the first connection before
        # opening a second one on a phone with limited HTTPS connections.
        fp.close()
        return super().http_error_401(req, fp, code, msg, headers)


def trigger_dnd_webhook(ip: str) -> tuple[bool | None, str, int | None]:
    """A None outcome means the toggle may have executed without a response."""
    url = phone_url(ip, "command.htm") + "?" + urlencode({"key": WEBHOOK_KEY})

    password_mgr = HTTPPasswordMgrWithDefaultRealm()
    password_mgr.add_password(None, phone_url(ip), WEBHOOK_USER, WEBHOOK_PASSWORD)
    cookies = CookieJar()
    # Snom devices use self-signed certificates that may not name the LAN IP.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE

    for attempt in range(2):
        opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context),
                              PhoneRedirectHandler(), HTTPCookieProcessor(cookies),
                              PhoneDigestAuthHandler(password_mgr))
        try:
            with opener.open(url, timeout=5) as response:
                return True, "ok", response.status
        except HTTPError as exc:
            exc.close()
            if exc.code != 401:
                return False, f"http_error:{exc.code}", exc.code
            # A redirect may mean the command already took effect. Never
            # replay a toggle because a subsequent page rejected the login.
            if exc.geturl() != url:
                return False, "HTTP 401 nach Weiterleitung. Bitte zuerst den DND-Status prüfen.", 401
            if attempt:
                return False, "Das Telefon hat die DND-Anmeldung zweimal abgelehnt (HTTP 401).", 401
            time.sleep(0.5)
        except OSError as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            if isinstance(reason, ConnectionRefusedError):
                return False, f"{ip} lehnt die HTTPS-Verbindung auf Port 443 ab.", None
            if isinstance(reason, RemoteDisconnected):
                return None, f"{ip} hat die HTTPS-Verbindung ohne Antwort geschlossen.", None
            if isinstance(reason, (ConnectionResetError, ssl.SSLEOFError, TimeoutError)):
                return None, f"Keine HTTPS-Antwort von {ip}.", None
            return False, f"HTTPS-Verbindung zu {ip} fehlgeschlagen ({reason}).", None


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


LAN_NETWORKS = tuple(IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
# Keep healthy probes in memory. Persist the last success when an outage starts.
last_probe = {}
missed_probe = set()


def probe_target(phone):
    if phone.get("forwarded"):
        return None
    try:
        address = IPv4Address(str(phone.get("ip")))
    except ValueError:
        return None
    return str(address) if any(address in net for net in LAN_NETWORKS) else None


def reachable(ip):
    try:
        with socket.create_connection((ip, 443), timeout=2):
            return True
    except OSError:
        return False


def clear_probe_state(mac, phone):
    missed_probe.discard(mac)
    last_probe.pop(mac, None)
    phone.pop("offline_since", None)


def check_phones(pool):
    with state_lock:
        before = load_statuses()
        # Keep checking the web port until each phone sends its first poll.
        targets = {mac: probe_target(phone) for mac, phone in before.items()
                   if not phone.get("last_poll_at")}
    ips = {ip for ip in targets.values() if ip}
    if not ips:
        return

    # A phone can send a newer event or change IP while the probes run.
    def probe(ip):
        return ip, reachable(ip), utc_now_iso()

    results = {ip: (ok, stamp) for ip, ok, stamp in pool.map(probe, ips)}
    with state_lock:
        statuses = load_statuses()
        changed = False
        for mac, ip in targets.items():
            if not ip or mac not in statuses:
                continue
            phone = statuses[mac]
            if phone.get("last_poll_at"):
                continue
            if probe_target(phone) != ip or phone.get("updated_at") != before[mac].get("updated_at"):
                continue
            online, stamp = results[ip]
            if online:
                missed_probe.discard(mac)
                last_probe[mac] = stamp
                if phone.pop("offline_since", None):
                    phone["last_reachable_at"] = stamp
                    changed = True
            elif mac not in missed_probe:
                missed_probe.add(mac)
            elif not phone.get("offline_since"):
                phone.pop("dialing_since", None)
                phone["offline_since"] = stamp
                phone["last_reachable_at"] = last_probe.get(mac, phone.get("last_reachable_at") or phone.get("updated_at"))
                changed = True
        if changed:
            save_statuses(statuses)


def monitor_phones():
    with ThreadPoolExecutor(max_workers=8) as pool:
        while True:
            try:
                check_phones(pool)
            except Exception:
                app.logger.exception("Erreichbarkeitsprüfung fehlgeschlagen")
            time.sleep(20)


def offline_since(phone, now):
    if phone.get("last_poll_at"):
        deadline = datetime.fromisoformat(phone["last_reachable_at"]) + POLL_TIMEOUT
        if now >= deadline:
            return deadline
    elif phone.get("offline_since"):
        return datetime.fromisoformat(phone["offline_since"])
    return None


def tile_status(phone, offline_at, now):
    if offline_at is not None:
        return "offline"
    if not phone or not phone.get("updated_at"):
        return "unknown"
    if phone.get("ringing"):
        return "ringing"
    if phone.get("connected"):
        return "busy"
    # A missed on-hook notification must not leave the tile blinking indefinitely.
    if phone.get("dialing_since") and now < datetime.fromisoformat(phone["dialing_since"]) + DIALING_TIMEOUT:
        return "dialing"
    if phone.get("dnd"):
        return "dnd"
    if phone.get("dnd") is None or phone.get("connected") is None:
        return "unknown"
    if phone.get("call_forwarding"):
        return "forwarding"
    # A phone first discovered by heartbeat has not necessarily reported idle.
    if phone.get("last_event") == "created":
        return "unknown"
    return "free"


def build_phone_payload():
    with state_lock:
        config, statuses = current_config()
    now = utc_now()
    user_config = config["users"]
    phones = []
    headings = []
    for position, mac in enumerate(config["slots"]):
        if mac is None:
            continue
        if isinstance(mac, dict):
            headings.append({"position": position, "heading": mac["heading"]})
            continue
        phone = statuses.get(mac, {})
        offline_at = offline_since(phone, now)
        show_last_seen = offline_at is not None and now - offline_at > SHOW_LAST_SEEN_AFTER
        phones.append(
            {
                "mac": mac,
                "dnd": bool(phone.get("dnd", False)),
                "connected": bool(phone.get("connected", False)),
                "ringing": bool(phone.get("ringing", False)),
                "call_forwarding": bool(phone.get("call_forwarding", False)),
                "last_event": phone.get("last_event", "config-only"),
                "updated_at": phone.get("updated_at"),
                **public_phone_state(phone),
                "allow_dnd": user_config[mac].get("allow_dnd", False),
                "position": position,
                "display_name": get_display_name(mac, user_config),
                "status": tile_status(phone, offline_at, now),
                "last_reachable_at": phone.get("last_reachable_at") if show_last_seen else None,
            }
        )

    return phones, len(config["slots"]), headings


def phones_response():
    phones, size, headings = build_phone_payload()
    response = jsonify(phones=phones, headings=headings, size=size, updated_at=utc_now_iso())
    response.cache_control.no_store = True
    return response


class PendingDnd:
    def __init__(self, ip: str, previous: bool | None):
        self.ip = ip
        self.previous = previous
        self.confirmed = Event()

    def observe(self, phone, event, change):
        if "dnd" not in change or probe_target(phone) != self.ip:
            return
        # With no baseline only an explicit DND action identifies a change.
        if self.previous is None and event not in ("dnd-on", "dnd-off"):
            return
        if change["dnd"] != self.previous:
            self.confirmed.set()


dnd_in_progress: dict[str, PendingDnd] = {}


def apply_snapshot(phone, args, stamp, *, ready=False):
    """Only apply concrete values. Some firmware leaves URL variables unexpanded."""
    values = {}
    dnd = args.getlist("dnd")
    if len(dnd) == 1:
        mode = dnd[0].strip().lower()
        if mode in ("on", "off", "1", "0"):
            values["dnd"] = phone["dnd"] = mode in ("on", "1")

    calls = args.getlist("calls")
    if len(calls) == 1 and re.fullmatch(r"[0-9]{1,3}", calls[0]):
        values["calls"] = int(calls[0])
        phone["connected"] = values["calls"] > 0
        # Ringing and dialing can both have zero connected lines.
        if phone["connected"]:
            phone["ringing"] = False
            phone.pop("dialing_since", None)

    if ready:
        phone.update(last_event="ready", updated_at=stamp, last_ready_at=stamp,
                     last_ready_values=values)
        return values
    phone["last_poll_at"] = stamp
    phone["last_poll_values"] = values
    if phone.get("last_event") == "created" and "dnd" in values and "calls" in values:
        phone["last_event"] = "poll"
        phone["updated_at"] = stamp
    return values


def update_status(event: str):
    heartbeat = event == "heartbeat"
    ready = event == "ready"
    change = {} if heartbeat or ready else EVENT_MAP.get(event)
    if change is None:
        return jsonify({"ok": False, "error": "unknown event"}), 404

    mac_raw = request.args.get("mac", "")
    if not mac_raw:
        return jsonify({"ok": False, "error": "missing mac"}), 400

    mac = normalize_mac(mac_raw)
    if not MAC_PATTERN.fullmatch(mac):
        return jsonify(ok=False, error="invalid mac"), 400

    firmware = reported_firmware()
    with state_lock:
        user_config, slots = load_user_config()
        ensure_user(mac, user_config, slots)
        statuses = load_statuses()
        phone = upsert_phone(statuses, mac)
        if ready or mac in awaiting_status:
            reset_live_status(phone)
        if firmware:
            phone["firmware_version"] = firmware
        clear_probe_state(mac, phone)
        stamp = utc_now_iso()
        phone["last_reachable_at"] = stamp
        if heartbeat or ready:
            change = apply_snapshot(phone, request.args, stamp, ready=ready)
        else:
            phone.update(change)
            if event == "offhook" and not phone.get("ringing") and not phone.get("connected"):
                phone["dialing_since"] = stamp
            elif event in ("onhook", "incoming", "missed", "connected", "disconnected"):
                phone.pop("dialing_since", None)
            phone["last_event"] = event
            phone["updated_at"] = stamp

        incoming_ip = request_ip()
        phone["forwarded"] = incoming_ip != request.remote_addr
        if incoming_ip and incoming_ip != str(phone.get("ip") or ""):
            phone["ip"] = incoming_ip

        save_statuses(statuses)
        awaiting_status.discard(mac)
        pending = dnd_in_progress.get(mac)
        if pending:
            pending.observe(phone, event, change)

    if heartbeat or ready:
        response = Response(status=200)
        response.cache_control.no_store = True
        return response
    return jsonify({"ok": True, "mac": mac, "event": event, "state": public_phone_state(phone)})


def trigger_phone_dnd(mac: str):
    normalized_mac = normalize_mac(mac)

    with state_lock:
        statuses = load_statuses()
        phone = statuses.get(normalized_mac)

        if not phone:
            return jsonify({"ok": False, "error": "unknown mac"}), 404

        users, _ = load_user_config()
        if offline_since(phone, utc_now()) is not None:
            return jsonify(ok=False, error="Telefon nicht erreichbar."), 503
        if not users.get(normalized_mac, {}).get("allow_dnd"):
            return jsonify(ok=False, error="DND für dieses Telefon nicht freigegeben."), 403

        ip = probe_target(phone)
        if not ip:
            return jsonify(ok=False, error="Keine direkt gemeldete private IPv4-Adresse für dieses Telefon."), 400

        if normalized_mac in dnd_in_progress:
            return jsonify(ok=False, error="Für dieses Telefon läuft bereits ein DND-Aufruf."), 429

        now = utc_now()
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
        previous = phone.get("dnd")
        if normalized_mac in awaiting_status or (
            phone.get("last_event") == "created" and "dnd" not in phone.get("last_poll_values", {})
        ):
            previous = None
        pending = PendingDnd(ip, previous)
        dnd_in_progress[normalized_mac] = pending

    try:
        ok, detail, status_code = trigger_dnd_webhook(ip)
        # The phone may report DND before the HTTPS request returns. Wait
        # outside state_lock so the status endpoint can still receive events.
        if ok is None and not pending.confirmed.wait(DND_CONFIRM_SECONDS):
            return jsonify(
                ok=False, error="dnd unconfirmed", mac=normalized_mac, ip=ip,
                detail=f"{detail} Bitte vor dem nächsten Klick den DND-Status am Telefon prüfen.",
            ), 502
    finally:
        with state_lock:
            del dnd_in_progress[normalized_mac]
    if ok is False:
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
            "confirmed_by": "phone" if ok is None else "https",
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


def phone_login():
    try:
        return json.loads(PHONE_LOGIN_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def phone_access(login):
    cookie = request.cookies.get(LOGIN_COOKIE, "")
    return bool(login and compare_digest(cookie.encode(), login["token"].encode()))


def valid_login_field(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit
            and all(c.isprintable() for c in value))


def manage_phone_login():
    # Port 80 has no general login. Only an authorized browser can change
    # credentials or receive an authenticated redirect.
    if request.method != "GET" and request.headers.get("X-DND-Login") != "manage":
        return jsonify(error="Ungültige Anfrage."), 403
    if request.method == "PUT":
        if not request.is_json or not request.content_length or request.content_length > 8192:
            return jsonify(error="Ungültige Anfrage."), 400
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error="Zugangsdaten fehlen."), 400
        username, password = data.get("username"), data.get("password")
        if not valid_login_field(username, 128) or not valid_login_field(password, 512):
            return jsonify(error="Benutzername und Passwort prüfen."), 400

    with state_lock:
        login = phone_login()
        active = phone_access(login)
        if request.method == "PUT":
            if login and not active:
                # Another browser must prove knowledge of the existing credentials.
                user_ok = compare_digest(username.encode(), login["username"].encode())
                password_ok = compare_digest(password.encode(), login["password"].encode())
                if not user_ok or not password_ok:
                    return jsonify(error="Die hinterlegten Zugangsdaten stimmen nicht überein."), 403
            else:
                login = dict(username=username, password=password, token=secrets.token_urlsafe(32))
                write_private_json(PHONE_LOGIN_FILE, login)
            active = True
        elif request.method == "DELETE":
            if not active:
                return jsonify(error="Browser nicht freigeschaltet."), 403
            PHONE_LOGIN_FILE.unlink()
            login = None
            active = False
        elif request.method == "POST":
            active = False  # Sign out just this browser.

    response = jsonify(configured=bool(login), active=active)
    if request.method == "PUT":
        response.set_cookie(LOGIN_COOKIE, login["token"], path=LOGIN_PATH,
                            max_age=365 * 86400, httponly=True, samesite="Strict",
                            secure=request.is_secure)
    elif request.method in ("POST", "DELETE"):
        response.delete_cookie(LOGIN_COOKIE, path=LOGIN_PATH)
    return response


def open_phone(mac, ip, page=""):
    if (request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
            or request.headers.get("Sec-Fetch-Dest", "document") != "document"
            or "prefetch" in request.headers.get("Sec-Purpose", "")):
        return "Bitte aus der Verwaltung öffnen.", 403
    with state_lock:
        phone = load_statuses().get(mac, {})
        if probe_target(phone) != ip:
            return "Telefonadresse geändert oder unbekannt. Bitte die Verwaltung neu laden.", 409
        login = phone_login()
    auth = ""
    if phone_access(login):
        auth = quote(login["username"], safe="") + ":" + quote(login["password"], safe="") + "@"
    # Empty response: no credential-bearing URL in the HTML body.
    return Response(status=302, headers={"Location": phone_url(ip, page, auth),
                                         "Referrer-Policy": "no-referrer"})


def create_admin_app() -> Flask:
    version = installed_version()
    flask_app = Flask(__name__)

    flask_app.add_url_rule(LOGIN_PATH, view_func=manage_phone_login, methods=["GET", "PUT", "DELETE", "POST"])
    flask_app.add_url_rule(LOGIN_PATH + "/<mac>/<ip>/", view_func=open_phone)
    flask_app.add_url_rule(LOGIN_PATH + "/<mac>/<ip>/update.htm", view_func=open_phone,
                           defaults={"page": "update.htm"})

    @flask_app.after_request
    def protect_management(response):
        response.headers["X-Frame-Options"] = "DENY"
        if request.path.startswith(LOGIN_PATH):
            response.cache_control.no_store = True
        return response

    @flask_app.get("/")
    def settings():
        response = Response(render_template("settings.html", version=version))
        response.cache_control.no_store = True
        return response

    @flask_app.get("/api/status")
    def admin_status():
        with state_lock:
            config, statuses = current_config()
        now = utc_now()
        details = request.args.get("details") == "1"
        result = {}
        for mac in config["users"]:
            phone = statuses.get(mac, {})
            state = tile_status(phone, offline_since(phone, now), now)
            if details:
                result[mac] = {"state": state, "ip": phone.get("ip"),
                               "last_poll_at": phone.get("last_poll_at")}
                ip = probe_target(phone)
                if ip:
                    result[mac]["web_url"] = phone_url(ip)
                if phone.get("call_forwarding"):
                    result[mac]["call_forwarding"] = True
                if phone.get("firmware_version"):
                    result[mac]["firmware_version"] = phone["firmware_version"]
                if phone.get("last_poll_at"):
                    result[mac]["last_poll_values"] = phone.get("last_poll_values", {})
                if phone.get("last_ready_at"):
                    result[mac]["last_ready_at"] = phone["last_ready_at"]
                    result[mac]["last_ready_values"] = phone["last_ready_values"]
            else:
                result[mac] = state
        return jsonify(result)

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
    Thread(target=monitor_phones, daemon=True).start()
    for server in (readonly, admin):
        Thread(target=server.serve_forever, daemon=True).start()
    dashboard.serve_forever()
