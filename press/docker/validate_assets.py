# Copyright (c) 2026, Frappe and contributors
# See license.txt

"""Check the final bench and Console asset trees before Docker exports the image."""

import json
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

# These entry points are mandatory even if the entire export is missing.
REQUIRED_DASHBOARDS = {"fodista", "kds", "qr_menu", "smart_shelf", "linkly", "cx"}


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


def has_bundle(directory):
	return not directory.is_symlink() and any(
		chunk.is_file() and not chunk.is_symlink() and chunk.stat().st_size
		for chunk in directory.rglob("*.js")
	)


def static_build_dirs(project, output, app_name):
	"""Only a completed static export can run without its frontend build tools."""
	modules = project / "node_modules"
	next_dir = project / ".next"
	detail = next_dir / "export-detail.json"
	if next_dir.exists():
		if next_dir.is_symlink() or (next_dir / "standalone").exists() or not detail.is_file():
			return ()
		if has_bundle(output / "_next/static") and json.loads(detail.read_text()).get("success") is True:
			return next_dir, modules
		return ()

	scripts = json.loads((project / "package.json").read_text()).get("scripts", {})
	build = scripts.get("build", "")
	if (
		"vite build" in build
		and f"/assets/{app_name}/{output.name}/" in build
		and "--ssr" not in build
		and not {"start", "serve:ssr", "build:ssr"}.intersection(scripts)
		and has_bundle(output / "assets")
	):
		return (modules,)
	return ()


def prune_static(app):
	"""Remove nested build tools in the get-app layer. Keep app-level runtime dependencies."""
	public = app / app.name / "public"
	if not public.is_dir() or public.resolve() != public.absolute():
		return

	for output in public.iterdir():
		project = app / output.name
		entry = output / "index.html"
		if (
			project.is_symlink()
			or output.is_symlink()
			or not entry.is_file()
			or not (project / "package.json").is_file()
		):
			continue
		for path in static_build_dirs(project, output, app.name):
			if not entry.stat().st_size:
				sys.exit(f"Empty static export: {entry}")
			if path.is_dir() and not path.is_symlink():
				shutil.rmtree(path)
				print(f"Removed build directory {path}")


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
		if app in REQUIRED_DASHBOARDS or (dashboard / "_next/static").is_dir():
			check_file(root, app, f"/assets/{app}/dashboard/index.html")
		pages = list(dashboard.rglob("*.html"))
		for entry in (root / app).glob("*/index.html"):
			if entry.parent != dashboard and (
				has_bundle(entry.parent / "assets") or has_bundle(entry.parent / "_next/static")
			):
				pages.append(entry)
		for page in pages:
			parser = DashboardParser(root, page)
			parser.feed(page.read_text(encoding="utf-8"))
			parser.close()

	print(f"Validated prebuilt assets in {root}")


if __name__ == "__main__":
	if sys.argv[1:2] == ["--prune-static"]:
		prune_static(Path(sys.argv[2]))
	else:
		for directory in sys.argv[1:]:
			validate(Path(directory))
