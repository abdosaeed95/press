# Copyright (c) 2026, Frappe and contributors
# See license.txt

"""Check the final bench and Console asset trees before Docker exports the image."""

import json
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

DASHBOARDS = {"fodista", "kds", "qr_menu", "smart_shelf", "linkly", "cx"}


def check_file(root, source, url):
	if not isinstance(url, str) or not url.startswith("/assets/"):
		sys.exit(f"{source}: invalid asset URL {url!r}")
	path = url[len("/assets/") :]
	if path.startswith("/") or ".." in Path(path).parts:
		sys.exit(f"{source}: invalid asset path {url}")
	target = root / path
	if not target.is_file() or not target.stat().st_size:
		sys.exit(f"{source}: missing or empty asset {target}")


class DashboardParser(HTMLParser):
	def __init__(self, root, page):
		super().__init__()
		self.root = root
		self.page = page
		self.base = "/assets/" + page.relative_to(root).as_posix()

	def handle_starttag(self, tag, attrs):
		for name, value in attrs:
			if not value or name not in {"src", "href"} or tag == "a":
				continue
			url = urljoin(self.base, value)
			if url.startswith("/assets/"):
				check_file(self.root, self.page, unquote(urlsplit(url).path))


def check_manifests(root):
	for name in ("assets.json", "assets-rtl.json"):
		manifest = root / name
		try:
			entries = json.loads(manifest.read_text(encoding="utf-8"))
		except json.JSONDecodeError as error:
			sys.exit(f"Invalid asset manifest {manifest}: {error}")
		if not isinstance(entries, dict) or (name == "assets.json" and not entries):
			sys.exit(f"Invalid asset manifest: {manifest}")
		for url in entries.values():
			check_file(root, manifest, url)


def validate(root):
	# Follow app public directories too. find exits nonzero on traversal errors and loops.
	broken = subprocess.check_output(["find", "-L", root, "-type", "l", "-print", "-quit"], text=True)
	if broken:
		sys.exit(f"Broken asset symlink: {broken.strip()}")

	check_manifests(root)
	for app in Path("sites/apps.txt").read_text().splitlines():
		if (Path("apps") / app / app / "public").is_dir() and not (root / app).is_dir():
			sys.exit(f"Missing public assets: {root / app}")
		dashboard = root / app / "dashboard"
		if app in DASHBOARDS:
			check_file(root, app, f"/assets/{app}/dashboard/index.html")
		for page in dashboard.rglob("*.html"):
			parser = DashboardParser(root, page)
			parser.feed(page.read_text(encoding="utf-8"))
			parser.close()

	print(f"Validated prebuilt assets in {root}")


if __name__ == "__main__":
	for directory in sys.argv[1:]:
		validate(Path(directory))
