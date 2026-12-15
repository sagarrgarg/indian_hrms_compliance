def execute():
	"""Formerly installed the Resignation Request Approval workflow.

	The doctype is now Exit Request and moves through its own status field, so
	there is no workflow to install. Kept as a no-op because the patch is listed
	in patches.txt and is re-run on a fresh install.
	"""
