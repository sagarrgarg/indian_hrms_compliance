"""The HRMS side of the sync with each company's own ERPNext site (docs/flows/08_erp_sync.md).

The ERP runs the small app HRMS Client and always makes the call, so it need not be reachable from
outside. Nothing here asks for a login: gate.py checks the signature of every request.
"""

SETTINGS = "ERP Sync Settings"
CONNECTION = "ERP Connection"
LINK = "ERP Company Link"
MESSAGE = "ERP Sync Message"
REFUSAL = "ERP Sync Refusal"
