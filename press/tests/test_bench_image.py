# Copyright (c) 2026, Frappe and contributors
# See license.txt

import subprocess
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
	def test_one_supervised_image_with_prebuilt_assets(self):
		for template in ("Dockerfile", "Dockerfile_Bench_5_2_1"):
			for optimized in (True, False):
				for code_server in (True, False):
					image = render(template, optimized, code_server)
					self.assertEqual(image.count("FROM "), 1)
					self.assertIn('CMD ["supervisord"]', image)
					self.assertIn("cp -a sites/assets /home/frappe/runtime/sites-assets", image)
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
