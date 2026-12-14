"""Period label and type for the state returns (Professional Tax, LWF).

Both are named {prefix}-{company}-{state}-{period_label}. The label was left
for the user to type, so a blank label gave every period of a state the same
name and the second period could not be saved. It is now filled from the
period dates before naming, unless the user typed one."""

from frappe.utils import getdate, month_diff

PERIOD_TYPES = {1: "Monthly", 6: "Half-yearly", 12: "Annual"}


def set_period_fields(doc):
	if not (doc.period_start and doc.period_end):
		return
	start, end = getdate(doc.period_start), getdate(doc.period_end)
	if not doc.period_label:
		doc.period_label = period_label(start, end)
	period_type = PERIOD_TYPES.get(month_diff(end, start))
	if period_type and period_type in (doc.meta.get_field("period_type").options or "").split("\n"):
		doc.period_type = period_type


def period_label(start, end):
	"""Oct 2026 / Jan-Jun 2026 / Jul 2025-Jun 2026"""
	if (start.year, start.month) == (end.year, end.month):
		return start.strftime("%b %Y")
	if start.year == end.year:
		return f"{start.strftime('%b')}-{end.strftime('%b %Y')}"
	return f"{start.strftime('%b %Y')}-{end.strftime('%b %Y')}"
