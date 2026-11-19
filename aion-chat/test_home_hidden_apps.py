import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import settings


class HomeHiddenAppsTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(settings.router)
        self.client = TestClient(app)
        self.data = {"home_layout": {"version": 2, "positions": {"album": 9}}}
        self.mock_save = self.enterContext(patch.object(settings, "save_settings"))
        self.enterContext(patch.object(settings, "SETTINGS", self.data))
        self.url = "/api/home/hidden-apps"

    def test_multiple_devices_update_individual_items_without_overwriting_order(self):
        self.assertEqual(self.client.get(self.url).json(), {"hidden": []})
        for app_id in ("album", "repair"):
            self.assertEqual(self.client.put(self.url, json={"app_id": app_id, "hidden": True}).status_code, 200)
        self.assertEqual(self.client.get(self.url).json(), {"hidden": ["album", "repair"]})
        self.assertEqual(self.client.put(self.url, json={"app_id": "album", "hidden": False}).json(), {"hidden": ["repair"]})
        self.assertEqual(self.client.get("/api/home/layout").json()["positions"], {"album": 9})
        self.mock_save.assert_called()

    def test_migration_only_imports_untouched_ids(self):
        self.client.put(self.url, json={"app_id": "album", "hidden": False})
        payload = {"hidden": ["album", "camera"]}
        self.assertEqual(self.client.post(self.url + "/migrate", json=payload).json(), {"hidden": ["camera"]})
        self.client.put(self.url, json={"app_id": "camera", "hidden": False})
        self.assertEqual(self.client.post(self.url + "/migrate", json=payload).json(), {"hidden": []})

    def test_invalid_update_does_not_write(self):
        self.assertEqual(self.client.put(self.url, json={"app_id": "album", "hidden": "false"}).status_code, 422)
        self.assertEqual(self.client.post(self.url + "/migrate", json={"hidden": ["album", "../bad"]}).status_code, 400)
        self.assertEqual(self.client.get(self.url).json(), {"hidden": []})
        self.mock_save.assert_not_called()
