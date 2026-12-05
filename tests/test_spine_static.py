import re
import unittest

from fastapi.testclient import TestClient

from tests.paper_fixture_server import app


class SpineStaticTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_html_entry_and_spa_fallback_are_revalidated(self):
        index = self.client.get("/spine")
        self.assertEqual(index.status_code, 200)
        self.assertIn("龙脊 · Cycle Spine", index.text)
        for path in ("/spine", "/spine/", "/spine/review/2026-10-29"):
            with self.subTest(path=path):
                response = self.client.get(path, follow_redirects=False)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.headers["Content-Type"].startswith("text/html"))
                self.assertEqual(response.headers["Cache-Control"], "no-cache")
                self.assertEqual(response.content, index.content)
        self.assertEqual(self.client.head("/spine").headers["Cache-Control"], "no-cache")

    def test_build_assets_have_long_cache_and_missing_asset_is_a_404(self):
        index = self.client.get("/spine")
        assets = re.findall(r'(?:src|href)="(/spine/assets/[^"]+)"', index.text)
        self.assertTrue(assets)
        for asset in assets:
            with self.subTest(asset=asset):
                response = self.client.get(asset)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["Cache-Control"], "public, max-age=31536000, immutable")
                cached = self.client.get(asset, headers={"If-None-Match": response.headers["ETag"]})
                self.assertEqual(cached.status_code, 304)
                self.assertEqual(cached.headers["Cache-Control"], response.headers["Cache-Control"])
        self.assertEqual(self.client.get("/spine/assets/missing.js").status_code, 404)

    def test_api_and_us_site_keep_their_routes(self):
        cockpit = self.client.get("/api/cn/cockpit")
        self.assertEqual(cockpit.json()["schema"], "cn-cockpit-v1")
        self.assertEqual(cockpit.headers["Cache-Control"], "no-store")
        self.assertEqual(self.client.get("/api/unknown").status_code, 404)
        us = self.client.get("/")
        self.assertIn('href="/spine"', us.text)
        self.assertNotIn('id="cn-cockpit"', us.text)
