# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Fields a document's own actions write (an approver, a candidate's answer, a link to the
next document). Read-only on the form is not enough: the API saves whatever it is sent."""


def keep(doc, fields):
	"""validate, for a save by hand: these fields stay as they are stored, empty on a new
	document. The document's actions set them past this, with db_set or a flag."""
	before = doc.get_doc_before_save()
	for field in fields:
		doc.set(field, before.get(field) if before else None)
