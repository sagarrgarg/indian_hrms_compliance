# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The SOP Library of the app: how things are done, to look up when they come around. Nothing
here is a task or counts for a score. Who sees which SOP is decided in hrms_policy.py."""

import difflib
import html
import math
import re

import frappe
from frappe import _
from frappe.utils import cstr, escape_html, get_fullname, strip_html, today

from indian_hrms_compliance.hr.doctype.hrms_policy.hrms_policy import SOP, steps_of
from indian_hrms_compliance.hr.onboarding_hub import hr_managers
from indian_hrms_compliance.mixins.pwa_notifications import tell

DOCTYPE = "HRMS Policy"
MOST_WORDS, LONGEST_NOTE = 8, 500
MOST_OF = 0.6  # of the words of a search have to be found
SMALL_WORDS = frozenset(
	"a an and are at be by can do does for from how i if in is it me my of on or our the to we what when where which who with you".split()
)


@frappe.whitelist()
def get_sops(search: str | None = None) -> list[dict]:
	"""The SOPs in force the user may see. With `search` those that fit it, the best first."""
	words = _words_to_find(search)
	rows = frappe.get_list(
		DOCTYPE,
		filters={"kind": SOP, "docstatus": 1, "status": "Active", "effective_date": ("<=", today())},
		fields=[
			"name", "policy_name as title", "topic", "keywords", "version", "effective_date", "company",
			*(["content_html"] if words else []),
		],
		order_by="policy_name asc",
		limit=0,
	)  # fmt: skip
	if not cstr(search).strip():
		return rows
	if not words or not rows:
		return []
	steps = {}
	for step in frappe.get_all(
		"SOP Step",
		filters={"parenttype": DOCTYPE, "parent": ("in", [row.name for row in rows])},
		fields=["parent", "step_text", "expected_evidence"],
	):
		steps.setdefault(step.parent, []).append(f"{step.step_text or ''} {step.expected_evidence or ''}")
	return best_first(rows, steps, words)


def _split(text) -> list:
	# by spaces and signs, not by \w: that would cut Hindi words at their vowel signs
	return [word for word in re.split(r"[\s!-/:-@\[-`{-~]+", cstr(text).lower()) if word]


def _words_to_find(search) -> list:
	words = list(dict.fromkeys(_split(search)))
	return ([word for word in words if word not in SMALL_WORDS] or words)[:MOST_WORDS]


def best_first(rows, steps, words) -> list:
	"""The rows most of the words are found in. A word also counts when it is part of a longer
	one or is spelt a little differently, for less. A find in the name, topic or search words
	counts most, then one in the steps, then one in the text.

	Similar words are looked for among those of the user's own SOPs only."""
	places = []
	for row in rows:
		text = html.unescape(re.sub(r"<[^>]*>", " ", cstr(row.pop("content_html", None))))
		places.append(
			(
				(3, set(_split(f"{row.title} {row.topic or ''} {row.keywords or ''}"))),
				(2, set(_split(" ".join(steps.get(row.name, []))))),
				(1, set(_split(text))),
			)
		)
	known = sorted({word for place in places for _weight, there in place for word in there})
	alike = {word: _alike(word, known) for word in words}
	needed = math.ceil(len(words) * MOST_OF)
	found = []
	for row, place in zip(rows, places, strict=True):
		scores = [
			max(weight * max((alike[word].get(w, 0) for w in there), default=0) for weight, there in place)
			for word in words
		]
		if sum(score > 0 for score in scores) >= needed:
			found.append((-sum(scores), row))
	return [row for _score, row in sorted(found, key=lambda pair: pair[0])]


def _alike(word, known) -> dict:
	"""{a word of the SOPs: how well it fits}"""
	fits = {}
	if len(word) >= 4:
		fits = dict.fromkeys(difflib.get_close_matches(word, known, n=10, cutoff=0.8), 0.6)
	for other in known:
		if other == word:
			fits[other] = 1
		elif other.startswith(word) or (len(word) >= 3 and word in other):
			fits[other] = 0.8
	return fits


@frappe.whitelist()
def get_sop(name: str) -> dict | None:
	"""One SOP in full. None when it is not there or not shown to the user, which look the same.
	HR, and whoever is writing it, read a draft here as others will."""
	doc = _shown(name)
	if not doc:
		return None
	replaced = doc.superseded_by if doc.status == "Superseded" else None
	return {
		"name": doc.name,
		"title": doc.policy_name,
		"topic": doc.topic,
		"version": doc.version,
		"effective_date": doc.effective_date,
		"company": doc.company,
		"status": doc.status,
		"newer": replaced if replaced and _shown(replaced) else None,
		"content_html": doc.content_html,
		"attachment": doc.attachment,
		"steps": steps_of(doc.name),
		"kept_by": get_fullname(doc.policy_owner) if doc.policy_owner else None,
	}


@frappe.whitelist(methods=["POST"])
def tell_what_is_wrong(name: str, note: str) -> None:
	"""A reader says what is wrong or missing. It goes to whoever keeps the SOP up to date, or to
	the HR Managers, and stays on the SOP as a comment."""
	doc = _shown(name)
	if not doc:
		frappe.throw(_("This SOP is not there any more."), frappe.DoesNotExistError)
	note = escape_html(strip_html(cstr(note)).strip()[:LONGEST_NOTE])
	if not note:
		frappe.throw(_("Write what is wrong or missing."))
	doc.add_comment("Comment", _("Wrong or missing: {0}").format(note))
	keeper = doc.policy_owner and frappe.db.get_value("User", {"name": doc.policy_owner, "enabled": 1})
	tell(
		[keeper] if keeper else hr_managers(doc.company),
		_("{0} about the SOP {1}: {2}").format(escape_html(get_fullname()), escape_html(doc.policy_name), note),
		doc,
	)


def _shown(name):
	if not name or not frappe.db.exists(DOCTYPE, {"name": name, "kind": SOP}):
		return None
	doc = frappe.get_doc(DOCTYPE, name)
	return doc if doc.has_permission("read") else None
