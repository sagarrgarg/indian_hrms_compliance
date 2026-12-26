# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""For the jobs of the night, which go through many records."""

from contextlib import contextmanager, suppress
from types import SimpleNamespace

import frappe


@contextmanager
def on_its_own(what):
	"""One record of a run. What goes wrong with it is undone and logged under ``what``, and
	the run goes on with the next. ``as record``: ``record.failed`` tells afterwards."""
	record = SimpleNamespace(failed=False)
	savepoint = f"own_{frappe.generate_hash(length=8)}"
	frappe.db.savepoint(savepoint)
	try:
		yield record
	except Exception:
		record.failed = True
		trace = frappe.get_traceback()
		# gone when the record committed on its way
		with suppress(Exception):
			frappe.db.rollback(save_point=savepoint)
		frappe.log_error(title=f"{what} failed"[:140], message=trace)
	else:
		with suppress(Exception):
			frappe.db.release_savepoint(savepoint)
