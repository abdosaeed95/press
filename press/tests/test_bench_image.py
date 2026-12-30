# Copyright (c) 2026, Frappe and contributors
# See license.txt

import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader

DOCKER = Path(__file__).resolve().parents[1] / "docker"
TEMPLATES = Environment(loader=FileSystemLoader(DOCKER.parents[1]))


def render(template="Dockerfile", optimized=True, code_server=False):
	doc = SimpleNamespace(
		apps=[
			SimpleNamespace(app=name, use_cached=name == "hrms", hash="cached")
			for name in ("frappe", "fodista", "hrms", "kds", "other")
		],
		apply_new_build=optimized,
		is_code_server_enabled=code_server,
		get_dependency_version=lambda name, *args: f"{name.upper()}_VERSION=1" if args else "0.12.6",
	)
	return TEMPLATES.get_template(f"press/docker/{template}").render(doc=doc)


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

	def test_hrms_builds_desk_without_installing_or_building_the_dashboards(self):
		bench = """
			source=$1
			bench() {
				case "$*" in
					"get-app $source --skip-assets") test "$YARN_IGNORE_SCRIPTS" = true && echo changed > apps/hrms/yarn.lock ;;
					"build --app hrms") test ! -e apps/hrms/package.json && touch desk ;;
					*) return 1 ;;
				esac
			}
		"""
		for template, source in (
			("Dockerfile", "file:///home/frappe/context/apps/hrms"),
			("Dockerfile_Bench_5_2_1", "/home/frappe/context/apps/hrms"),
		):
			with self.subTest(template=template), TemporaryDirectory() as tmp:
				image = render(template)
				self.assertEqual(image.count("YARN_IGNORE_SCRIPTS=true"), 1)
				command = image.split("target=/home/frappe/context/apps/hrms", 1)[1]
				command = command.split("`#stage-apps-hrms`", 1)[0]
				package = Path(tmp) / "apps/hrms/package.json"
				package.parent.mkdir(parents=True)
				manifest = '{"scripts":{"build":"yarn build-pwa && yarn build-roster"}}'
				package.write_text(manifest)
				lockfile = package.with_name("yarn.lock")
				lockfile.write_text("original")
				subprocess.run(["git", "init", "-q"], cwd=package.parent, check=True)
				subprocess.run(["git", "add", "package.json", "yarn.lock"], cwd=package.parent, check=True)
				subprocess.run(["sh", "-ec", bench + command, "sh", source], cwd=tmp, check=True)
				self.assertTrue((Path(tmp) / "desk").exists())
				self.assertEqual(package.read_text(), manifest)
				self.assertEqual(lockfile.read_text(), "original")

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
