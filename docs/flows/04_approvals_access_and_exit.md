# Flow 4 — Approvals, access and exit

**Status**: as built, December 2026.
**Read with**: [Flow 1](01_employee_master.md) (how an Employee record is changed), [Flow 2](02_pre_hire_to_confirmation.md) (hiring) and [Flow 5](05_work_rules_notices_training.md) (overtime, notices, training).

One person asks, another approves. Nobody decides what they raised, and nobody decides about themselves, HR included. The MD alone does, with nobody above: for changes of an employee's record ([Flow 1](01_employee_master.md)), and for salaries of others the MD prepared. The rule is on the server; a hidden button only follows it.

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
| Salary Structures | HR Manager | A new Salary Structure, a change of an approved one, its cancellation |
| Salary of an Employee | Hiring Approver | Every Salary Structure Assignment, and its cancellation |
| Resignations | HR Manager, HR User | An employee's own resignation, besides the reporting manager |
| Exits Raised by HR | HR Manager, Hiring Approver | Every other exit: one approval, by the HR Head or the MD |
| Old Attendance | HRMS Master Manager | Attendance older than the limit |
| Reopening a Filed Return | HR Manager | Filed statutory returns |

A role chosen here is given the right to read what it approves. Taking the role off the list does not take that right away.

---

## Who approves what an employee asks for

**Leave, expense claim, shift request** (`hr/request_approvers.py`). The choices are the approver on the Employee, then those of the department and of the departments above it. With none, the reporting manager. Without one, whoever approves pay. The person who asks is never among them. An employee picks from the choices only; HR may name anybody else of the company.

- **Only the employee's company.** An approver has an active Employee record in the company of the employee. Somebody who works for several companies has a record in each, a virtual one where they are not paid, and approves in each company by the record there. A User Permission on the company is not enough. The approvers of a Department are checked the same way.
- **Never in a circle** (`hr/approval_lines.py`). If A decides for B, and B for C, then C does not decide for A, however long the chain. The lines are the reporting manager, the approver on the Employee and the department head. A change on Employee, in a change request or on Department that would close a circle is refused, and the message names the people in it. Leave, claims and shifts are looked at one by one, each together with managers and heads.
- An approver of a department is offered to everybody in it, except to those who stand above that approver. Two approvers of one department do not decide about each other: the first in the table decides for the second.
- A circle from before this rule is listed as **Approval Circle** in Org Integrity Finding. Nobody who would close it is offered in the meantime.
- Whoever stands at the top has nobody to choose, so leave and claims of theirs need no approver. HR submits them.
- A task with a fixed approver, and a probation review, are not decided by somebody who reports to the person concerned.

**Additional Salary and Employee Advance** (`hr/pay_approval.py`). Draft, then Pending Approval, then Approved or Rejected. The approval fields are written by the buttons, never by a save. While a request waits, only the person who raised it changes it. Neither who raised it nor who sent it for approval approves it, so an approver who changes a rejected request and sends it again needs another person. For somebody who approves pay themselves, their reporting manager approves.

What another document works out by itself needs no second approval: an Arrear, a Payroll Correction, a Gratuity, a Leave Encashment, an Employee Benefit Claim and the recovery plan of an advance. One person in HR submits those, never for themselves, and their code marks the Additional Salary (`flags.made_by_source`). A reference typed on the form proves nothing, so a referral bonus and an advance returned through salary are approved like any other grant.

**What gives a person days, pay or a post** (Attendance Request, Leave Encashment, Gratuity, Full and Final Statement and others in `hooks.py`): somebody else submits it. Nobody cancels or disables an Additional Salary of their own either.

**Salary Structure and Salary Structure Assignment** (`hr/salary_approval.py`). HR prepares a draft and uses Send for Approval, on the form or for several ticked in the list. The HR Head approves a structure, the MD a salary. Approving submits it.

- The rule is on submitting, so the Submit button, an import and the API keep to it. Import salaries as drafts and send them from the list.
- A change of a draft that waits takes it back to Draft. What is approved is what was sent.
- Nobody approves what they prepared or sent, except the MD. Nobody approves their own salary, the MD included. When that leaves nobody of the one list, the other list approves: the MD a structure of the only HR Head, the HR Head the salary of the only MD. When nobody was given the role, nothing is sent, and the Command Centre says so in red. Administrator is no approver.
- After the approval only an approver changes the pay on it or cancels it, with a reason. That holds for Update Salary Structures on a Salary Component as well. Cost centres and the letter head stay open to HR, and the HR Head corrects this year's pay and tax from an earlier employer.
- A joiner's first salary needs no second approval when company, structure, base and date are those of the accepted offer: the MD approved that pay on the job requisition, or on the offer when it was above the band. Any other joiner's salary waits for the MD, and there is no pay until then.
- Bulk Salary Structure Assignment and Assign to Employees send what they make for approval.
- The approver finds it in the app's Approvals and in the list, with the present pay next to the new one.
- What was submitted before December 2026 has no approval status and stays valid.

**Grievance.** Whom it names as responsible does not decide, change or delete it, and is not sent it for review. When that person is the manager who would look into it, HR does. HR of the company takes it up or closes it as invalid; the manager it was sent to for review finishes it. The members of a POSH committee move a complaint through its steps without an HR role. The patch `who_moves_complaints_and_grievances` adds the missing steps to workflows nobody has changed.

**Transfer, probation and disciplinary action.** Nobody submits one about themselves.

- A transfer with a new ID takes the team, the primary employer and the virtual records along. A move to another company leaves the team and the manager behind, and is refused while the team has nobody else to report to. Cancelling a transfer puts back what it changed, and nothing changed since.
- Cancelling a Probation Review puts the confirmation back as it was, unless a later review decided again. An extended probation is reminded of again before its new end.
- A written warning makes its letter. A termination needs its own Exit Request: a resignation of the same person does not stand in for it.

---

**One decision.** Approve, Reject and Ask for Clarification in the app act only on what still waits. A second tap, or a second approver with an older list, is refused and says how it was decided, and the row leaves the lists of the others at once.

**A part that fails is named.** When one source of the Approvals list, the Command Centre or the Hiring and Onboarding page cannot be read, the page says which. An empty list means that nothing waits.

---

## People by name, not by login

A login is an email address, and nobody needs it to know who is meant. `hr/people.py` holds the rule:

- A field that names a person (approver, responsible person, interviewer, decided by) keeps the login as its value and shows the name. Its search shows name and designation, and the employee number where two people share both.
- The choices are the active people of the company of the document who can sign in, and those of a sister company who have a User Permission on it. HR of one company is offered nobody else. A field that names an approver offers only people with a record in the company, and before the company is filled in, those of the companies the user works in.
- Messages, comments, letters, reports and the app use the name (`people.name_of`). A login without a name reads "Name not available".

The login itself is shown where it is the subject: **User ID** on the Employee, and Frappe's own access records (User, User Permission), and only to somebody who may change such records. The list of onboarding applications and of referrals has no column for the candidate's address; the record has it.

Contact addresses that somebody typed in, such as those of an applicant or the company email of an employee, are needed to write to the person and are covered (`hr/addresses.py`, `public/js/utils/addresses.js`):

- On a form the field shows dots. It is readable while somebody types in it, and a click shows it where it is read only. Lists, reports, the history of the form, prints and the mail dialog show dots. The app shows dots with a Show button. The same goes for what a change request asks for.
- A file made from a list or a report has the name in place of a login, and dots in place of any other address. The column User ID stays. The file for Data Import leaves these columns out when it holds records, because it is read in again.
- The search over everything finds a document by its address and does not show it.
- Messages of Frappe that carry a login, such as a refusal, say the name. An address that is nobody's login is what the user typed, and is repeated as typed.
- A System Manager looks after the logins, and gets files and messages as they are.
- Papers that need the address keep it: the consent the candidate signs, PF Form 11 and ESIC Form 1.
- A new contact field has to be of the kind Data with the option Email; the test in `tests/test_addresses.py` names any that is not.

---

## Who sees whose records

`hr/employee_access.py` limits whoever reads a record only because they are an employee, or a leave or expense approver. HR, accounts and other roles keep to their User Permissions.

- Pay, tax and grievances: one's own only. A manager does not see the payslips of the team.
- Everything else about a person: one's own and the team's. An approver sees what is shared with them. Accounts see claims and advances, which they pay.
- The files on an Employee record are as private as those fields: a manager opens the photo, not the papers (`employee_access.file_permission`).
- Bank, identity, home, family and health fields of the Employee are permission level 1, for HR. The app shows people their own (`api.get_my_profile_details`).
- HR of some companies (User Permission on Company, with the companies below it) approves, reopens, assigns work and looks at a person's load in those only (`api._hr_company_scope`), and gets the notices and digests of those only (`hr/utils.hr_of_company`).
- HR kept by User Permissions to some employees of a company sees and decides for those only: lists, prints of the salary register, reports, the cockpit and the command centre, requests, exits and tasks. A User Permission on nothing but their own Employee record, which ERPNext gives a login by itself, limits Frappe's own lists and reports only, not these screens nor what they decide. What is worked out for a whole company (a payroll run) is refused to them.
- Whoever is limited to some companies (User Permission on Company) writes about the people of those only, also when a request leaves the company out and the server fills it in (`guard_company`).
- A POSH complaint is open to its committee, and to read for the complainant and the linked respondent. A committee member who is a party to it does not sit on it, and is not told of it (`overrides/posh_access.py`). When no member is left, HR Managers are asked to add one, without a word about the complaint.

### HR of some of the companies

Whoever has User Permissions on companies works in those only: in lists, forms, reports, the app and the buttons that make returns, forms or tasks.

- A report whose rows do not name a company asks for the Company first, and refuses one that is not the user's.
- A record that has no company, as a punch or an erasure request, counts for the company of its employee.

### Erasing personal data

- **Execute Erasure** on an approved Data Erasure Request empties the fields and sets the state Executed. There is no other way to that state.
- The weekly job of the Data Retention Rules empties fields too, starting with the oldest records. What it deletes leaves no copy in Deleted Document. Submitted records, as payslips, are never deleted.
- A rule is for records of HR, Payroll or the Employee. Its SQL condition is written by a System Manager.

---

## The employee app

- **Settings > Location** shows whether the phone gives its location, asks for it, tests it, and says step by step how to allow it again on that phone. A check-in without a location says the same and stays closed until there is one.
- A list an employee may not look into, such as accounts, shows the value the form filled in.
- Logging out, or switching to another employer, clears what the app had kept on the phone. Logging out also stops the messages to that phone.
- Pages load what they show. Home gets the open jobs and those of the last months, the policies come without their text until one is opened, and names and photos are asked for the people on the page.

---

## Exit

An **Exit Request** goes Draft → Pending Approval → Approved → Completed, or Rejected or Withdrawn. The status moves only through its buttons. It is the only way an employee becomes Left.

| Rule | Where |
|---|---|
| An employee's own resignation is decided by the reporting manager, or by a role of Resignations. With no manager, those roles are told. | `exit_request.why_not` |
| What HR raises (termination, retirement, end of contract, absconding, death) is approved by a role of Exits Raised by HR: the HR Head or the MD. A resignation HR writes for somebody: those, or the reporting manager. | `exit_request.approval_of` |
| Neither who raised an exit nor who sent it for approval approves it. When nobody else can, it is not sent. | `why_not`, `request_approval` |
| The person is not shown or told of an exit HR raised before it is approved, nor when it is refused. Nor is the reporting manager. | `kept_from_leaver` |
| After the approval HR changes the last working day, the notice or its waiver without another approval. The employee and the kind of exit stay as they were sent. | `validate` |
| HR here is HR Manager and HR User. A System Manager without one of those roles does not raise, send or call off an exit. | `exit_request.HR_ROLES` |
| HR limited to some companies acts on the exits of those only. | `exit_request.in_companies_of_user` |
| Once sent, an exit stays with its employee and is not deleted: it is withdrawn. | `validate`, `on_trash` |
| Somebody in HR resigns like anybody else: their own resignation, a draft only, with the notice period of their record. Somebody else decides it, changes it, calls it off and clears it. | `validate_editor`, `set_clearance` |
| The clearance comes from the template on approval. A row the template gives to the leaver goes to their manager. | `fill_clearance` |
| One person prepares the Full and Final Statement, another HR Manager submits it. The maker is whoever saved it last by hand, and what is submitted is exactly what they saved. | `full_and_final_statement.py` |
| The Description of the statement says in words why the person leaves. It starts from the Remarks of the Exit Request, and a termination or an absconding is not settled without it. | `validate_description` |
| Nobody submits their own Full and Final Statement, and none is submitted while a blocking clearance is open. | `hooks.py`, `sync_settlement` |
| After the last working day a daily job moves the reports to the manager named on the exit, else to the manager of the leaver, marks the employee Left and drafts the settlement. It marks somebody Left once: who came back stays. | `process_exits`, `mark_left` |
| One of the team may take over: they first go under the manager of the leaver, then the others under them. When nobody active is left to take the team, the exit stays open and says so. | `reassign_reportees` |
| Whoever is marked Left cannot sign in any more and is signed out of the app at once. The login stays only while the person has another active record that is not virtual. The Command Centre lists in red whoever left and can still sign in. | `employee_master.close_login`, `left_with_login` |
| Submitting the settlement drafts the letters: Relieving Letter, Experience Letter and Service Certificate, or the Service Certificate only for Absconding and Death. An amended settlement takes them over. | `make_exit_letters` |
| HR checks and prints the letters, then presses **Letters Given**. A letter that was given keeps its wording. They are not in the app, because the login is closed by then. | `letters_given` |
| For a PF member HR enters the date of exit on the EPFO portal, by the 15th of the month after the last working day, then presses **PF Exit Entered**. | `pf_exit_entered`, `pf_exit_due` |
| The exit is Completed when the settlement is paid, the letters are given and the PF exit is entered. Cancelling the payment entry opens it again. | `open_items`, `sync_settlement` |
| Until then the Command Centre lists it: a settlement that is approved and not paid in red, letters to give, PF exit dates to enter (red once late). HR Managers are told what is open every seventh day after the last working day. | `unfinished`, `remind` |

**No other way to leave.** An Employee Profile Change Request no longer asks for the status Left, nor for a relieving date of somebody who works here. It still corrects the date of somebody who has left, and brings them back as Active. A virtual record closes by itself (Flow 1), and a transfer to another company with a new ID closes the old record on the transfer date, because the person stays.

**Employee Separation is retired.** New ones are refused and no longer set a relieving date; the existing ones stay readable and can be finished. The Employee Separation *Template* stays: the clearance of an Exit Request comes from it.

## Somebody with records in several companies

A person may have a real record in one company and virtual ones in others, or be employed by two. In the app they do not switch between them.

- **What they have to do is shown together:** My Work, the jobs on Home, policies and SOPs to sign, the team, and whom they may give a job to. Each line names its company. My Work and My Team have a dropdown to look at one company. A job is done, given and scored under the record it belongs to, and a notification opens it whatever its company.
- **Pay, leave, attendance, claims, documents, tax and exit belong to one employment.** Whoever has two real employments chooses the company in a dropdown on these pages and forms. A virtual record has none of these and is not offered, so somebody with one real record sees no dropdown there.
- **User Permissions** (`hr/hr_logins.py`): ERPNext keeps a login to its Employee record and the company. A person with several records is kept to all of them or to none. HR User, HR Manager and System Manager are kept to companies only, never to their own record.

