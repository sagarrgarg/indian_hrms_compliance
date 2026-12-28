# Flow 8 — The HRMS and each company's own ERP

**Status**: first version, December 2026. Everything is off until somebody switches it on, company by company.
**Code**: `indian_hrms_compliance/erp_sync/` here, and the app **HRMS Client** on each ERP.

---

## The idea

The HRMS is the master for people and pay. Each company keeps its accounts in its own ERPNext site. Three things pass between the two, and the HRMS decides for each company which:

| What | Direction | Becomes |
|---|---|---|
| Salary | HRMS to ERP | One **HRMS Payroll** for each Payroll Entry, with one submitted Journal Entry |
| Attendance | ERP to HRMS | Employee Checkin |
| Expense claims | both | One Expense Claim here, approved here; booked and paid in the ERP |

The ERP always makes the call, every five minutes, so it need not be reachable from outside.

## Connecting

1. HRMS: save **ERP Sync Settings** with the address of the HRMS. Add an **ERP Connection** with the address of the ERP.
2. ERP: enter both addresses in **HRMS Client Settings**, save, press **Connect**.
3. HRMS: open the ERP Connection, press **Approve** and type the site code that the ERP shows. This is what proves that the right site asked.
4. HRMS: make an **ERP Company Link** for each company, with everything off. Press **Sync Now** on the ERP; its accounts, cost centres and employees can then be chosen.

Each site has its own key pair and shares only the public half. Every request is signed over its address, time, a number used once and its content; every answer is signed too. Whoever is not let in always gets the same answer, and the reason is in **ERP Sync Refusal**. There are no logins and no shared passwords.

## Names

Accounts and cost centres match when they have the same name on both sides, the company's abbreviation left out. Any other pair is confirmed by a person on the ERP Company Link. A likely name is offered and never used by itself. The page shows in red what has no match, belongs to another company, is a group, is disabled or has a type that does not fit. The same page asks for a dimension the ERP wants on every entry.

Employees are never matched by themselves. **Suggest Pairs** fills in likely ones; they count once saved.

## Salary

- **Send Salary to the ERP** on the link asks for a start date. It is refused while a name has no match or the ERP has not called within the hour. Older payrolls are not sent.
- The HRMS goes on booking salary in its own ledger. The same payroll then stands in both, so **never add the two together**: the books of the company are those in its ERP. The link compares every payroll, read from both ledgers.
- What is sent is what the slips booked, added up by account. No names and no amount of one person.
- A payroll with fewer slips than the number on the link (3) waits for **Send Anyway**, because its totals tell what those people earn. So does one where a slip is missing or a loan is repaid.
- Cancelled here, it is cancelled there. If a slip changes afterwards, the payroll is taken back and sent again.
- A closed or frozen period in the ERP is never forced. The entry is held with the reason on both sides until somebody presses **Retry**.
- A slip made outside a Payroll Entry, as for a final settlement, is one person's pay and is not sent.

## Attendance

An app on the ERP hands over each punch with `hrms_client.attendance.add_checkin`. It becomes an Employee Checkin; shifts, corrections and approvals are as with a punch machine. The same punch counts once. One that comes after the day was paid is kept, marked, and changes neither the attendance nor the slip.

## Expense claims

- Started in the ERP (**HRMS Expense Claim**) it arrives as a draft with the employee's usual approver. Until it is decided it can be changed or withdrawn there, unless somebody changed it here.
- It is approved or rejected here only. Nothing the ERP sends can decide it, and nobody approves their own.
- Approved, it is booked in the ERP at once, at the approved amount, and paid there with a Payment Entry. What is paid comes back.
- It cannot be paid here as well, and a final settlement leaves it out.
- With a payment on it, it cannot be cancelled until that payment is cancelled in the ERP.
- Not supported yet, and stopped with a message on approval: a claim set off against an advance, one with tax lines, one marked as paid already.
- The HRMS goes on booking claims in its own ledger too. The payment is only in the ERP, so here the claim stays owed in the ledger.

## When something goes wrong

**ERP Sync Message** here and **HRMS Message** in the ERP hold every entry with its content, its state and the reason in plain words. What waits is sent when the other side is back. What was refused has a **Retry** button.
