# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Self photo: every employee's photo shows their own face.

With HR Settings "Self photo required in the app" ticked, the employee app
opens only after the employee takes or uploads a photo of their face, and a
phone punch is refused until that photo is in. The one-face check runs in the
app (public/face/face_check.js, loaded from face_check_url()); the server
stores the photo and keeps the
Employee flag `self_photo_checked`:

  * set when the employee's first photo comes in through the app, when the app
    finds one face in the photo already on file, when HR approves a profile
    change request with a new photo, and at onboarding when HR ticked the
    photo as clear;
  * cleared whenever the photo is changed any other way, so the app asks the
    employee again.

After the first photo the employee cannot replace it alone: a new photo goes
in as a profile change request and HR approves it.
"""

import base64
import hashlib
import io
import os

import frappe
from frappe import _
from frappe.utils import cint

FIELD = "self_photo_checked"
MAX_PHOTO_BYTES = 5 * 1024 * 1024

# The one-face check and the files it loads (public/face). Browsers load it from
# face_check_url(): /assets is cached for a year (immutable on Frappe Cloud), so
# the URL carries a hash of these files and changes whenever one of them does.
FACE_URL = "/assets/indian_hrms_compliance/face/face_check.js"
FACE_FILES = (
	"face_check.js",
	"vision_bundle.js",
	"vision_wasm_internal.js",
	"vision_wasm_internal.wasm",
	"blaze_face_short_range.tflite",
)
_face_versions: dict = {}


def face_check_version() -> str:
	"""A short hash of the face check files. It is worked out again only when a
	file's size or time on disk changes."""
	folder = frappe.get_app_path("indian_hrms_compliance", "public", "face")
	stamp = []
	for name in FACE_FILES:
		try:
			info = os.stat(os.path.join(folder, name))
		except OSError:
			continue
		stamp.append((name, info.st_size, info.st_mtime_ns))
	stamp = tuple(stamp)
	if stamp not in _face_versions:
		digest = hashlib.md5(usedforsecurity=False)
		for name, _size, _mtime in stamp:
			digest.update(name.encode())
			with open(os.path.join(folder, name), "rb") as f:
				for chunk in iter(lambda: f.read(1 << 20), b""):
					digest.update(chunk)
		_face_versions.clear()
		_face_versions[stamp] = digest.hexdigest()[:12]
	return _face_versions[stamp]


def face_check_url() -> str:
	return f"{FACE_URL}?v={face_check_version()}"


@frappe.whitelist(allow_guest=True, methods=["GET"])
def get_face_check_url() -> str:
	"""Where a browser loads the one-face check from: the employee app, the desk
	onboarding form (walk-ins) and the candidate's onboarding form."""
	return face_check_url()


def required() -> bool:
	if not frappe.get_meta("HR Settings").has_field("self_photo_required"):
		return False
	return bool(cint(frappe.db.get_single_value("HR Settings", "self_photo_required")))


def _tracked() -> bool:
	return frappe.get_meta("Employee").has_field(FIELD)


def has_checked_photo(employee: str) -> bool:
	if not _tracked():
		return True
	row = frappe.db.get_value("Employee", employee, ["image", FIELD], as_dict=True)
	return bool(row and row.image and cint(row.get(FIELD)))


def _my_employees() -> list[str]:
	return frappe.get_all(
		"Employee", filters={"user_id": frappe.session.user, "status": "Active"}, pluck="name"
	)


def _active_employee() -> str | None:
	from indian_hrms_compliance.api import get_active_employee_name

	return get_active_employee_name()


@frappe.whitelist()
def get_self_photo_state() -> dict:
	"""What the app needs to decide whether to show the self photo popup."""
	employee = _active_employee()
	if not employee:
		return {"required": False, "needed": False}
	image = frappe.db.get_value("Employee", employee, "image")
	checked = has_checked_photo(employee)
	is_required = required()
	return {
		"required": is_required,
		"employee": employee,
		"image": image,
		"checked": checked,
		"needed": is_required and not checked,
	}


def _decode_photo(content: str) -> bytes:
	if not content:
		frappe.throw(_("No photo was received."))
	if "," in content[:100]:
		content = content.split(",", 1)[1]  # a data: URL
	try:
		data = base64.b64decode(content, validate=True)
	except Exception:
		frappe.throw(_("The photo could not be read. Take it again."))
	if len(data) > MAX_PHOTO_BYTES:
		frappe.throw(_("The photo is too large. Take it again."))
	from PIL import Image

	try:
		Image.open(io.BytesIO(data)).verify()
	except Exception:
		frappe.throw(_("This file is not a photo. Take the photo again."))
	return data


def _save_photo_file(data: bytes, employee: str) -> str:
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": f"self-photo-{employee}.jpg",
			"attached_to_doctype": "Employee",
			"attached_to_name": employee,
			"attached_to_field": "image",
			"is_private": 1,
			"content": data,
		}
	)
	file_doc.insert(ignore_permissions=True)
	return file_doc.file_url


def _use_photo(employee: str, file_url: str, note: str):
	frappe.db.set_value("Employee", employee, {"image": file_url, FIELD: 1})
	frappe.get_doc("Employee", employee).add_comment("Info", note)


@frappe.whitelist(methods=["POST"])
def save_self_photo(content: str) -> dict:
	"""The employee's first self photo, checked for one face by the app. It is
	used at once on each of the person's active employee records that has no
	checked photo yet. A later change goes through HR (profile change request)."""
	employees = _my_employees()
	if not employees:
		frappe.throw(_("Your login is not linked to an active employee."), frappe.PermissionError)
	pending = [e for e in employees if not has_checked_photo(e)]
	if not pending:
		frappe.throw(
			_(
				"Your photo is already in. To change it, ask for a profile update with the new photo; HR approves it."
			),
			title=_("Photo Already In"),
		)
	data = _decode_photo(content)
	file_url = _save_photo_file(data, pending[0])
	for employee in pending:
		if employee != pending[0]:
			_save_photo_file(data, employee)
		_use_photo(employee, file_url, _("Self photo taken in the app."))
	frappe.db.set_value("User", frappe.session.user, "user_image", file_url)
	return {"image": file_url}


@frappe.whitelist(methods=["POST"])
def accept_current_photo() -> dict:
	"""The app found one face in the photo already on file: count it as the
	self photo, so the employee is not asked for a new one."""
	accepted = []
	for employee in _my_employees():
		if has_checked_photo(employee):
			continue
		if frappe.db.get_value("Employee", employee, "image"):
			frappe.db.set_value("Employee", employee, FIELD, 1)
			accepted.append(employee)
	return {"accepted": accepted}


@frappe.whitelist(methods=["POST"])
def upload_photo_for_change(content: str) -> dict:
	"""A new photo for a profile change request. It is stored with the
	employee's files and becomes the photo only when HR approves the request."""
	employee = _active_employee()
	if not employee:
		frappe.throw(_("Your login is not linked to an active employee."), frappe.PermissionError)
	return {"file_url": _save_photo_file(_decode_photo(content), employee)}


def validate_change_photo(employee: str, file_url: str):
	"""A photo asked for in a profile change request must be one uploaded for
	that employee (upload_photo_for_change), not any file on the site."""
	if not frappe.db.exists(
		"File", {"file_url": file_url, "attached_to_doctype": "Employee", "attached_to_name": employee}
	):
		frappe.throw(_("Take the new photo in the app: the photo was not found with your files."))


def reset_on_image_change(doc, method=None):
	"""Employee validate hook: a photo changed any way other than the self photo
	flows above is not known to show the employee's face, so the flag is
	cleared and the app asks the employee for a new photo."""
	if not doc.meta.has_field(FIELD) or frappe.flags.get("self_photo_ok"):
		return
	if doc.is_new():
		doc.set(FIELD, 0)
	elif doc.has_value_changed("image"):
		doc.set(FIELD, 0)
