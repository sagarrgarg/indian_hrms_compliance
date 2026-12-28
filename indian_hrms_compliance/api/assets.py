"""The employee's asset requests in the app (Asset Request, Frappe HR v16): ask for an asset,
or hand back one they hold. HR approves or rejects the request on the desk, and the asset
manager moves the asset with an Asset Movement made from the approved request.

An employee may not read Assets or Asset Categories, so the choices come from here."""

import frappe
from frappe import _

from indian_hrms_compliance.api import get_current_employee, my_records


@frappe.whitelist()
def get_my_asset_requests() -> dict:
	employee = get_current_employee()
	return {
		"requests": frappe.get_all(
			"Asset Request",
			filters={"employee": employee},
			fields=[
				"name",
				"request_type",
				"status",
				"docstatus",
				"asset_category",
				"asset",
				"asset_name",
				"required_by",
				"reason",
				"rejection_reason",
				"creation",
			],
			order_by="creation desc",
			limit=50,
		),
		"held": frappe.get_all(
			"Asset",
			filters={"custodian": employee, "docstatus": 1},
			fields=["name", "asset_name", "asset_category"],
			order_by="asset_name",
		),
		"categories": frappe.get_all("Asset Category", pluck="name", order_by="name"),
	}


@frappe.whitelist(methods=["POST"])
def raise_asset_request(
	request_type: str,
	asset_category: str | None = None,
	asset: str | None = None,
	required_by: str | None = None,
	reason: str | None = None,
) -> str:
	if request_type not in ("Issue", "Return"):
		frappe.throw(_("Ask for an asset, or return one"))
	if request_type == "Issue" and not asset_category:
		frappe.throw(_("Choose the kind of asset you need"))
	if request_type == "Return" and not asset:
		frappe.throw(_("Choose the asset you are returning"))
	employee = get_current_employee()
	doc = frappe.get_doc(
		{
			"doctype": "Asset Request",
			"request_type": request_type,
			"employee": employee,
			"company": frappe.db.get_value("Employee", employee, "company"),
			"asset_category": asset_category if request_type == "Issue" else None,
			"asset": asset if request_type == "Return" else None,
			"asset_name": frappe.db.get_value("Asset", asset, "asset_name") if request_type == "Return" else None,
			"required_by": required_by if request_type == "Issue" else None,
			"reason": (reason or "").strip() or None,
		}
	)
	# the Employee role may create its own requests (user permissions keep it to its own record)
	doc.insert()
	return doc.name


@frappe.whitelist(methods=["POST"])
def withdraw_asset_request(name: str) -> None:
	"""Withdraw an open request. Frappe v16 keeps it as Cancelled; v15 has no discard, so the
	draft is deleted there."""
	doc = frappe.get_doc("Asset Request", name)
	if doc.employee not in my_records():
		frappe.throw(_("Not your request"), frappe.PermissionError)
	if doc.docstatus != 0 or doc.status != "Open":
		frappe.throw(_("HR has decided this request already"))
	if hasattr(doc, "discard"):
		doc.flags.ignore_permissions = True
		doc.discard()
	else:
		frappe.delete_doc("Asset Request", name, ignore_permissions=True)
