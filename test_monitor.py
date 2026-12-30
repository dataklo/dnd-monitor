import time
import shutil
import socket
import ssl
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch
from runpy import run_path


class MonitorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        shutil.copy(Path(__file__).with_name("app.py"), root)
        module = run_path(str(root / "app.py"))
        g = module["current_config"].__globals__
        g["DEFAULT_CONFIG_FILE"] = g["CONFIG_FILE"] = root / "config/users.json"
        self.g = g
        self.admin = module["admin_app"].test_client()
        self.dashboard = module["app"].test_client()
        self.readonly = module["readonly_app"].test_client()

    def save(self, payload):
        tag = self.admin.get("/api/config").headers["ETag"]
        return self.admin.put("/api/config", json=payload, headers={"If-Match": tag})

    def test_incoming_call(self):
        mac = "000000000001"
        self.assertEqual(self.save({"users": {mac: "A"}}).status_code, 200)
        for event, expected in [
            ("incoming", "ringing"), ("connected", "busy"), ("disconnected", "free"),
            ("incoming", "ringing"), ("disconnected", "free"),
            ("dnd-on", "dnd"), ("incoming", "ringing"), ("missed", "dnd"),
        ]:
            with self.subTest(event=event, expected=expected):
                self.assertEqual(self.dashboard.get(f"/status/{event}?mac={mac}").status_code, 200)
                for client in (self.dashboard, self.readonly):
                    self.assertEqual(client.get("/api/phones").json["phones"][0]["status"], expected)
                self.assertEqual(self.admin.get("/api/status").json[mac], expected)

    def test_handset_events_and_call_priority(self):
        mac = "000000000001"
        self.save({"users": {mac: "Büro"}})
        for event, expected in [
            ("offhook", "dialing"), ("onhook", "free"),
            ("incoming", "ringing"), ("offhook", "ringing"), ("missed", "free"),
            ("offhook", "dialing"), ("incoming", "ringing"), ("connected", "busy"),
            ("offhook", "busy"), ("onhook", "busy"), ("disconnected", "free"),
            ("offhook", "dialing"), ("connected", "busy"), ("disconnected", "free"),
            ("offhook", "dialing"), ("disconnected", "free"),
            ("dnd-on", "dnd"), ("offhook", "dialing"), ("onhook", "dnd"),
        ]:
            with self.subTest(event=event, expected=expected):
                result = self.dashboard.get(f"/status/{event}?mac={mac}")
                self.assertEqual(result.status_code, 200)
                self.assertEqual(self.admin.get("/api/status").json[mac], expected)
                for client in (self.dashboard, self.readonly):
                    self.assertEqual(client.get("/api/phones").json["phones"][0]["status"], expected)

    def test_dialing_polls_and_missing_onhook(self):
        mac = "000000000001"
        now = self.g["utc_now"]()
        with patch.dict(self.g, utc_now=lambda: now):
            self.dashboard.get("/status/offhook?mac=" + mac)
            now += timedelta(minutes=1)
            self.dashboard.get("/status/heartbeat?calls=0&dnd=on&mac=" + mac)
            self.assertEqual(self.admin.get("/api/status").json[mac], "dialing")
            now += timedelta(minutes=1)
            self.assertEqual(self.admin.get("/api/status").json[mac], "dnd")
            self.dashboard.get("/status/offhook?mac=" + mac)
            self.dashboard.get("/status/heartbeat?calls=1&mac=" + mac)
            self.assertEqual(self.admin.get("/api/status").json[mac], "busy")
            self.dashboard.get("/status/heartbeat?calls=0&mac=" + mac)
            self.assertEqual(self.admin.get("/api/status").json[mac], "dnd")

    def test_forwarding_persists_per_phone_alongside_other_states(self):
        office, home = "000000000001", "000000000002"
        self.save({"users": {office: "A", home: "A"}, "slots": [office, home]})
        self.dashboard.get("/status/disconnected?mac=" + home)
        now = self.g["utc_now"]()

        def verify(expected, active=True):
            for client in (self.dashboard, self.readonly):
                phones = client.get("/api/phones").json["phones"]
                self.assertEqual([p["status"] for p in phones], [expected, "free"])
                self.assertEqual([p["call_forwarding"] for p in phones], [active, False])
            details = self.admin.get("/api/status?details=1").json[office]
            self.assertEqual(details["state"], expected)
            self.assertEqual(details.get("call_forwarding", False), active)
            self.assertEqual(details["web_url"], "https://192.168.11.143/")

        def send(event, **args):
            self.dashboard.get("/status/" + event, query_string={"mac": office, **args},
                               environ_base={"REMOTE_ADDR": "192.168.11.143"})

        with patch.dict(self.g, utc_now=lambda: now):
            for event, expected in [
                ("redirection-on", "forwarding"), ("offhook", "dialing"),
                ("onhook", "forwarding"), ("incoming", "ringing"), ("connected", "busy"),
                ("disconnected", "forwarding"), ("dnd-on", "dnd"), ("dnd-off", "forwarding"),
            ]:
                send(event)
                verify(expected)
            send("heartbeat", calls=0, dnd="off")
            verify("forwarding")
            now += timedelta(minutes=14)
            verify("offline")
            send("heartbeat")
            verify("forwarding")
            send("redirection-off")
            verify("free", False)

    def test_ready_resets_temporary_states_without_faking_a_poll(self):
        mac = "000000000001"
        self.save({"users": {mac: "Büro"}})

        def send(event, **args):
            result = self.dashboard.get("/status/" + event, query_string={"mac": mac, **args})
            self.assertEqual(result.status_code, 200)
            return self.admin.get("/api/status?details=1").json[mac]

        for event in ("offhook", "incoming", "connected", "dnd-on"):
            send(event)
            info = send("ready", dnd="off", calls="0")
            self.assertEqual(info["state"], "free")
            self.assertIsNone(info["last_poll_at"])
            self.assertEqual(info["last_ready_values"], {"dnd": False, "calls": 0})
        self.assertEqual(send("ready", dnd="on", calls="0")["state"], "dnd")
        self.assertEqual(send("ready", dnd="off", calls="1")["state"], "busy")
        self.assertEqual(send("ready", dnd="$dnd_mode1", calls="0")["state"], "unknown")
        self.assertEqual(send("heartbeat", dnd="off", calls="0")["state"], "free")
        self.assertEqual(send("ready", dnd="off")["state"], "unknown")

    def test_monitor_restart_waits_for_current_status_per_phone(self):
        office, home = "000000000001", "000000000002"
        self.save({"users": {office: "A", home: "A"}, "slots": [office, home]})
        self.dashboard.get("/status/heartbeat?dnd=off&calls=0&mac=" + office)
        self.dashboard.get("/status/incoming?mac=" + home)
        module = run_path(str(self.g["BASE_DIR"] / "app.py"))
        g = module["current_config"].__globals__
        g["DEFAULT_CONFIG_FILE"] = g["CONFIG_FILE"] = self.g["CONFIG_FILE"]
        dashboard = module["app"].test_client()
        admin = module["admin_app"].test_client()
        self.assertEqual(admin.get("/api/status").json, {office: "unknown", home: "unknown"})
        for client in (dashboard, module["readonly_app"].test_client()):
            phones = client.get("/api/phones").json["phones"]
            self.assertEqual([p["status"] for p in phones], ["unknown", "unknown"])
        dashboard.get("/status/heartbeat?mac=" + office)
        self.assertEqual(admin.get("/api/status").json[office], "unknown")
        dashboard.get("/status/heartbeat?dnd=on&calls=0&mac=" + office)
        self.assertEqual(admin.get("/api/status").json, {office: "dnd", home: "unknown"})
        dashboard.get("/status/heartbeat?dnd=off&calls=0&mac=" + home)
        self.assertEqual(admin.get("/api/status").json, {office: "dnd", home: "free"})

    def test_first_poll_discovers_phone(self):
        mac = "000000000001"
        heartbeat = f"/status/heartbeat?mac={mac}"
        self.assertEqual(self.dashboard.get("/status/heartbeat?mac=$mac").status_code, 400)
        self.assertEqual(self.admin.get("/api/config").json["users"], {})
        self.assertEqual(self.dashboard.get(heartbeat).status_code, 200)
        config = self.admin.get("/api/config").json
        self.assertNotIn("use_poll", config["users"][mac])
        self.assertFalse(config["users"][mac]["allow_dnd"])
        self.assertEqual(config["slots"], [])
        self.assertTrue(self.admin.get("/api/status?details=1").json[mac]["last_poll_at"])
        self.assertEqual(self.admin.get("/api/status").json[mac], "unknown")

    def test_snom_firmware_in_management_only(self):
        office, home = "000000000001", "000000000002"
        self.assertEqual(self.save({"users": {office: "Büro", home: "Homeoffice"},
                                    "slots": [office]}).status_code, 200)
        agent = "Mozilla/4.0 (compatible; snomD385-SIP 10.1.169.16 2010.12-00001 000000000001)"
        response = self.dashboard.get("/status/dnd-on?mac=" + office, headers={"User-Agent": agent})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("firmware_version", response.json["state"])
        self.readonly.get("/status/heartbeat?mac=" + home,
                          headers={"User-Agent": "snomD385-SIP/10.1.175.10"})
        details = self.admin.get("/api/status?details=1").json
        self.assertEqual(details[office]["firmware_version"], "10.1.169.16")
        self.assertEqual(details[home]["firmware_version"], "10.1.175.10")
        self.assertNotIn("Mozilla", self.g["STATUS_FILE"].read_text())
        self.assertEqual(self.admin.get("/api/status").json[office], "dnd")
        self.assertNotIn("firmware_version", self.admin.get("/api/config").json["users"][office])
        for client in (self.dashboard, self.readonly):
            self.assertNotIn("firmware_version", client.get("/api/phones").json["phones"][0])

    def test_phone_links_follow_direct_lan_addresses_in_management_only(self):
        mac = "000000000001"
        self.save({"users": {mac: "Büro"}, "slots": [mac]})

        def link():
            return self.admin.get("/api/status?details=1").json[mac].get("web_url")

        self.assertIsNone(link())
        path = "/status/heartbeat?mac=" + mac
        for ip in ("192.168.11.143", "10.0.2.34", "172.20.1.82"):
            self.dashboard.get(path, environ_base={"REMOTE_ADDR": ip})
            self.assertEqual(link(), f"https://{ip}/")
        for client in (self.dashboard, self.readonly):
            self.assertNotIn("web_url", client.get("/api/phones").json["phones"][0])
        for ip in ("127.0.0.1", "169.254.169.254", "203.0.113.1", "192.168.1.2@example.org"):
            self.dashboard.get(path, environ_base={"REMOTE_ADDR": ip})
            self.assertIsNone(link())
        self.dashboard.get(path, headers={"X-Forwarded-For": "192.168.11.143"})
        self.assertIsNone(link())

    def test_phone_login_redirects_and_privacy(self):
        mac, ip = "000000000001", "192.168.11.143"
        self.dashboard.get("/status/heartbeat?mac=" + mac, environ_base={"REMOTE_ADDR": ip})
        login = "/api/phone-login"
        path = f"{login}/{mac}/{ip}/"
        credentials = {"username": "test@example", "password": "special:@/?#%ä"}
        headers = {"X-DND-Login": "manage"}
        self.assertEqual(self.admin.get(path).location, f"https://{ip}/")
        self.assertEqual(self.admin.put(login, json=credentials).status_code, 403)
        for invalid in ("", "a\nb", 3, "a" * 513):
            data = {**credentials, "password": invalid}
            self.assertEqual(self.admin.put(login, json=data, headers=headers).status_code, 400)
        saved = self.admin.put(login, json=credentials, headers=headers)
        self.assertEqual(saved.json, {"active": True, "configured": True})
        self.assertIn("HttpOnly", saved.headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", saved.headers["Set-Cookie"])
        self.assertEqual(self.g["PHONE_LOGIN_FILE"].stat().st_mode & 0o777, 0o600)
        for page in ("", "update.htm"):
            result = self.admin.get(path + page)
            self.assertEqual(result.status_code, 302)
            self.assertEqual(result.location,
                             f"https://test%40example:special%3A%40%2F%3F%23%25%C3%A4@{ip}/{page}")
            self.assertEqual(result.data, b"")
            self.assertTrue(result.cache_control.no_store)
            self.assertEqual(result.headers["Referrer-Policy"], "no-referrer")
        for url in (login, "/api/config", "/api/status?details=1"):
            response = self.admin.get(url)
            self.assertNotIn(b"special", response.data)
            self.assertNotIn(b"test@example", response.data)
        for client in (self.dashboard, self.readonly):
            self.assertEqual(client.get(login).status_code, 404)
            self.assertEqual(client.get(path).status_code, 404)
        self.assertEqual(self.admin.get(path + "command.htm").status_code, 404)
        self.assertEqual(self.admin.get(path, headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        self.assertEqual(self.admin.get(path.replace(ip, "192.168.11.1")).status_code, 409)
        self.dashboard.get("/status/heartbeat?mac=" + mac, environ_base={"REMOTE_ADDR": "10.0.0.2"})
        self.assertEqual(self.admin.get(path).status_code, 409)
        self.dashboard.get("/status/heartbeat?mac=" + mac, headers={"X-Forwarded-For": ip})
        self.assertEqual(self.admin.get(path).status_code, 409)

    def test_phone_login_browser_access_and_revocation(self):
        login = "/api/phone-login"
        headers = {"X-DND-Login": "manage"}
        credentials = {"username": "test", "password": "test password"}
        self.dashboard.get("/status/heartbeat?mac=000000000001", environ_base={"REMOTE_ADDR": "10.0.0.7"})
        path = login + "/000000000001/10.0.0.7/"
        self.admin.put(login, json=credentials, headers=headers)
        other = self.g["create_admin_app"]().test_client()
        self.assertEqual(other.get(login).json, {"active": False, "configured": True})
        self.assertEqual(other.get(path).location, "https://10.0.0.7/")
        self.assertEqual(other.delete(login, headers=headers).status_code, 403)
        different = {**credentials, "password": "new password"}
        self.assertEqual(other.put(login, json=different, headers=headers).status_code, 403)
        self.assertTrue(other.put(login, json=credentials, headers=headers).json["active"])
        self.assertEqual(other.get(path).location, "https://test:test%20password@10.0.0.7/")
        self.assertTrue(self.admin.put(login, json=different, headers=headers).json["active"])
        self.assertFalse(other.get(login).json["active"])
        self.assertEqual(other.get(path).location, "https://10.0.0.7/")
        self.assertFalse(self.admin.post(login, headers=headers).json["active"])
        self.assertFalse(self.admin.get(login).json["active"])
        self.assertTrue(other.put(login, json=different, headers=headers).json["active"])
        self.assertFalse(other.delete(login, headers=headers).json["configured"])
        self.assertFalse(self.g["PHONE_LOGIN_FILE"].exists())
        self.assertEqual(other.get(path).location, "https://10.0.0.7/")

    def test_firmware_updates_and_invalid_reports(self):
        mac = "000000000001"
        path = "/status/heartbeat?mac=" + mac

        def version():
            return self.admin.get("/api/status?details=1").json[mac].get("firmware_version")

        self.dashboard.get(path, headers={"User-Agent": "Mozilla/5.0 Chrome/123.0.0.0"})
        self.assertIsNone(version())
        self.dashboard.get(path + "&fw=snomD385-SIP%2010.1.35.0")
        self.assertEqual(version(), "10.1.35.0")
        self.dashboard.get(path, headers={"User-Agent": "snomD385-SIP 10.1.175.10"})
        for suffix in ("", "&fw=$firmware_version", "&fw=10.1.0.1<script>", "&fw=1.2.3&fw=4.5.6"):
            self.dashboard.get(path + suffix)
            self.assertEqual(version(), "10.1.175.10")
        self.dashboard.get(path + "&fw=10.1.180.1")
        self.assertEqual(version(), "10.1.180.1")

    def test_poll_status_per_device(self):
        office, home = "000000000001", "000000000002"
        config = {"users": {office: "Büro", home: "Homeoffice"}, "slots": [office, home]}
        self.assertEqual(self.save(config).status_code, 200)

        def poll(mac, dnd, calls):
            response = self.dashboard.get("/status/heartbeat", query_string={
                "mac": mac, "dnd": dnd, "calls": calls,
            })
            self.assertEqual(response.status_code, 200)

        poll(office, "off", 2)
        poll(home, "on", 0)
        for client in (self.dashboard, self.readonly):
            phones = client.get("/api/phones").json["phones"]
            self.assertEqual([p["status"] for p in phones], ["busy", "dnd"])
        details = self.admin.get("/api/status?details=1").json
        self.assertEqual(details[office]["last_poll_values"], {"calls": 2, "dnd": False})
        self.assertEqual(details[home]["last_poll_values"], {"calls": 0, "dnd": True})

        # A later snapshot corrects missed call-end and DND-off actions.
        poll(office, "off", 0)
        self.assertEqual(self.admin.get("/api/status").json, {office: "free", home: "dnd"})
        poll(home, "off", 0)
        self.assertEqual(self.admin.get("/api/status").json[home], "free")

    def test_missing_poll_values_keep_actions(self):
        mac = "000000000001"
        path = "/status/heartbeat?mac=" + mac
        self.dashboard.get("/status/dnd-on?mac=" + mac)
        self.dashboard.get("/status/connected?mac=" + mac)
        for params in ("", "&dnd=&calls=", "&dnd=$dnd_mode1&calls=$nr_ongoing_calls",
                       "&dnd=nope&calls=-1", "&dnd=off&dnd=on&calls=0&calls=1"):
            with self.subTest(params=params):
                self.assertEqual(self.dashboard.get(path + params).status_code, 200)
                info = self.admin.get("/api/status?details=1").json[mac]
                self.assertEqual(info["last_poll_values"], {})
                self.assertEqual(info["state"], "busy")
        self.dashboard.get(path + "&calls=0")
        self.assertEqual(self.admin.get("/api/status").json[mac], "dnd")
        self.dashboard.get(path + "&dnd=off&calls=$nr_ongoing_calls")
        self.assertEqual(self.admin.get("/api/status").json[mac], "free")
        self.dashboard.get("/status/incoming?mac=" + mac)
        self.dashboard.get(path + "&dnd=off&calls=0")
        self.assertEqual(self.admin.get("/api/status").json[mac], "ringing")
        self.dashboard.get(path + "&calls=1")
        self.assertEqual(self.admin.get("/api/status").json[mac], "busy")

    def test_legacy_poll_flags_are_ignored(self):
        a, b = "000000000001", "000000000002"
        users = {a: {"name": "A", "use_poll": False}, b: {"name": "B", "use_poll": True}}
        self.g["save_user_config"](users, [a, b])
        for mac in users:
            self.assertEqual(self.dashboard.get(f"/status/heartbeat?mac={mac}").status_code, 200)
        for result in (self.admin.get("/api/config"), self.admin.post("/api/config", json={"users": users})):
            for user in result.json["users"].values():
                self.assertNotIn("use_poll", user)
        self.assertEqual(self.save({"users": users}).status_code, 200)
        for user in self.admin.get("/api/config").json["users"].values():
            self.assertNotIn("use_poll", user)

    def test_first_poll_replaces_port_checks(self):
        mac = "000000000001"
        source = {"REMOTE_ADDR": "192.168.1.5"}
        self.dashboard.get(f"/status/dnd-on?mac={mac}", environ_base=source)
        with self.g["ThreadPoolExecutor"](1) as pool, patch("socket.create_connection") as connect:
            connect.side_effect = TimeoutError
            self.g["check_phones"](pool)
            self.g["check_phones"](pool)
            self.assertEqual(connect.call_count, 2)
            self.assertEqual(self.admin.get("/api/status").json[mac], "offline")
            self.dashboard.get(f"/status/heartbeat?mac={mac}", environ_base=source)
            self.g["check_phones"](pool)
            self.assertEqual(connect.call_count, 2)
            self.assertEqual(self.admin.get("/api/status").json[mac], "dnd")
            config = self.admin.get("/api/config").json
            config["users"][mac]["name"] = "Empfang"
            self.assertEqual(self.save(config).status_code, 200)
            self.g["check_phones"](pool)
            self.assertEqual(connect.call_count, 2)

    def test_poll_timeout_and_recovery(self):
        mac = "000000000001"
        heartbeat = f"/status/heartbeat?mac={mac}"
        user = {"name": "A", "allow_dnd": True}
        self.assertEqual(self.save({"users": {mac: user}}).status_code, 200)
        start = datetime(2026, 1, 1, 23, 58, tzinfo=timezone.utc)

        def phone():
            return self.dashboard.get("/api/phones").json["phones"][0]

        with patch.dict(self.g, utc_now=lambda: now):
            now = start
            self.dashboard.get(f"/status/incoming?mac={mac}")
            now += timedelta(minutes=5)
            self.assertEqual(phone()["status"], "ringing")
            source = {"REMOTE_ADDR": "10.0.0.3"}
            response = self.dashboard.get(heartbeat, environ_base=source)
            self.assertTrue(response.cache_control.no_store)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(phone()["last_event"], "incoming")
            self.assertEqual(phone()["updated_at"], start.isoformat())
            with self.g["ThreadPoolExecutor"](1) as pool, patch("socket.create_connection") as connect:
                self.g["check_phones"](pool)
                connect.assert_not_called()
            last_seen = now
            now += timedelta(seconds=179)
            self.assertEqual(phone()["status"], "ringing")
            now += timedelta(seconds=1)
            self.assertEqual(phone()["status"], "offline")
            self.assertEqual(self.dashboard.post(f"/api/phones/{mac}/dnd").status_code, 503)
            now += timedelta(minutes=10)
            self.assertIsNone(phone()["last_reachable_at"])
            now += timedelta(seconds=1)
            self.assertEqual(phone()["last_reachable_at"], last_seen.isoformat())
            self.dashboard.get(heartbeat, environ_base=source)
            self.assertIsNone(phone()["last_reachable_at"])
            self.assertEqual(phone()["status"], "ringing")
            self.dashboard.get(f"/status/connected?mac={mac}")
            self.assertEqual(phone()["status"], "busy")
            now += timedelta(hours=1)
            self.assertEqual(phone()["status"], "offline")
            self.assertEqual(self.dashboard.get(heartbeat).status_code, 200)
            self.assertEqual(phone()["status"], "busy")
            user["use_poll"] = "false"
            self.assertEqual(self.save({"users": {mac: user}}).status_code, 400)

    def test_last_successful_probe(self):
        mac = "000000000001"
        self.assertEqual(self.save({"users": {mac: "A"}}).status_code, 200)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with self.g["ThreadPoolExecutor"](1) as pool, patch.dict(self.g, utc_now=lambda: now), \
                patch("socket.create_connection") as connect:
            source = {"REMOTE_ADDR": "192.168.10.2"}
            event = "/status/dnd-on?mac=" + mac
            self.dashboard.get(event, environ_base=source)
            now += timedelta(hours=1)
            last_seen = now
            self.g["check_phones"](pool)
            connect.side_effect = TimeoutError
            for _ in range(2):
                now += timedelta(seconds=20)
                self.g["check_phones"](pool)
            now += timedelta(minutes=10)
            self.assertIsNone(self.dashboard.get("/api/phones").json["phones"][0]["last_reachable_at"])
            now += timedelta(seconds=1)
            self.g["check_phones"](pool)
            for client in (self.dashboard, self.readonly):
                phone = client.get("/api/phones").json["phones"][0]
                self.assertEqual(phone["last_reachable_at"], last_seen.isoformat())
            self.dashboard.get(event, environ_base=source)
            phone = self.dashboard.get("/api/phones").json["phones"][0]
            self.assertEqual(phone["status"], "dnd")
            self.assertIsNone(phone["last_reachable_at"])

    @contextmanager
    def https_phone(self):
        if not shutil.which("openssl"):
            self.skipTest("OpenSSL für lokales Testzertifikat erforderlich")

        class Phone(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                digest = self.headers.get("Authorization", "").startswith("Digest ")
                self.server.requests.append((self.path, digest))
                self.server.cookies.append(self.headers.get("Cookie"))
                if len(self.server.requests) == self.server.disconnect_at:
                    if self.server.before_disconnect:
                        self.server.before_disconnect()
                    self.close_connection = True
                    return
                if not digest or self.path == "/locked.htm" or self.server.reject:
                    if digest and self.server.reject:
                        self.server.reject -= 1
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Digest realm="phone", nonce="test", qop="auth"')
                    self.send_header("Set-Cookie", "session=phone; Path=/; Secure")
                elif self.server.redirect:
                    self.send_response(302)
                    self.send_header("Location", self.server.redirect)
                else:
                    self.send_response(200)
                self.end_headers()

        root = self.g["DATA_DIR"]
        cert, key = root / "test.pem", root / "test.key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=phone.invalid", "-keyout", key, "-out", cert],
                       capture_output=True, check=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        ip = "192.168.11.143"
        connect = socket.create_connection

        def local_connection(address, *args, **kwargs):
            self.assertEqual(address, (ip, 443))
            return connect(server.server_address, *args, **kwargs)

        with HTTPServer(("127.0.0.1", 0), Phone) as server:
            server.socket = context.wrap_socket(server.socket, server_side=True)
            server.requests = []
            server.cookies = []
            server.reject = 0
            server.redirect = None
            server.disconnect_at = None
            server.before_disconnect = None
            thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                with patch("socket.create_connection", local_connection), \
                        patch.dict(self.g, WEBHOOK_USER="test", WEBHOOK_PASSWORD="test"):
                    yield ip, server
            finally:
                server.shutdown()
                thread.join()

    def test_https_dnd_with_self_signed_phone(self):
        webhook = self.g["trigger_dnd_webhook"]
        with self.https_phone() as (ip, server):
            self.assertEqual(webhook(ip), (True, "ok", 200))
            self.assertEqual(server.requests, [("/command.htm?key=DND", False),
                                               ("/command.htm?key=DND", True)])
            self.assertEqual(server.cookies, [None, "session=phone"])
            for target in (f"http://{ip}/", "https://192.168.11.144/", "/command.htm?key=DND"):
                server.redirect = target
                self.assertEqual(webhook(ip), (False, "http_error:302", 302))
                self.assertIsNone(server.cookies[-2])

    def test_dnd_single_click_recovers_from_first_rejection(self):
        mac = "000000000001"
        path = f"/api/phones/{mac}/dnd"
        self.save({"users": {mac: {"name": "Büro", "allow_dnd": True}}})
        with self.https_phone() as (ip, server):
            self.dashboard.get(f"/status/heartbeat?mac={mac}", environ_base={"REMOTE_ADDR": ip})
            server.reject = 1
            self.assertEqual(self.dashboard.post(path).status_code, 200)
            self.assertEqual(self.dashboard.post(path).status_code, 429)
            self.assertEqual(server.requests, [("/command.htm?key=DND", False),
                                               ("/command.htm?key=DND", True)] * 2)
            self.assertEqual(server.cookies, [None] + ["session=phone"] * 3)

    def test_dnd_stops_after_second_rejection(self):
        with self.https_phone() as (ip, server):
            server.reject = 10
            ok, detail, status = self.g["trigger_dnd_webhook"](ip)
            self.assertFalse(ok)
            self.assertEqual(status, 401)
            self.assertIn("zweimal", detail)
            self.assertEqual(len(server.requests), 4)
            self.assertEqual(server.reject, 8)

    def test_dnd_never_replays_command_after_redirect(self):
        with self.https_phone() as (ip, server):
            server.redirect = "/locked.htm"
            ok, detail, status = self.g["trigger_dnd_webhook"](ip)
            self.assertFalse(ok)
            self.assertEqual(status, 401)
            self.assertIn("Weiterleitung", detail)
            self.assertEqual(server.requests.count(("/command.htm?key=DND", True)), 1)

    def test_dnd_action_before_https_disconnect_confirms_once(self):
        mac = "000000000001"
        self.save({"users": {mac: {"name": "Büro", "allow_dnd": True}}})
        with self.https_phone() as (ip, server):
            source = {"REMOTE_ADDR": ip}
            self.dashboard.get(f"/status/dnd-off?mac={mac}", environ_base=source)
            server.disconnect_at = 2
            server.before_disconnect = lambda: self.g["app"].test_client().get(
                f"/status/dnd-on?mac={mac}", environ_base=source)
            result = self.dashboard.post(f"/api/phones/{mac}/dnd")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json["confirmed_by"], "phone")
            self.assertIsNone(result.json["webhook_status"])
            self.assertEqual(self.admin.get("/api/status").json[mac], "dnd")
            self.assertEqual(self.dashboard.post(f"/api/phones/{mac}/dnd").status_code, 429)
            self.assertEqual(server.requests, [("/command.htm?key=DND", False),
                                               ("/command.htm?key=DND", True)])

    def test_dnd_poll_after_https_disconnect_confirms_change(self):
        mac = "000000000001"
        path = f"/api/phones/{mac}/dnd"
        self.save({"users": {mac: {"name": "Büro", "allow_dnd": True}}})
        waiting = Event()

        class Confirmation(Event):
            def wait(self, timeout=None):
                waiting.set()
                return super().wait(timeout)

        with self.https_phone() as (ip, server), patch.dict(self.g, Event=Confirmation), \
                self.g["ThreadPoolExecutor"](1) as pool:
            source = {"REMOTE_ADDR": ip}
            poll = f"/status/heartbeat?mac={mac}&calls=0&dnd="
            self.dashboard.get(poll + "on", environ_base=source)
            server.disconnect_at = 2
            result = pool.submit(self.g["app"].test_client().post, path)
            self.assertTrue(waiting.wait(2))
            self.assertEqual(self.dashboard.post(path).status_code, 429)
            self.dashboard.get(poll + "off", environ_base=source)
            response = result.result(timeout=3)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["confirmed_by"], "phone")
            self.assertEqual(self.admin.get("/api/status").json[mac], "free")
            self.assertEqual(len(server.requests), 2)

    def test_dnd_disconnect_without_matching_change_is_unconfirmed(self):
        mac = "000000000001"
        self.save({"users": {mac: {"name": "Büro", "allow_dnd": True}}})
        with self.https_phone() as (ip, server), patch.dict(self.g, DND_CONFIRM_SECONDS=0):
            source = {"REMOTE_ADDR": ip}
            self.dashboard.get(f"/status/dnd-off?mac={mac}", environ_base=source)

            def unrelated_reports():
                client = self.g["app"].test_client()
                client.get("/status/dnd-on?mac=000000000002", environ_base=source)
                client.get(f"/status/dnd-on?mac={mac}", environ_base={"REMOTE_ADDR": "10.0.0.9"})
                client.get(f"/status/heartbeat?mac={mac}", environ_base=source)
                client.get(f"/status/heartbeat?mac={mac}&dnd=off", environ_base=source)

            server.disconnect_at = 2
            server.before_disconnect = unrelated_reports
            response = self.dashboard.post(f"/api/phones/{mac}/dnd")
            self.assertEqual(response.status_code, 502)
            self.assertEqual(response.json["error"], "dnd unconfirmed")
            self.assertIn("ohne Antwort", response.json["detail"])
            self.assertIn("am Telefon prüfen", response.json["detail"])
            self.assertEqual(len(server.requests), 2)
            self.assertNotIn(mac, self.g["dnd_in_progress"])

    def test_first_dnd_snapshot_after_restart_does_not_confirm_a_toggle(self):
        mac = "000000000001"
        self.save({"users": {mac: {"name": "Büro", "allow_dnd": True}}})
        with self.https_phone() as (ip, server), patch.dict(self.g, DND_CONFIRM_SECONDS=0):
            source = {"REMOTE_ADDR": ip}
            self.dashboard.get(f"/status/dnd-off?mac={mac}", environ_base=source)
            self.g["awaiting_status"].add(mac)
            server.disconnect_at = 1
            server.before_disconnect = lambda: self.g["app"].test_client().get(
                f"/status/heartbeat?mac={mac}&dnd=on&calls=0", environ_base=source)
            result = self.dashboard.post(f"/api/phones/{mac}/dnd")
            self.assertEqual(result.status_code, 502)
            self.assertEqual(result.json["error"], "dnd unconfirmed")
            self.assertEqual(len(server.requests), 1)

    def test_slow_dnd_blocks_overlap_even_after_cooldown(self):
        mac = "000000000001"
        path = f"/api/phones/{mac}/dnd"
        self.save({"users": {mac: {"name": "Büro", "allow_dnd": True}}})
        self.dashboard.get(f"/status/heartbeat?mac={mac}", environ_base={"REMOTE_ADDR": "10.0.0.1"})
        started, finish = Event(), Event()
        now = self.g["utc_now"]()

        def slow_webhook(ip):
            started.set()
            finish.wait(3)
            return False, "timeout", None

        with patch.dict(self.g, trigger_dnd_webhook=slow_webhook, utc_now=lambda: now), \
                self.g["ThreadPoolExecutor"](1) as pool:
            first = pool.submit(self.g["app"].test_client().post, path)
            try:
                self.assertTrue(started.wait(2))
                now += timedelta(seconds=10)
                self.assertEqual(self.dashboard.post(path).status_code, 429)
            finally:
                finish.set()
            self.assertEqual(first.result().status_code, 502)
            self.g["trigger_dnd_webhook"] = lambda ip: (True, "ok", 200)
            self.assertEqual(self.dashboard.post(path).status_code, 200)

    def test_dnd_does_not_repeat_on_network_errors(self):
        for error in (TimeoutError, ConnectionResetError):
            with self.subTest(error=error), patch("socket.create_connection", side_effect=error) as connect:
                ok, _, _ = self.g["trigger_dnd_webhook"]("10.0.0.1")
                self.assertFalse(ok)
                connect.assert_called_once()

    def test_dnd_requires_direct_lan_address_and_never_retries_http(self):
        mac, ip = "000000000001", "192.168.11.143"
        self.save({"users": {mac: {"name": "Büro", "allow_dnd": True}}})
        path = f"/api/phones/{mac}/dnd"
        event = f"/status/heartbeat?mac={mac}"
        with patch("socket.create_connection", side_effect=ConnectionRefusedError) as connect:
            self.dashboard.get(event, headers={"X-Forwarded-For": ip})
            self.assertEqual(self.dashboard.post(path).status_code, 400)
            self.dashboard.get(event, environ_base={"REMOTE_ADDR": "203.0.113.5"})
            self.assertEqual(self.dashboard.post(path).status_code, 400)
            connect.assert_not_called()
            self.dashboard.get(event, environ_base={"REMOTE_ADDR": ip})
            response = self.dashboard.post(path)
            self.assertEqual(response.status_code, 502)
            self.assertIn("Port 443", response.json["detail"])
            self.assertEqual(connect.call_count, 1)
            self.assertEqual(connect.call_args.args[0], (ip, 443))

    def test_permissions_and_headings(self):
        mac = "000000000001"
        path = f"/api/phones/{mac}/dnd"
        self.dashboard.get("/status/disconnected?mac=" + mac,
                           environ_base={"REMOTE_ADDR": "192.168.1.5"})
        details = self.admin.get("/api/status?details=1").json[mac]
        self.assertEqual(details, {"ip": "192.168.1.5", "state": "free", "last_poll_at": None,
                                   "web_url": "https://192.168.1.5/"})
        config = self.admin.get("/api/config").json
        config["slots"] = [{"heading": "Büro"}, mac, {"heading": "Homeoffice"}, None]
        with patch.dict(self.g, trigger_dnd_webhook=lambda ip: (True, "ok", 200)):
            self.assertEqual(self.dashboard.post(path).status_code, 403)
            config["users"][mac]["allow_dnd"] = True
            self.assertEqual(self.save(config).status_code, 200)
            for client in (self.dashboard, self.readonly):
                data = client.get("/api/phones").json
                self.assertEqual(data["headings"], [{"position": 0, "heading": "Büro"},
                                                   {"position": 2, "heading": "Homeoffice"}])
                self.assertTrue(data["phones"][0]["allow_dnd"])
                self.assertEqual(data["phones"][0]["position"], 1)
            self.assertEqual(self.readonly.post(path).status_code, 403)
            self.assertEqual(self.dashboard.post(path).status_code, 200)
            config["users"][mac]["allow_dnd"] = False
            self.assertEqual(self.save(config).status_code, 200)
            self.assertEqual(self.dashboard.post(path).status_code, 403)
        config["users"][mac]["allow_dnd"] = "false"
        self.assertEqual(self.save(config).status_code, 400)
        config["users"][mac]["allow_dnd"] = False
        config["slots"] = [{"heading": " "}]
        self.assertEqual(self.save(config).status_code, 400)

    def test_offline_and_recovery(self):
        mac = "000000000001"
        event = "/status/dnd-on?mac=" + mac
        source = {"REMOTE_ADDR": "192.168.1.5"}
        self.dashboard.get(event, environ_base=source)
        config = {"users": {mac: {"name": "A", "allow_dnd": True}}}
        self.assertEqual(self.save(config).status_code, 200)
        def status():
            return self.dashboard.get("/api/phones").json["phones"][0]["status"]

        with self.g["ThreadPoolExecutor"](1) as pool, patch("socket.create_connection") as connect:
            connect.side_effect = TimeoutError
            self.g["check_phones"](pool)
            self.assertEqual(status(), "dnd")
            self.g["check_phones"](pool)
            self.assertEqual(status(), "offline")
            self.assertEqual(self.dashboard.post(f"/api/phones/{mac}/dnd").status_code, 503)
            connect.side_effect = None
            self.g["check_phones"](pool)
            self.assertEqual(status(), "dnd")
            connect.assert_called_with(("192.168.1.5", 443), timeout=2)
            self.dashboard.get(event, headers={"X-Forwarded-For": "10.1.2.3"})
            connect.reset_mock()
            self.g["check_phones"](pool)
            connect.assert_not_called()

    def test_layout(self):
        mac = "000000000001"
        self.dashboard.get("/status/dnd-on?mac=" + mac)
        self.assertEqual(self.admin.get("/api/status").json[mac], "dnd")
        self.assertEqual(self.dashboard.get("/api/phones").json["phones"], [])
        config = self.admin.get("/api/config").json
        config["slots"] = [None, mac, None]
        self.assertEqual(self.save(config).status_code, 200)
        self.dashboard.get("/status/connected?mac=000000000002")
        for client in (self.dashboard, self.readonly):
            result = client.get("/api/phones").json
            self.assertEqual(result["size"], 3)
            self.assertEqual([x["position"] for x in result["phones"]], [1])
        config["slots"].append(mac)
        self.assertEqual(self.save(config).status_code, 400)

    def test_legacy(self):
        users = {"000000000001": {"name": "A", "id": 101},
                 "000000000002": {"name": "B", "id": 1}}
        preview = self.admin.post("/api/config", json={"users": users})
        self.assertEqual(preview.json["slots"], list(reversed(users)))

    @patch("subprocess.run")
    def test_update(self, run):
        headers = {"X-DND-Update": "start"}
        for client in (self.dashboard, self.readonly):
            self.assertEqual(client.post("/api/update", headers=headers).status_code, 404)
        self.assertEqual(self.admin.post("/api/update", json={}).status_code, 403)
        self.assertEqual(self.admin.post("/api/update", headers=headers).status_code, 409)
        run.assert_not_called()
        with patch.dict(self.g, check_main=lambda: "available"):
            for _ in range(100):
                if self.admin.get("/api/update").json["check"] == "available":
                    break
                time.sleep(0.01)
            self.assertEqual(self.admin.post("/api/update", headers=headers).status_code, 202)
            self.assertEqual(self.admin.post("/api/update", headers=headers).status_code, 409)
        run.assert_called_once_with(
            ["systemctl", "start", "--no-block", "dnd-monitor-update.service"],
            timeout=5, check=True)

    def test_live_changes(self):
        first, second = "000000000001", "000000000002"
        users = {first: "A", second: "B"}
        for slots, expected in [([first, second], ["A", "B"]),
                                ([second, first], ["B", "A"]),
                                ([None, first], ["A"])]:
            self.assertEqual(self.save({"users": users, "slots": slots}).status_code, 200)
            for client in (self.dashboard, self.readonly):
                response = client.get("/api/phones")
                self.assertTrue(response.cache_control.no_store)
                self.assertEqual([x["display_name"] for x in response.json["phones"]], expected)

    def test_manual_check(self):
        with patch.dict(self.g, check_main=lambda: "current"):
            def wait_for_result():
                for _ in range(100):
                    status = self.admin.get("/api/update").json["check"]
                    if status != "checking":
                        return status
                    time.sleep(0.01)
                self.fail("Update-Prüfung nicht abgeschlossen")

            self.assertEqual(wait_for_result(), "current")
            self.g["check_main"] = lambda: "available"
            self.assertEqual(wait_for_result(), "current")
            response = self.admin.get("/api/update", headers={"X-DND-Update": "check"})
            self.assertEqual(response.json["check"], "checking")
            self.assertEqual(wait_for_result(), "available")
