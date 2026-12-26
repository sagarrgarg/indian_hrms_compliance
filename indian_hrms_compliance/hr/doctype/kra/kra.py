# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from collections import Counter

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cstr, get_link_to_form, getdate, today


def effective_dri(kra_row) -> str | None:
	"""Who is accountable for this KRA RIGHT NOW.

	The Acting DRI, while set and within its cover window, stands in for the
	DRI (leave / interim vacancy). Otherwise the DRI. `kra_row` may be a
	Document or any dict-like row carrying dri / acting_dri / acting_until.
	Shared so the KRA form and the nightly integrity check agree on one answer.
	"""
	get = kra_row.get if hasattr(kra_row, "get") else lambda k: getattr(kra_row, k, None)
	acting = get("acting_dri")
	until = get("acting_until")
	if acting and (not until or getdate(until) >= getdate(today())):
		return acting
	return get("dri")


class KRA(Document):
	def autoname(self):
		"""The title, with the company behind it where another company has the same work."""
		self.title = " ".join(cstr(self.title).split())
		self.name = self.title
		if frappe.db.exists("KRA", self.name):
			self.name = f"{self.title} - {frappe.get_cached_value('Company', self.company, 'abbr')}"

	def onload(self):
		self.set_onload("work", self.who_and_what())

	def validate(self):
		self._validate_title()
		self._validate_dri()
		self._validate_dri_company()
		self._validate_acting_cover()
		self._validate_archive()
		self._validate_kinds()

	def _validate_kinds(self):
		"""Each return or document of a company is in one KRA, so that one person looks after it."""
		seen = set()
		for row in self.compliance_types:
			row.for_company = row.for_company or self.company
			if (row.compliance_type, row.for_company) in seen:
				frappe.throw(_("{0} is listed twice.").format(row.compliance_type))
			seen.add((row.compliance_type, row.for_company))
			other = self.status == "Active" and frappe.db.sql(
				"""SELECT k.name FROM `tabKRA Compliance Type` t
				JOIN `tabKRA` k ON k.name = t.parent AND t.parenttype = 'KRA' AND k.status = 'Active'
				WHERE t.compliance_type = %s AND t.for_company = %s AND k.name != %s LIMIT 1""",
				(row.compliance_type, row.for_company, self.name or ""),
			)
			if other:
				frappe.throw(
					_("{0} of {1} is in the KRA {2} already. Take it off there first.").format(
						row.compliance_type, row.for_company, get_link_to_form("KRA", other[0][0])
					),
					title=_("In Another KRA"),
				)

	def _validate_title(self):
		self.title = " ".join(cstr(self.title).split())
		same = frappe.db.get_value(
			"KRA", {"title": self.title, "company": self.company, "name": ("!=", self.name or "")}
		)
		if same:
			frappe.throw(
				_("{0} has this KRA already: {1}.").format(self.company, get_link_to_form("KRA", same)),
				title=_("KRA Exists"),
			)
		if not self.is_new() and self.has_value_changed("company"):
			frappe.throw(_("The company of a KRA does not change. Make one for the other company."))

	def _validate_archive(self):
		"""Work somebody holds, or that still gives out jobs, is not put away."""
		if self.status != "Archived" or self.is_new() or not self.has_value_changed("status"):
			return
		doing = self._everybody_holding()
		if doing:
			frappe.throw(
				_("{0} still has this KRA. Take it off their KRA Assignment first.").format(
					", ".join(row.employee_name or row.employee for row in doing)
				),
				title=_("KRA Is in Use"),
			)
		jobs = frappe.get_all("HRMS Task", filters={"kra": self.name, "status": "Active"}, pluck="task_name")
		if jobs:
			frappe.throw(
				_("These jobs of the KRA are active. Retire them first: {0}.").format(", ".join(jobs)),
				title=_("KRA Is in Use"),
			)

	def _everybody_holding(self) -> list:
		"""Now, or from an approved assignment that starts later."""
		from indian_hrms_compliance.hr import work

		names = [row.name for row in work.in_force(companies=[self.company]).values()]
		names += frappe.get_all(
			work.ASSIGNMENT,
			filters={"company": self.company, "docstatus": 1, "from_date": (">", today())},
			pluck="name",
		)
		rows = frappe.get_all(
			"KRA Assignment Item",
			filters={"kra": self.name, "parent": ("in", names or [""])},
			fields=["parent", "weight", "backup_name"],
		)
		by_parent = {row.parent: row for row in rows}
		held = frappe.get_all(
			work.ASSIGNMENT,
			filters={"name": ("in", list(by_parent) or [""])},
			fields=["name", "employee", "employee_name", "designation", "from_date"],
			order_by="employee_name, from_date",
		)
		for row in held:
			row.update({"weight": by_parent[row.name].weight, "backup_name": by_parent[row.name].backup_name})
		return held

	def who_and_what(self) -> dict:
		"""Everything that hangs on the KRA, for the form."""
		if self.is_new():
			return {}
		from indian_hrms_compliance.hr import compliance_owner

		return {
			"kinds": compliance_owner.overview(self),
			"sops": self._sops(),
			"holders": self._everybody_holding(),
			"jobs": frappe.get_all(
				"HRMS Task",
				filters={"kra": self.name, "status": ("!=", "Retired")},
				fields=["name", "task_name", "status", "frequency", "completion_type", "target_value", "measurement_unit"],
				order_by="status, task_name",
			),
		}

	def _sops(self) -> list:
		"""Its SOPs, drafts too, and how many people still have to sign them."""
		sops = frappe.get_all(
			"HRMS Policy",
			filters={"kind": "SOP", "kra": self.name, "status": ("in", ("Draft", "Active"))},
			fields=["name", "policy_name", "version", "status"],
			order_by="policy_name, creation",
		)
		waiting = Counter(
			frappe.get_all(
				"Employee Policy Acknowledgement",
				filters={"policy": ("in", [row.name for row in sops] or [""]), "status": "Pending"},
				pluck="policy",
			)
		)
		return [{**row, "waiting": waiting[row.name]} for row in sops]

	def _validate_dri_company(self):
		"""The permanent DRI must belong to this KRA's company — same rule the
		acting DRI already enforces (closes the inconsistency where the stand-in was
		company-locked but the actual owner wasn't). Cross-company accountability is
		granted via a virtual record in the KRA's company. Throw on new/changed; warn
		on pre-existing so legacy KRAs aren't bricked."""
		if not self.dri:
			return
		emp = frappe.db.get_value("Employee", self.dri, ["company"], as_dict=True)
		if not emp or not (self.company and emp.company) or emp.company == self.company:
			return
		msg = _("The accountable person must belong to the company of this KRA, {0}.").format(self.company)
		if self.is_new() or self.has_value_changed("dri"):
			frappe.throw(msg, title=_("Company Mismatch"))
		frappe.msgprint(msg, indicator="orange", alert=True)

	def _validate_acting_cover(self):
		"""Acting cover must be a real, current employee of this company, and an
		'until' date without an acting person is meaningless."""
		if self.acting_until and not self.acting_dri:
			self.acting_until = None
		if not self.acting_dri:
			return
		emp = frappe.db.get_value(
			"Employee", self.acting_dri, ["status", "company"], as_dict=True
		)
		if not emp or emp.status != "Active":
			frappe.throw(_("Whoever acts for the accountable person must be an active employee."), title=_("Not Active"))
		if self.company and emp.company and emp.company != self.company:
			frappe.throw(
				_("Whoever acts for the accountable person must belong to the company of this KRA."),
				title=_("Company Mismatch"),
			)
		if self.acting_until and getdate(self.acting_until) < getdate(today()):
			frappe.msgprint(
				_("The acting person was named until {0}. The accountable person answers for this KRA again.").format(
					self.acting_until
				),
				indicator="orange",
				alert=True,
			)

	def _validate_dri(self):
		"""An Active KRA must name exactly one accountable person — its DRI.

		"Who's the DRI on that?" only works if the answer is a person, not a
		committee and not a vacancy. Who does the work is on the KRA Assignment
		(hr/work.py); the DRI answers for it, also while nobody does it.

		Hard-enforced on new records so incoming data is always clean; existing
		records only warn, so adopting this never blocks edits to KRAs that
		predate the field.
		"""
		if self.status != "Active" or self.dri:
			return
		msg = _("Name the one person accountable for this KRA.")
		if self.is_new():
			frappe.throw(msg, title=_("Accountable Person Missing"))
		frappe.msgprint(msg, indicator="orange", alert=True)

	def on_update(self):
		self._warn_if_dri_inactive()
		before = self.get_doc_before_save()
		if self._looked_after() != (before._looked_after() if before else None):
			from indian_hrms_compliance.hr import compliance_owner

			compliance_owner.kinds_changed(self, before)

	def _looked_after(self):
		"""What decides who looks after the returns and documents."""
		kinds = sorted((row.compliance_type, row.for_company or "") for row in self.compliance_types)
		if not kinds:
			return None
		return [self.status, self.dri, self.acting_dri, cstr(self.acting_until), kinds]

	def _warn_if_dri_inactive(self):
		"""Surface a DRI who has left, rather than silently keeping a dead owner.

		Honours acting cover: a valid Acting DRI means the KRA is NOT orphaned, so
		no warning. Step 1 reports on save; the nightly Org Integrity Check
		escalates to the reporting manager.
		"""
		if self.status != "Active":
			return
		holder = effective_dri(self)
		if not holder:
			return
		if frappe.db.get_value("Employee", holder, "status") != "Active":
			frappe.msgprint(
				_("The accountable owner for this KRA is no longer an active employee — reassign it.")
				+ f" ({holder})",
				indicator="red",
				alert=True,
			)
