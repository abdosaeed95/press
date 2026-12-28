# Copyright (c) 2026, Frappe and contributors
# See license.txt

import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from jinja2 import Template

DOCKER = Path(__file__).resolve().parents[1] / "docker"


def render(template="Dockerfile", optimized=True, code_server=False):
	doc = SimpleNamespace(
		apps=[SimpleNamespace(app=name) for name in ("frappe", "fodista", "kds", "other")],
		apply_new_build=optimized,
		is_code_server_enabled=code_server,
		get_dependency_version=lambda name, *args: f"{name.upper()}_VERSION=1" if args else "0.12.6",
	)
	return Template((DOCKER / template).read_text()).render(doc=doc)


class TestBenchImage(unittest.TestCase):
	def test_legacy_code_server_settings_cannot_change_images(self):
		for template in ("Dockerfile", "Dockerfile_Bench_5_2_1", "config/supervisor.conf"):
			for optimized in (True, False):
				with self.subTest(template=template, optimized=optimized):
					rendered = render(template, optimized, code_server=True)
					self.assertEqual(rendered, render(template, optimized, code_server=False))
					self.assertNotIn("code-server", rendered)
					self.assertNotIn("8088", rendered)

	def test_one_supervised_image_with_prebuilt_assets(self):
		for template in ("Dockerfile", "Dockerfile_Bench_5_2_1"):
			for optimized in (True, False):
				for code_server in (True, False):
					image = render(template, optimized, code_server)
					self.assertEqual(image.count("FROM "), 1)
					self.assertIn('CMD ["supervisord"]', image)
					self.assertIn("cp -a sites/assets /home/frappe/runtime/sites-assets", image)
					self.assertTrue(
						image.rstrip().endswith(
							"env/bin/python /tmp/validate_assets.py sites/assets /home/frappe/runtime/sites-assets"
						)
					)
					if template == "Dockerfile":
						self.assertIn(
							"target=/home/frappe/frappe-bench/apps/fodista/dashboard/node_modules", image
						)

	def test_static_export_cleanup_is_in_the_install_layer(self):
		image = render()
		command = image.split("bench get-app file:///home/frappe/context/apps/kds", 1)[1].split(
			"`#stage-apps-kds`", 1
		)[0]
		self.assertNotIn("RUN ", command)
		self.assertNotIn("rm -rf apps/other", image)
		with TemporaryDirectory() as tmp:
			root = Path(tmp) / "apps/kds"
			modules = root / "dashboard/node_modules"
			cache = root / "dashboard/.next"
			export = root / "kds/public/dashboard/_next/static"
			modules.mkdir(parents=True)
			cache.mkdir()
			shell = "true " + " ".join(command.replace("\\", "").split())
			subprocess.run(["sh", "-ec", shell], cwd=tmp, check=True)
			self.assertTrue(modules.exists())
			export.mkdir(parents=True)
			subprocess.run(["sh", "-ec", shell], cwd=tmp, check=True)
			self.assertTrue(export.exists())
			self.assertFalse(modules.exists())
			self.assertFalse(cache.exists())


class TestAssetValidation(unittest.TestCase):
	def setUp(self):
		tmp = TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.bench = Path(tmp.name)
		self.assets = self.bench / "sites/assets"
		self.assets.mkdir(parents=True)
		(self.bench / "sites/apps.txt").write_text("kds\nbackend")
		self.public = self.bench / "apps/kds/kds/public"
		self.dashboard = self.public / "dashboard"
		self.dashboard.mkdir(parents=True)
		(self.assets / "kds").symlink_to(self.public)
		(self.assets / "assets.json").write_text('{"desk.js":"/assets/kds/desk.js"}')
		(self.assets / "assets-rtl.json").write_text("{}")
		(self.public / "desk.js").write_text("script")
		(self.dashboard / "index.html").write_text('<script src="./app.js?v=1"></script>')
		(self.dashboard / "app.js").write_text("script")

	def check_build(self, error=None):
		result = subprocess.run(
			[sys.executable, DOCKER / "validate_assets.py", self.assets],
			cwd=self.bench,
			capture_output=True,
			text=True,
		)
		if error:
			self.assertNotEqual(result.returncode, 0)
			self.assertIn(error, result.stderr)
		else:
			self.assertEqual(result.returncode, 0, result.stderr)

	def test_valid_public_link_and_backend_only_app(self):
		self.check_build()

	def test_nested_dangling_link(self):
		(self.public / "icon").symlink_to("missing.svg")
		self.check_build("Broken asset symlink")

	def test_missing_dashboard_chunk_and_entry(self):
		(self.dashboard / "app.js").unlink()
		self.check_build("dashboard/app.js")
		(self.dashboard / "index.html").unlink()
		self.check_build("dashboard/index.html")

	def test_empty_bundle_and_missing_rtl_asset(self):
		(self.assets / "assets-rtl.json").write_text('{"rtl.css":"/assets/kds/rtl.css"}')
		self.check_build("kds/rtl.css")
		(self.public / "desk.js").write_text("")
		self.check_build("kds/desk.js")

	def test_invalid_manifests(self):
		for content in ("{}", "[]", "broken", '{"desk.js":"/assets/../apps.txt"}'):
			with self.subTest(content=content):
				(self.assets / "assets.json").write_text(content)
				self.check_build("assets.json")

	def test_link_that_breaks_when_packaged(self):
		(self.assets / "relative").symlink_to("../apps.txt")
		self.check_build()
		packaged = self.bench / "runtime/sites-assets"
		packaged.parent.mkdir()
		self.assets.rename(packaged)
		self.assets = packaged
		self.check_build("Broken asset symlink")
