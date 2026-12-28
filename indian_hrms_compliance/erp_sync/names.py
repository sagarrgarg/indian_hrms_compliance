# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The same thing under two names: accounts, cost centres and dimensions here and in the ERP.

A name matches when it is the same on both sides, the company's abbreviation at the end left out. Any other
pair is one that somebody confirmed on the ERP Company Link. A likely one is offered there, and never used.
"""

from difflib import get_close_matches

import frappe
from frappe import _
from frappe.utils import cint

from indian_hrms_compliance.erp_sync.connections import currency_of, lists_of

ACCOUNT, COST_CENTER, DIMENSION = "Account", "Cost Center", "Dimension"
LISTS = {ACCOUNT: "accounts", COST_CENTER: "cost_centers"}
# an entry on these has to name a person or a company
NAMES_A_PARTY = ("Receivable", "Payable")


def short(name: str, abbr: str | None) -> str:
	ending = f" - {abbr}"
	return name[: -len(ending)] if abbr and name.endswith(ending) else name


class Names:
	def __init__(self, link):
		self.link = link
		self.erp = lists_of(link.connection).get(link.erp_company) or {}
		self.abbr = frappe.get_cached_value("Company", link.company, "abbr")
		self.confirmed = {(row.kind, row.hrms_name): row.erp_name for row in link.names}
		self.there = {kind: {r["name"]: r for r in self.erp.get(table) or []} for kind, table in LISTS.items()}

	def look_up(self, kind: str, name: str, payable=False) -> frappe._dict:
		"""{erp_name, how: "Confirmed" | "Same name" | None, problem}"""
		erp_name, how = self.confirmed.get((kind, name)), "Confirmed"
		if not erp_name:
			wanted, how = short(name, self.abbr), "Same name"
			erp_name = next((n for n in self.there[kind] if short(n, self.erp.get("abbr")) == wanted), None)
		if not erp_name:
			return frappe._dict(problem=_("Not found in the ERP. Choose the one to use."))
		return frappe._dict(erp_name=erp_name, how=how, problem=self.problem(kind, name, erp_name, payable))

	def problem(self, kind, name, erp_name, payable=False) -> str | None:
		row = self.there[kind].get(erp_name)
		if not row:
			return _("{0} is not one of {1} in the ERP.").format(erp_name, self.link.erp_company)
		if cint(row.get("is_group")):
			return _("{0} is a group in the ERP. Entries go to the ones below it.").format(erp_name)
		if cint(row.get("disabled")):
			return _("{0} is disabled in the ERP.").format(erp_name)
		if kind != ACCOUNT:
			return None
		root = frappe.get_cached_value("Account", name, "root_type")
		if row.get("root_type") != root:
			return _("{0} is of the kind {1} in the ERP, and {2} here.").format(
				erp_name, _(row.get("root_type")), _(root)
			)
		if row.get("account_currency") not in (None, "", currency_of(self.link)):
			return _("{0} is kept in {1} in the ERP.").format(erp_name, row.get("account_currency"))
		if payable and row.get("account_type") != "Payable":
			return _("{0} must have the account type Payable in the ERP, or no payment can be followed.").format(erp_name)
		if not payable and row.get("account_type") in NAMES_A_PARTY:
			return _("{0} has the account type {1} in the ERP, so every line on it names a person.").format(
				erp_name, _(row.get("account_type"))
			)
		return None

	def get(self, kind: str, name: str, payable=False) -> str:
		"""The name in the ERP, or a refusal that says what to do."""
		found = self.look_up(kind, name, payable)
		if found.problem:
			frappe.throw(
				_("{0} {1}: {2} Open the ERP Company Link of {3}.").format(
					_(kind), name, found.problem, self.link.company
				)
			)
		return found.erp_name

	def offer(self, kind: str, name: str, payable=False) -> str | None:
		"""A likely name, for somebody to confirm."""
		fitting = {short(n, self.erp.get("abbr")): n for n in self.there[kind] if not self.problem(kind, name, n, payable)}
		wanted = short(name, self.abbr)
		by_case = {plain.lower(): full for plain, full in fitting.items()}
		close = get_close_matches(wanted.lower(), list(by_case), n=1, cutoff=0.6)
		return by_case[close[0]] if close else None

	def dimensions(self) -> dict:
		"""{field: value} for what the ERP asks for on every entry."""
		values = {}
		for row in self.erp.get("dimensions") or []:
			value = self.confirmed.get((DIMENSION, row["name"])) or row.get("default")
			if not value or value not in row.get("values", []):
				frappe.throw(
					_("The ERP asks for a {0} on every entry. Choose it in the ERP Company Link of {1}.").format(
						row.get("label"), self.link.company
					)
				)
			values[row["name"]] = value
		return values


def check(link, flow: str) -> list:
	"""The check page for "Salary" or "Expense Claim": everything in use, what it is in the ERP, and what is
	missing."""
	names, rows = Names(link), []
	for used in in_use(link, flow):
		row = frappe._dict(used)
		if not row.problem:
			row.update(names.look_up(row.kind, row.hrms_name, row.payable))
			if row.problem:
				row.offer = names.offer(row.kind, row.hrms_name, row.payable)
		rows.append(row)
	for dimension in names.erp.get("dimensions") or []:
		confirmed = names.confirmed.get((DIMENSION, dimension["name"]))
		value = confirmed or dimension.get("default")
		there = value in dimension.get("values", [])
		rows.append(
			frappe._dict(
				kind=DIMENSION,
				hrms_name=dimension["name"],
				used_for=_("The ERP asks for a {0} on every entry").format(dimension.get("label")),
				erp_name=value,
				how="Confirmed" if confirmed else _("Default of the ERP"),
				problem=None if there else _("Choose the one to use."),
			)
		)
	return rows


def in_use(link, flow: str) -> list:
	from indian_hrms_compliance.erp_sync import claims, salary

	return {"Salary": salary, "Expense Claim": claims}[flow].names_in_use(link)


def refuse_unmatched(link, flow: str):
	"""Before a kind of entry is switched on: every name has to have its match."""
	missing = [row for row in check(link, flow) if row.problem]
	if missing:
		frappe.throw(
			_("{0} names have no match in the ERP yet. Complete the check first: {1}").format(
				len(missing), ", ".join(row.hrms_name or row.used_for for row in missing[:5])
			)
		)
