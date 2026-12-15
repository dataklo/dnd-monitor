import time
import shutil
import tempfile
import unittest
from pathlib import Path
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
