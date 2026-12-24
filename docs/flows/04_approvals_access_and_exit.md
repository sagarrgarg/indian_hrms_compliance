# Flow 4 — Approvals, access and exit

**Status**: as built, December 2026.
**Read with**: [Flow 1](01_employee_master.md) (how an Employee record is changed) and [Flow 2](02_pre_hire_to_confirmation.md) (hiring).

One person asks, another approves. Nobody decides what they raised, and nobody decides about themselves, HR included. The rule is on the server; a hidden button only follows it.

---

## HR Settings

Only a **System Manager** opens or changes HR Settings. What HR needs from it is on HR's own screens: the leave year on the Leave Period list, the component accounts on the Salary Component list, and the choices the Employee form follows through `employee_master.get_form_settings`.

**Approvals** (a tab of HR Settings) names the roles that approve. Each is a multi-select, filled in on install and on migrate. An emptied one goes back to its usual roles, and a role that everybody holds is refused. The code reads them through `hr/approvers.py`.

| Setting | Usual roles | Approves |
|---|---|---|
| HR Head: First Approval | HR Manager | Job requisitions; offers above the pay band |
| MD: Final Approval | Hiring Approver | The same, after the HR Head |
| Changes of an Employee's Record | Employee Change Approver | Employee Profile Change Requests |
| Pay Grants and Advances | HR Manager, HR User | Additional Salary, Employee Advance |
| Resignations and Exits | HR Manager, HR User | Exit Requests, besides the reporting manager |
| Old Attendance | HRMS Master Manager | Attendance older than the limit |
| Reopening a Filed Return | HR Manager | Filed statutory returns |

A role chosen here is given the right to read what it approves. Taking the role off the list does not take that right away.

---

## Who approves what an employee asks for

**Leave, expense claim, shift request** (`hr/request_approvers.py`). The choices are the approver on the Employee, then those of the department and of the departments above it. With none, the reporting manager. Without one, whoever approves pay. The person who asks is never among them. An employee picks from the choices only; HR may name anybody else.

**Additional Salary and Employee Advance** (`hr/pay_approval.py`). Draft, then Pending Approval, then Approved or Rejected. The approval fields are written by the buttons, never by a save. While a request waits, only the person who raised it changes it. Neither who raised it nor who sent it for approval approves it, so an approver who changes a rejected request and sends it again needs another person. For somebody who approves pay themselves, their reporting manager approves.

What another document works out by itself needs no second approval: an Arrear, a Payroll Correction, a Gratuity, a Leave Encashment, an Employee Benefit Claim and the recovery plan of an advance. One person in HR submits those, never for themselves, and their code marks the Additional Salary (`flags.made_by_source`). A reference typed on the form proves nothing, so a referral bonus and an advance returned through salary are approved like any other grant.

**What gives a person days, pay or a post** (Attendance Request, Leave Encashment, Salary Structure Assignment, Gratuity, Full and Final Statement and others in `hooks.py`): somebody else submits it. Nobody cancels or disables an Additional Salary of their own either.

**Grievance.** Whom it names as responsible does not decide, change or delete it, and is not sent it for review. When that person is the manager who would look into it, HR does.

---

## Who sees whose records

`hr/employee_access.py` limits whoever reads a record only because they are an employee, or a leave or expense approver. HR, accounts and other roles keep to their User Permissions.

- Pay, tax and grievances: one's own only. A manager does not see the payslips of the team.
- Everything else about a person: one's own and the team's. An approver sees what is shared with them. Accounts see claims and advances, which they pay.
- Bank, identity, home, family and health fields of the Employee are permission level 1, for HR. The app shows people their own (`api.get_my_profile_details`).
- A POSH complaint is open to its committee, and to read for the complainant and the linked respondent. A committee member who is a party to it does not sit on it, and is not told of it (`overrides/posh_access.py`). When no member is left, HR Managers are asked to add one, without a word about the complaint.

---

## The employee app

- **Settings > Location** shows whether the phone gives its location, asks for it, tests it, and says step by step how to allow it again on that phone. A check-in without a location says the same and stays closed until there is one.
- A list an employee may not look into, such as accounts, shows the value the form filled in.
- Logging out, or switching to another employer, clears what the app had kept on the phone.

---

## Exit

An **Exit Request** goes Draft → Pending Approval → Approved → Completed, or Rejected or Withdrawn. The status moves only through its buttons.

| Rule | Where |
|---|---|
| A resignation is decided by the reporting manager, or by a role of Resignations and Exits. With no manager, those roles are told. | `exit_request.why_not` |
| An exit raised by HR (termination, retirement, end of contract, absconding, death) is confirmed by such a role. There is no second person yet. | `exit_request.approve` |
| HR limited to some companies acts on the exits of those only. | `exit_request.in_companies_of_user` |
| Once sent, an exit stays with its employee and is not deleted: it is withdrawn. | `validate`, `on_trash` |
| Somebody in HR resigns like anybody else: their own resignation, a draft only, with the notice period of their record. Somebody else decides it, changes it, calls it off and clears it. | `validate_editor`, `set_clearance` |
| The clearance comes from the template on approval. A row the template gives to the leaver goes to their manager. | `fill_clearance` |
| Nobody submits their own Full and Final Statement, and none is submitted while a blocking clearance is open. | `hooks.py`, `sync_settlement` |
| After the last working day a daily job moves the reports to the next manager, marks the employee Left and drafts the settlement. | `process_exits` |
