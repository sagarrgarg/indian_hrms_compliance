"""The statutory returns (PF ECR, ESI, Professional Tax, LWF, Form 24Q) as records.

A return is made for one company and period. Its figures come from payroll and its status
moves only by its own actions: Generate, Mark as Filed and Reopen. Once filed, it stays as
it was filed. A role chosen in HR Settings > Approvals (the HR Manager) can reopen a return marked as filed by mistake, with a reason
that stays on the document."""

import frappe
from frappe import _
from frappe.model import no_value_fields, table_fields
from frappe.utils import cint, cstr, flt, get_datetime, getdate

from indian_hrms_compliance.hr import approvers

# The rows each return takes from payroll. Form 24Q is not here: HR works on its rows by hand.
PAYROLL_ROWS = {
	"PF ECR Filing": "rows",
	"ESI Monthly Contribution": "rows",
	"Professional Tax Return": "rows",
	"LWF Return": "rows",
}
# HR sets this one's status by hand: it has no Generate or Mark as Filed action.
STATUS_BY_HAND = ("ESI Half Yearly Return",)
RETURNS = (*PAYROLL_ROWS, "TDS Return Form 24Q", *STATUS_BY_HAND)

# Worked out from other fields each time a return is saved.
DERIVED = ("wage_month_label", "period_type", "due_date")
# May still be filled in on a filed return, while empty: the receipt often comes later.
RECEIPTS = ("challan_number", "ack_number")


def save_step(doc):
	"""Save a return from one of its own actions."""
	doc.flags.return_step = True
	try:
		doc.save(ignore_permissions=True)
	finally:
		doc.flags.return_step = False


def guard_return(doc, method=None):
	"""validate, for each return."""
	if doc.flags.return_step:
		return

	before = doc.get_doc_before_save()
	by_hand = doc.doctype in STATUS_BY_HAND
	if not before:
		if not by_hand:
			doc.filing_status = "Draft"
			doc.generated_on = doc.filed_on = None
		return

	if before.filing_status == "Filed":
		changed = [
			df
			for df in _changed(doc, before)
			if df.fieldname != "notes" and not (df.fieldname in RECEIPTS and not before.get(df.fieldname))
		]
		if changed:
			frappe.throw(
				_(
					"{0} is filed, so {1} cannot be changed. The HR Manager can reopen it with a reason."
				).format(frappe.bold(doc.name), _labels(changed)),
				title=_("Return Is Filed"),
			)
	elif not by_hand:
		rows = PAYROLL_ROWS.get(doc.doctype)
		changed = [df for df in _changed(doc, before) if df.read_only or df.fieldname == rows]
		if changed:
			frappe.throw(
				_("{0} cannot be changed by hand. Use the Generate and Mark as Filed actions.").format(
					_labels(changed)
				),
				title=_("Figures Come From Payroll"),
			)


def guard_deletion(doc, method=None):
	"""on_trash, for each return: a filed return stays; one not filed gives up its
	calendar row, which is then open again."""
	if doc.filing_status == "Filed":
		frappe.throw(
			_("{0} is filed and cannot be deleted.").format(frappe.bold(doc.name)), title=_("Return Is Filed")
		)
	for row in _calendar_rows(doc):
		update = {"linked_filing_doctype": None, "linked_filing_name": None}
		if row.filing_status == "In Progress":
			update["filing_status"] = "Pending"
		frappe.db.set_value("Compliance Filing", row.name, update)


def say_who_reopens(doc, method=None):
	"""onload: the button on the form, by the rule of `reopen_return`."""
	doc.set_onload("may_reopen", approvers.holds(approvers.FILED_RETURNS))


@frappe.whitelist()
def reopen_return(doctype, name, reason):
	"""Undo Mark as Filed on a return, with the reason kept on it."""
	if doctype not in RETURNS:
		frappe.throw(_("{0} is not a statutory return.").format(doctype))
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("write")
	if not approvers.holds(approvers.FILED_RETURNS):
		frappe.throw(
			_("Only the role {0} can reopen a filed return.").format(approvers.named(approvers.FILED_RETURNS)),
			frappe.PermissionError,
		)
	reason = cstr(reason).strip()
	if not reason:
		frappe.throw(_("Write why the return is reopened."))
	if doc.filing_status != "Filed":
		frappe.throw(_("{0} is not filed.").format(frappe.bold(name)))
	_refuse_if_followed(doc)

	filed_on = doc.filed_on
	doc.filing_status = "Draft" if doctype in STATUS_BY_HAND else "Generated"
	doc.filed_on = None
	save_step(doc)
	# its calendar rows go back to a period not yet filed, without the date and the cost
	for row in _calendar_rows(doc):
		if row.filing_status not in ("Waived", "Not Applicable"):
			frappe.db.set_value(
				"Compliance Filing",
				row.name,
				{
					"filing_status": "In Progress",
					"filed_on": None,
					"days_late": 0,
					"penalty_amount": 0,
					"penalty_basis": "",
				},
			)
	doc.add_comment(
		"Info",
		_("reopened this return, filed on {0}: {1}").format(filed_on, frappe.utils.escape_html(reason)),
	)
	return doc.filing_status


def _refuse_if_followed(doc):
	"""A supplementary return carries only what this one did not, so it has to go first."""
	if not doc.meta.has_field("supplementary"):
		return
	later = frappe.get_all(
		doc.doctype,
		filters={
			"company": doc.company,
			"wage_month": doc.wage_month,
			"supplementary": 1,
			"filing_status": ("!=", "Cancelled"),
			"name": ("!=", doc.name),
			"creation": (">", doc.creation),
		},
		pluck="name",
		limit=1,
	)
	if later:
		frappe.throw(
			_(
				"{0} was worked out from this return. Delete it first; if it is filed, reopen it before that."
			).format(frappe.bold(later[0]))
		)


def _calendar_rows(doc):
	return frappe.get_all(
		"Compliance Filing",
		filters={"linked_filing_doctype": doc.doctype, "linked_filing_name": doc.name},
		fields=["name", "filing_status"],
	)


def _changed(doc, before):
	"""The fields whose value differs from the saved one."""
	return [
		df
		for df in doc.meta.fields
		if (df.fieldtype not in no_value_fields or df.fieldtype in table_fields)
		and df.fieldname not in DERIVED
		and _value(doc, df) != _value(before, df)
	]


def _value(doc, df):
	value = doc.get(df.fieldname)
	if df.fieldtype in table_fields:
		columns = [c for c in frappe.get_meta(df.options).fields if c.fieldtype not in no_value_fields]
		return [[_value(row, c) for c in columns] for row in value or []]
	if df.fieldtype in ("Currency", "Float", "Percent"):
		return flt(value, 6)
	if df.fieldtype in ("Int", "Check"):
		return cint(value)
	if value and df.fieldtype == "Date":
		return getdate(value)
	if value and df.fieldtype == "Datetime":
		return get_datetime(value)
	return cstr(value)


def _labels(fields):
	return frappe.bold(", ".join(_(df.label) for df in fields))
