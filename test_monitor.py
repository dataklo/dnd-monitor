import os
import secrets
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
        password = secrets.token_urlsafe()
        with patch.dict(os.environ, UPDATE_PASSWORD=password):
            for client in (self.dashboard, self.readonly):
                self.assertEqual(client.post("/api/update", json={}).status_code, 404)
            self.assertEqual(self.admin.post("/api/update", json={}).status_code, 403)
            run.assert_not_called()
            response = self.admin.post("/api/update", json={"password": password})
            self.assertEqual(response.status_code, 202)
            run.assert_called_once_with(
                ["systemctl", "start", "--no-block", "dnd-monitor-update.service"],
                timeout=5, check=True)
