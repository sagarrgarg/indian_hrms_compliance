# Flow 6 — Who does which work: KRA, jobs, SOPs, returns and company documents

**Status**: as built, December 2026.
**Replaces**: the assignment part of [Flow 3 v2](03_daily_reporting_kpi_appraisal_v2.md). How a job is done, approved and measured is still described there.
**Read with**: [Flow 4](04_approvals_access_and_exit.md) (who approves what).

---

## The idea

A designation is a title. Two people with the same title can do different work: one files the GST returns, the other enters the bank. So the work hangs on the **KRA**, and a KRA is one piece of work: GST, TDS, Billing, Bank Entry.

| Word | What it is | Where |
|---|---|---|
| KRA | A piece of work of a company, with one accountable person | KRA |
| Job | Something done again and again for a KRA, with its proof: a tick, a photo or file, a number | HRMS Task |
| KPI | A job whose proof is a number with a target | the same HRMS Task |
| SOP | How the work of a KRA is done, step by step, in numbered versions | HRMS Policy, Kind = SOP |
| Who does it | The KRAs of one employee, with weights that add up to 100 | KRA Assignment |
| Usual work | The KRAs a designation may have | Designation, section Work |

Who does what is written on the KRA Assignment and nowhere else (`hr/work.py`). Giving a KRA to somebody gives them everything that hangs on it.

## KRA Assignment

1. HR drafts it for the employee. **Fill from Designation** puts in the KRAs the designation lists; HR takes off what this person does not do and sets the weights.
2. HR sends it. The roles in **HR Settings > Approvals > Work and Targets** approve it, by default the HR Head. Nobody approves their own work, or an assignment they sent.
3. The employee accepts it once. It counts from its From Date whether accepted or not; HR sees who has not accepted.

Rules:

- The assignment in force on a day is the latest approved one that has started. There is no end date: the next one takes over.
- It cannot start on a day whose scores are fixed. The scores of a month are fixed on the 5th of the next.
- Two people may hold the same KRA. Each gets the jobs.
- **Own Targets** is only for a person whose target differs from the target of the job.
- **Backup on Leave** does the work of that KRA while the employee is on leave. Without one it goes to the reporting manager.
- An empty table takes all work away from the employee.

A new employee whose designation lists KRAs gets a draft by itself. **Draft KRA Assignments** on the Designation drafts one for everybody of the designation who has none.

**Give to Somebody** on the KRA hands a piece of work over: it drafts an assignment for the person who gets it and one for the person who had it, and the other weights keep their proportions. Both are approved as usual.

## Jobs

A job has a name, a KRA, how often, its proof and, for a number, its target. **Who Does It** is one of:

- **KRA Holders** (the default): whoever holds the KRA on the day the job is due.
- **By Rule**: everybody of a department, designation, branch and so on. For work that belongs to no KRA, as a safety check everybody does.

When a KRA changes hands, what was given out and not yet touched moves to the new holder. What somebody has started stays with them.

| Situation | Who gets the job |
|---|---|
| Somebody holds the KRA | They do |
| Somebody held it and left, or it was taken away | The accountable person, until somebody has it again |
| Nobody ever held it | Nobody; HR sees the finding KRA Without Holder |

Each piece of work keeps the target it was given out with, so a new target does not re-score old work.

## SOPs

An SOP is kept like a policy: HR drafts it, the HR Manager publishes it, and from then on a change is a new version. The difference is whom it is for. A policy is for everybody of the company; an SOP is for whoever holds its KRA.

- **New SOP** on the KRA starts one. It has steps, or text, or a PDF. The company is that of the KRA.
- Whoever holds the KRA is asked in the app to read and sign it. Whoever gets the KRA later is asked then. Whoever hands it over is not asked any more; what they have signed stays.
- A job can name the SOP it follows. The app shows its steps inside the job, to be ticked off. The ticks are for the doer; the proof is what the job asks for.
- A new version takes the place of the old one in the jobs on the day it takes effect, and the holders sign it afresh. A retired SOP leaves the jobs.
- **Kept Up to Date By** names who maintains it, and can be changed after publishing.
- Joiners get the policies of the company on their first day, and the SOPs with their KRAs.

## Returns and company documents

Statutory returns and the company's licences, registrations and agreements are work as well, so they hang on the KRA too (`hr/compliance_owner.py`).

| Word | What it is | Where |
|---|---|---|
| Kind | GSTR-3B, PF ECR, Factory Licence, Trademark: a kind of return or of document | Compliance Type |
| Due dates of a return | How often, and when it falls due, for one company | Compliance Return Definition |
| A return to file | One period of one return, with its due date and the person | Compliance Filing |
| A document | One licence or agreement with its number, validity and copy | Company Document |

**To give somebody a kind**: add it to the table Returns and Documents on the KRA. Whoever holds the KRA looks after it from then on. Each kind of a company is in one KRA.

- A KRA that takes on a return gets its due dates from the usual ones of the kind, and a row for every period still to be filed. Where the kind has no usual dates the KRA form shows **Enter its due dates**.
- A return is for whoever holds the KRA on its due date. A late one is for whoever holds it now.
- When the KRA changes hands, everything open moves to the new person, who gets the reminders afresh.
- For one single row HR can write another **Responsible Person**. That stays until HR empties the field or the person loses the login.
- With no KRA for the kind it is the person on the Compliance Return Definition, else HR.

The person sees only what they look after. They cannot change it; they use the buttons:

| Button | On | Who | What it needs |
|---|---|---|---|
| Mark as Filed | Compliance Filing | The person or HR | The acknowledgement number or its copy, and the date |
| Waive | Compliance Filing | HR | The reason |
| Reopen | Compliance Filing | The roles in HR Settings > Approvals > Reopening a Filed Return | The reason. The number and copy are entered again |
| Renewed | Company Document | The person or HR | The new copy and until when it is valid |
| Close | Company Document | The roles in HR Settings > Approvals > Work and Targets | The reason |

### Renewals

- Each kind of document says how many days before the expiry its renewal starts. On that day the document becomes Renewal Due and a row for it comes on the compliance calendar.
- Reminders go out on that day, 60, 30 and 15 days before the expiry, then 7, 3 and 1. HR hears of it in the last week.
- Renewed keeps the old number, dates and copy under Earlier Versions, and files the row.
- A company document is not deleted. Its copy has to be a private file.

### What the figures come from

The usual due dates of the kinds are starting values. HR checks them once against the portals. Kinds without a date in the list, such as DPT-3, MSME-1 and the returns for tax collected at source, wait for HR to enter one.

A late return costs what its Compliance Return Definition says: a rate per year, an amount per day, or both.

## What was there before

The patch `work_by_kra`:

- gives every existing job Who Does It = By Rule, so it goes on as it was. Change it to KRA Holders once the KRA is given to somebody;
- turns the proof types Form and Approval Only into a tick, the second with the manager's check;
- lists on each designation the KRAs of its Appraisal Template and those it was named the owner of;
- removes Department Default KRA, which nothing read. A site that has rows in it keeps them.

The patch `compliance_and_documents` turns the fixed list of returns into Compliance Types with the same names, keeps the person written on an open return, and lets employees read the returns they look after.

The patch `playbook_becomes_sop` carries every Playbook over as an SOP with its steps, copy and comments, and puts it into the jobs that had it. A playbook without a company, used in several, becomes one SOP in each. Nobody is asked to sign what they already work by; the next version asks them. An SOP whose KRA could not be told has an empty KRA: a new version of it asks for one.

## Setting it up

1. One KRA for each piece of work, with its accountable person. Start with one department.
2. The jobs of each KRA, and its SOP where there is one.
3. On the Designation, the KRAs its people may have. Give a weight only where everybody of the designation does that work.
4. Draft KRA Assignments, correct each one, send, approve.
5. The employees accept, and sign the SOPs of their KRAs.
6. On each KRA, the returns and documents it handles. Enter the documents with their dates.
