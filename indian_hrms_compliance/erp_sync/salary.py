# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Salary goes to the ERP as one entry for each Payroll Entry: totals by account, nothing about a person.

The slips go on being booked in the ledger here, as ever. What is sent is what they booked, added up. Both
sites then hold the entry, and `comparison` shows for every payroll whether the two agree.
"""

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, flt, formatdate, getdate, now_datetime

from indian_hrms_compliance.erp_sync import CONNECTION, MESSAGE, messages
from indian_hrms_compliance.erp_sync.names import ACCOUNT, COST_CENTER, Names, check

FLOW = "Salary"
# what the lines of the entry are called, by the fields of the Statutory Component Mapping
PARTS = {
	"Provident Fund": (
		"pf_employee_component",
		"pf_employer_component",
		"eps_component",
		"edli_component",
		"pf_admin_charges_component",
	),
	"ESI": ("esi_employee_component", "esi_employer_component"),
	"Professional Tax": ("pt_component",),
	"Labour Welfare Fund": ("lwf_employee_component", "lwf_employer_component"),
	"Income Tax (TDS)": ("income_tax_component",),
}


def slip_changed(doc, method=None):
	"""on_submit and on_cancel of a Salary Slip: a payroll that was sent and changes afterwards is taken
	back. The next call of the ERP brings the new totals."""
	if not doc.payroll_entry or not frappe.db.table_exists(MESSAGE):
		return
	sent = messages.last_sent(FLOW, doc.payroll_entry)
	if sent and sent.action == "create" and frappe.db.get_value(MESSAGE, sent.name, "payload"):
		messages.send(FLOW, "cancel", doc.company, "Payroll Entry", doc.payroll_entry)


# what is sent ----------------------------------------------------------------


def queue_due(link):
	"""Put every payroll in line that belongs into the ERP and is not there or on its way."""
	if not cint(link.send_salary):
		return
	for name in payrolls_of(link):
		sent = messages.last_sent(FLOW, name)
		if (not sent or sent.action == "cancel") and frappe.db.exists(
			"Salary Slip", {"payroll_entry": name, "docstatus": 1}
		):
			messages.send(FLOW, "create", link.company, "Payroll Entry", name)


def payrolls_of(link) -> list:
	if not link.salary_from:
		return []
	return frappe.get_all(
		"Payroll Entry",
		{"company": link.company, "docstatus": 1, "start_date": (">=", link.salary_from)},
		pluck="name",
		order_by="start_date, name",
	)


def prepare(message, link) -> dict | None:
	run = frappe.get_doc("Payroll Entry", message.reference_name)
	if message.action == "cancel":
		return {"payroll_entry": run.name}
	if run.docstatus != 1:
		return None  # cancelled before it was ever sent

	drafts = frappe.db.count("Salary Slip", {"payroll_entry": run.name, "docstatus": 0})
	if drafts:
		frappe.throw(_("{0} salary slips of this payroll are not submitted yet.").format(drafts))
	slips = submitted_slips(run.name)
	if not slips:
		return None
	if not message.released_by:
		if len(slips) < cint(link.small_run):
			ask(
				_(
					"This payroll has only {0} salary slips, so whoever reads its totals in the ERP learns what "
					"these people earn. Press Send Anyway to send it."
				).format(len(slips))
			)
		if len(slips) < len(run.employees):
			ask(
				_("Only {0} of the {1} employees of this payroll have a salary slip. Press Send Anyway if that is right.").format(
					len(slips), len(run.employees)
				)
			)
		if any(flt(frappe.get_doc("Salary Slip", slip).get("total_loan_repayment")) for slip in slips):
			ask(
				_(
					"A slip of this payroll repays a loan. The repayment is booked by the loan here and is not "
					"in this entry, so more is owed in the ERP than is paid out. Press Send Anyway if accounts knows."
				)
			)
	return {
		"payroll_entry": run.name,
		"start_date": str(run.start_date),
		"end_date": str(run.end_date),
		"posting_date": str(run.posting_date),
		"currency": frappe.get_cached_value("Company", link.company, "default_currency"),
		# a small number would tell whose pay the totals are
		"employees": len(slips) if len(slips) >= max(cint(link.small_run), 3) else 0,
		**totals(link, run, slips),
	}


def ask(text):
	raise messages.NeedsYes(text)


def submitted_slips(run: str) -> list:
	return frappe.get_all("Salary Slip", {"payroll_entry": run, "docstatus": 1}, pluck="name", order_by="name")


def booked(slips: list) -> list:
	"""What the slips booked in the ledger here."""
	return frappe.get_all(
		"GL Entry",
		{"voucher_type": "Salary Slip", "voucher_no": ("in", slips or [""]), "is_cancelled": 0},
		["voucher_no", "account", "cost_center", "debit", "credit"],
	)


def totals(link, run, slips: list) -> dict:
	"""The ledger entries of the slips, added up by account, under the names of the ERP."""
	names, parts = Names(link), parts_of_accounts(link.company)
	main = frappe.get_cached_value("Company", link.company, "cost_center")
	rows = booked(slips)
	without = set(slips) - {row.voucher_no for row in rows}
	if without:
		frappe.throw(_("{0} salary slips of this payroll have no entries in the ledger here.").format(len(without)))
	paisa = {}
	for row in rows:
		center = (row.cost_center if cint(link.split_cost_centers) else None) or main
		key = (_part(parts, row.account, run.payroll_payable_account), row.account, center)
		# debits and credits apart: a refund on an account must not hide what was booked against it
		debit, credit = paisa.get(key, (0, 0))
		paisa[key] = (debit + round(flt(row.debit) * 100), credit + round(flt(row.credit) * 100))
	if sum(debit - credit for debit, credit in paisa.values()):
		frappe.throw(_("The entries of this payroll do not balance."))

	lines, net = [], 0
	for debit_side in (True, False):
		for (part, account, center), (debit, credit) in sorted(paisa.items()):
			amount = debit if debit_side else credit
			if not amount:
				continue
			if account == run.payroll_payable_account:
				net += -amount if debit_side else amount
			lines.append(
				{
					"part": part,
					"account": names.get(ACCOUNT, account),
					"cost_center": names.get(COST_CENTER, center),
					"debit": rupees(amount if debit_side else 0),
					"credit": rupees(0 if debit_side else amount),
				}
			)
	return {
		"lines": lines,
		"dimensions": names.dimensions(),
		"total": rupees(sum(debit for debit, _credit in paisa.values())),
		"net_payable": rupees(net),
	}


def rupees(paisa: int) -> str:
	"""As text, so that no paisa is lost on the way."""
	return f"{'-' if paisa < 0 else ''}{abs(paisa) // 100}.{abs(paisa) % 100:02d}"


def _part(parts, account, payable) -> str:
	if account == payable:
		return "Net Payable"
	if account in parts:
		return parts[account]
	root = frappe.get_cached_value("Account", account, "root_type")
	return "Salary Expense" if root == "Expense" else "Other Deductions"


def parts_of_accounts(company) -> dict:
	"""{account: what is owed on it}, where the mapped components tell. An account that several of them
	share is named after all."""
	mapping = statutory_components(company)
	found = {}
	for part, components in mapping.items():
		for row in component_accounts(company, components):
			for account in filter(None, (row.account, row.payable_account)):
				if frappe.get_cached_value("Account", account, "root_type") == "Liability":
					found.setdefault(account, []).append(part)
	return {account: ", ".join(dict.fromkeys(some)) for account, some in found.items()}


def statutory_components(company) -> dict:
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)

	mapping = get_mapping_for_company(company) or {}
	return {part: [mapping.get(field) for field in fields if mapping.get(field)] for part, fields in PARTS.items()}


def component_accounts(company, components) -> list:
	return frappe.get_all(
		"Salary Component Account",
		{"parenttype": "Salary Component", "parent": ("in", list(components) or [""]), "company": company},
		["parent", "account", "payable_account"],
		order_by="parent",
	)


# the names in use ------------------------------------------------------------


def names_in_use(link) -> list:
	"""Every account and cost centre the next payroll of the company can touch."""
	company = link.company
	rows, used = [], {}

	def add(kind, name, used_for, **more):
		if name:
			used.setdefault((kind, name), []).append(used_for)
		else:
			rows.append({"kind": kind, "hrms_name": "", "used_for": used_for, "problem": more["missing"]})

	payable = frappe.get_cached_value("Company", company, "default_payroll_payable_account")
	add(ACCOUNT, payable, _("Net Payable"), missing=_("Set the Default Payroll Payable Account of the company here."))
	recent = add_to_date(now_datetime(), months=-6)
	for account in frappe.get_all(
		"Payroll Entry",
		{"company": company, "docstatus": ("<", 2), "creation": (">", recent)},
		pluck="payroll_payable_account",
		distinct=True,
	):
		if account != payable:
			add(ACCOUNT, account, _("Net Payable"))

	components = components_in_use(company)
	accounts = {row.parent: row for row in component_accounts(company, components)}
	for name in components:
		component = frappe.get_cached_doc("Salary Component", name)
		row = accounts.get(name) or frappe._dict()
		if component.statistical_component:
			# booked only with both accounts: what the employer pays, against what it owes
			if row.account and row.payable_account:
				add(ACCOUNT, row.account, name)
				add(ACCOUNT, row.payable_account, name)
			continue
		if component.is_flexible_benefit and component.only_tax_impact:
			continue
		add(ACCOUNT, row.account, name, missing=_("Set its account for {0} in the Salary Component here.").format(company))
		if row.payable_account:
			add(ACCOUNT, row.payable_account, name)

	for account in frappe.get_all(
		"Employee Advance",
		{"company": company, "docstatus": 1, "status": ("in", ("Paid", "Partly Claimed and Returned"))},
		pluck="advance_account",
		distinct=True,
	):
		if account:
			add(ACCOUNT, account, _("Advances taken back from salary"))

	main = frappe.get_cached_value("Company", company, "cost_center")
	add(COST_CENTER, main, _("All lines"), missing=_("Set the Default Cost Center of the company here."))
	if cint(link.split_cost_centers):
		for center in cost_centers_in_use(company) - {main}:
			add(COST_CENTER, center, _("Employees of this cost centre"))
	for (kind, name), some in used.items():
		rows.append({"kind": kind, "hrms_name": name, "used_for": ", ".join(dict.fromkeys(some))})
	return rows


def components_in_use(company) -> list:
	"""On the active structures, on the slips and extra payments of the last half year, and the statutory ones."""
	detail = frappe.qb.DocType("Salary Detail")
	found = {component for some in statutory_components(company).values() for component in some}
	since = add_to_date(now_datetime(), months=-6)
	for doctype, condition in (
		("Salary Structure", lambda t: t.is_active == "Yes"),
		("Salary Slip", lambda t: t.end_date >= getdate(since)),
	):
		parent = frappe.qb.DocType(doctype)
		found.update(
			frappe.qb.from_(detail)
			.join(parent)
			.on((detail.parent == parent.name) & (detail.parenttype == doctype))
			.select(detail.salary_component)
			.distinct()
			.where((parent.company == company) & (parent.docstatus < 2) & condition(parent))
			.run(pluck=True)
		)
	found.update(
		frappe.get_all(
			"Additional Salary",
			{"company": company, "docstatus": 1, "disabled": 0, "modified": (">", since)},
			pluck="salary_component",
			distinct=True,
		)
	)
	return sorted(name for name in found if name and frappe.db.exists("Salary Component", name))


def cost_centers_in_use(company) -> set:
	found = set(
		frappe.get_all(
			"Employee",
			{"company": company, "status": "Active", "payroll_cost_center": ("is", "set")},
			pluck="payroll_cost_center",
			distinct=True,
		)
	)
	found.update(
		frappe.get_all(
			"Department",
			{"company": company, "payroll_cost_center": ("is", "set")},
			pluck="payroll_cost_center",
			distinct=True,
		)
	)
	split, assignment = frappe.qb.DocType("Employee Cost Center"), frappe.qb.DocType("Salary Structure Assignment")
	found.update(
		frappe.qb.from_(split)
		.join(assignment)
		.on(split.parent == assignment.name)
		.select(split.cost_center)
		.distinct()
		.where((assignment.company == company) & (assignment.docstatus == 1))
		.run(pluck=True)
	)
	return found


# switched on by somebody, once everything has a name ---------------------------


def switch_on(link, start_date):
	"""Send the payrolls that start on this day or later."""
	day = getdate(start_date)
	missing = [row for row in check(link) if row.problem]
	if missing:
		frappe.throw(
			_("{0} names have no match in the ERP yet. Complete the check first: {1}").format(
				len(missing), ", ".join(row.hrms_name or row.used_for for row in missing[:5])
			)
		)
	seen, status, enabled = frappe.db.get_value(CONNECTION, link.connection, ["last_seen", "status", "enabled"])
	if status != "Connected" or not enabled or not seen or seen < add_to_date(now_datetime(), minutes=-60):
		frappe.throw(_("The ERP has not called within the last hour. Repair the connection first."))
	link.db_set({"send_salary": 1, "salary_from": day})
	link.add_comment("Info", _("Payrolls that start on {0} or later are sent to the ERP").format(formatdate(day)))


def switch_off(link):
	"""Nothing new is sent. What was sent stays, and is still cancelled there when it is cancelled here."""
	link.db_set("send_salary", 0)
	link.add_comment("Info", _("Payrolls are not sent to the ERP any more"))


def comparison(link) -> list:
	"""For every payroll since the start date: what is booked here, and what the ERP says it has booked."""
	rows = []
	for name in payrolls_of(link):
		run = frappe.db.get_value(
			"Payroll Entry", name, ["start_date", "end_date", "payroll_payable_account"], as_dict=True
		)
		here = booked(submitted_slips(name))
		if not here:
			continue
		total = sum(round(flt(row.debit) * 100) for row in here)
		net = sum(
			round(flt(row.credit) * 100) - round(flt(row.debit) * 100)
			for row in here
			if row.account == run.payroll_payable_account
		)
		row = frappe._dict(payroll=name, start_date=run.start_date, end_date=run.end_date, state=_("Not sent yet"))
		row.update({"total": rupees(total), "net": rupees(net), "same": False})
		sent = messages.last_sent(FLOW, name)
		if sent:
			message = frappe.get_doc(MESSAGE, sent.name)
			row.update({"message": message.name, "state": _(message.status), "reason": message.message})
			if message.action == "create" and message.status == "Done":
				row.update({"erp_document": message.erp_document, "state": _(message.erp_status or "Booked")})
				row.update({"erp_total": message.erp_total, "erp_net": message.erp_net})
				row.same = (row.total, row.net) == (row.erp_total, row.erp_net)
		rows.append(row)
	return rows[::-1]


def receive(action, data, link, key):
	"""The ERP reads its own ledger again on every run, and says so when something changed."""
	if action != "state":
		frappe.throw(_("Salary is decided in the HRMS. The ERP cannot send any."))
	name = frappe.db.get_value(
		MESSAGE,
		{"flow": FLOW, "direction": "Out", "action": "create", "company": link.company, "reference_name": key, "erp_document": data.get("document")},
		"name",
		order_by="name desc",
	)
	if not name:
		frappe.throw(_("The HRMS sent no payroll {0} to this ERP.").format(key))
	frappe.db.set_value(
		MESSAGE,
		name,
		{f"erp_{field}": str(data.get(field) or "")[:40] for field in ("total", "net", "status")},
	)
	return {"doctype": "Payroll Entry", "document": key}


def notes(link) -> list:
	"""What somebody should know who switches it on."""
	slips = {"company": link.company, "docstatus": 1, "payroll_entry": ("is", "not set")}
	alone = link.salary_from and frappe.db.count("Salary Slip", {**slips, "start_date": (">=", link.salary_from)})
	if not alone:
		return []
	return [
		_(
			"{0} salary slips since the start date were made outside a Payroll Entry, as for a final settlement. "
			"Each is the pay of one person, so they are not sent. Accounts enters them in the ERP by hand."
		).format(alone)
	]


def answered(message):
	text = {
		"create": _("Booked in the ERP: {0}").format(message.erp_document),
		"cancel": _("Cancelled in the ERP"),
	}[message.action]
	if frappe.db.exists("Payroll Entry", message.reference_name):
		frappe.get_doc("Payroll Entry", message.reference_name).add_comment("Info", text)
