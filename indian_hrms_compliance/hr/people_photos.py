"""Small photos of people, for the org chart and the app's My Team screen.

An employee's photo is a private file, so a manager who may not open another employee's record
would see a broken image. The chart therefore shows photos through here: a small square
thumbnail, served to whoever may see that person.

Who sees whom (the same rule for the photo and the contact details):
- HR sees everyone;
- anyone else sees themselves, the managers above them, the people who share their manager, and
  everyone below them by the reports-to lines.

A thumbnail is made once per photo and kept in the cache. Its address carries the photo's
version, so the browser keeps it until the photo changes.
"""

import hashlib
import io
from urllib.parse import quote

import frappe
from frappe import _

from indian_hrms_compliance.hr.doctype.job_requisition.job_requisition import is_hr, own_employees

SIZE = 160  # pixels a side: twice the largest avatar the pages draw, so it stays sharp on phones
MAX_BYTES = 25 * 1024 * 1024  # a larger file is not a photo of a person
# a picture with more pixels would take the worker's memory to decode; a JPEG decodes at an
# eighth of its size (draft), so only Pillow's own bomb limit applies to it
MAX_PIXELS = 40_000_000
KEEP = 30 * 24 * 3600  # seconds a thumbnail stays in the cache
# seconds the browser keeps one: short, so someone who leaves a circle drops out of it soon
BROWSER_KEEP = 24 * 3600
METHOD = "indian_hrms_compliance.hr.people_photos.get_photo"


def circle(user: str | None = None) -> set | None:
	"""The active employees whose photo and contact details the user may see; None: everyone."""
	user = user or frappe.session.user
	if is_hr(user):
		return None
	mine = own_employees(user)
	if not mine:
		return set()
	boss, kids = {}, {}
	for row in frappe.get_all("Employee", filters={"status": "Active"}, fields=["name", "reports_to"]):
		boss[row.name] = row.reports_to
		if row.reports_to:
			kids.setdefault(row.reports_to, []).append(row.name)
	out = set()
	for me in mine:
		todo = [me]  # myself and everyone below me
		while todo:
			current = todo.pop()
			if current not in out:
				out.add(current)
				todo.extend(kids.get(current, []))
		manager = boss.get(me)
		if manager:
			out.update(kids.get(manager, []))  # the people who share my manager
		seen = set()
		while manager in boss and manager not in seen:  # the managers above me
			seen.add(manager)
			out.add(manager)
			manager = boss[manager]
	return out


def may_see(employee: str, allowed: set | None) -> bool:
	return allowed is None or employee in allowed


def _local(url) -> bool:
	return bool(url) and (url.startswith("/files/") or url.startswith("/private/files/"))


def versions(images: dict) -> dict:
	"""{employee: version} for the given {employee: image address}. Only a photo Frappe holds as
	a File has one; the version changes whenever the photo's content does."""
	urls = {url for url in images.values() if _local(url)}
	if not urls:
		return {}
	known = {}
	for row in frappe.get_all(
		"File",
		filters={"file_url": ("in", sorted(urls)), "is_folder": 0},
		fields=["file_url", "content_hash", "modified"],
		order_by="modified desc",
	):
		known.setdefault(row.file_url, row.content_hash or str(row.modified))
	return {
		employee: hashlib.md5(f"{url}|{known[url]}".encode()).hexdigest()[:12]
		for employee, url in images.items()
		if url in known
	}


def photo_urls(images: dict, allowed: set | None) -> dict:
	"""{employee: thumbnail address} for those of the given {employee: image address} whose
	photo may be shown (allowed: as circle() gives it)."""
	shown = {e: url for e, url in images.items() if url and may_see(e, allowed)}
	return {
		e: f"/api/method/{METHOD}?employee={quote(e)}&v={v}"
		for e, v in versions(shown).items()
		if frappe.cache.get_value(_key(v)) != b""  # tried before, and not a picture
	}


@frappe.whitelist(methods=["GET"])
def get_photo(employee: str, v: str | None = None):
	"""One person's thumbnail, as a JPEG."""
	if not may_see(employee, circle()):
		frappe.throw(_("You cannot see this person's photo."), frappe.PermissionError)
	image = frappe.db.get_value("Employee", employee, "image")
	version = versions({employee: image}).get(employee) if image else None
	data = _thumbnail(image, version) if version else None
	if not data:
		raise frappe.DoesNotExistError(_("No photo"))
	frappe.local.response.update(
		{
			"type": "download",
			"filename": "photo.jpg",
			"filecontent": data,
			"content_type": "image/jpeg",
			"display_content_as": "inline",
		}
	)
	# the address names the version: a matching one may stay in the browser until it changes
	keep = f"private, max-age={BROWSER_KEEP}, immutable" if v == version else "private, max-age=300"
	frappe.local.response_headers.set("Cache-Control", keep)


def _key(version: str) -> str:
	return f"ihc_photo_thumb:{version}"


def _thumbnail(url: str, version: str) -> bytes | None:
	data = frappe.cache.get_value(_key(version))
	if data is None:
		data = _make_thumbnail(url)
		if data is not None:  # a file that could not be read now is tried again next time
			frappe.cache.set_value(_key(version), data, expires_in_sec=KEEP)
	return data or None


def _make_thumbnail(url: str) -> bytes | None:
	"""The thumbnail; b"" when the file is not a usable picture (remembered), None when it could
	not be read just now (not remembered)."""
	from PIL import Image, ImageOps

	name = frappe.db.get_value("File", {"file_url": url, "is_folder": 0}, "name")
	if not name:
		return None
	file = frappe.get_doc("File", name)
	if (file.file_size or 0) > MAX_BYTES:
		return b""
	try:
		content = file.get_content()
	except (OSError, frappe.ValidationError):
		return None
	if not isinstance(content, bytes):
		return b""
	try:
		with Image.open(io.BytesIO(content)) as img:
			if img.format != "JPEG" and img.width * img.height > MAX_PIXELS:
				return b""
			img.draft("RGB", (SIZE * 2, SIZE * 2))  # a big JPEG decodes at a fraction of its size
			small = ImageOps.exif_transpose(img).convert("RGB")
			# a portrait's face sits above the middle
			small = ImageOps.fit(small, (SIZE, SIZE), Image.Resampling.LANCZOS, centering=(0.5, 0.4))
			out = io.BytesIO()
			small.save(out, "JPEG", quality=82, optimize=True, progressive=True)
			return out.getvalue()
	except (OSError, ValueError, Image.DecompressionBombError):
		return b""
