# Flow 6 — Who does which work, and what it scores: KRA, jobs, SOPs, returns and company documents

**Status**: as built, December 2026.
**Replaces**: the assignment part of [Flow 3 v2](03_daily_reporting_kpi_appraisal_v2.md). How a job is approved and what a number is compared with is still described there.
**Read with**: [Flow 4](04_approvals_access_and_exit.md) (who approves what).

---

## The idea

A designation is a title. Two people with the same title can do different work: one files the GST returns, the other enters the bank. So the work hangs on the **KRA**, and a KRA is one piece of work: GST, TDS, Billing, Bank Entry.

| Word | What it is | Where |
|---|---|---|
| KRA | A piece of work of a company, with one accountable person | KRA |
| Job | Something done again and again for a KRA, with its proof: a tick, a photo or file, a number | HRMS Task |
| KPI | A job whose proof is a number with a target | the same HRMS Task |
| SOP | How something is done, step by step, in numbered versions: the work of a KRA, or something done now and then | HRMS Policy, Kind = SOP |
| Who does it | The KRAs of one employee, with weights that add up to 100 | KRA Assignment |
| Usual work | The KRAs a designation may have | Designation, section Work |
| Score | What one employee's month came to, worked out by the program | Monthly Score |

Who does what is written on the KRA Assignment and nowhere else (`hr/work.py`). Giving a KRA to somebody gives them everything that hangs on it.

## KRA Assignment

1. HR drafts it for the employee. **Fill from Designation** puts in the KRAs the designation lists; HR takes off what this person does not do and sets the weights.
2. HR sends it. The roles in **HR Settings > Approvals > Work and Targets** approve it, by default the HR Head. Nobody approves their own work, or an assignment they sent.
3. The employee gets a message and accepts it once. It counts from its From Date whether accepted or not; HR sees who has not accepted.

   **HR Settings > Approvals > Work > When work is approved** can say *Assigned directly* instead: the employee gets a message and reads the work under My Work, with nothing to accept. Nobody's acceptance is filled in for them. An open request disappears when this is chosen. Chosen back, it asks again for the work that was asking before and for what is approved from then on, never for work assigned directly in between. (`hr/work.py: not_accepted`)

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

A job that asks for a number or a file is not done without it. Zero is a number, and is entered in the app. What was handed in stays as it was; the manager opens the job again to have it changed. The doer cannot delete or close a job, or change what was asked.

Whoever has several late jobs gets one message about all of them.

### A job somebody cannot do

In the app a job has two buttons: **Done** and **Can't Do**. The second asks for the reason and goes to the manager, or to the HR Head where there is no manager. The job stays with the employee until the manager decides, in the approvals of the app:

- **Give to Someone Else**: to anybody under them, or to themselves.
- **Not Needed**: the job is Closed. It counts for nobody.
- **Has to Be Done**: back to the employee, with what the manager wrote.

Without a decision it is missed like any other. A manager can give away any open job of the people under them without being asked, and HR any job but their own. Nobody closes their own job. (`hr/task_moves.py`)

## My Work, in the app

One page has everything: the work to accept, the returns and documents to file or renew within 30 days, the jobs of today and those that are late, the score of the month, and for a manager the notes still to write. A return is filed and a document renewed there, with the same rules as on the form.

### Messages about a job

What the app says about a job (given, due soon, late, sent back, not needed) is also on the bell of the desk, for users who have one. It sends no email.

When a job that needs approval is handed in, whoever approves it gets a message, which opens the approvals. Handing it in again before they looked does not send another.

**Push messages** need the phone or browser to be registered with Frappe's relay (`hr/push.py`). The app registers it again each time it opens, once the user has allowed notifications (and has not turned them off, where that is allowed). A registration counts only when the relay says it took it. HR finds who was never registered in the report **Employees Without App Notifications**; it does not show who was registered once and lost it since. A message the relay does not take is in the Error Log.

**Notifications are compulsory** while HR Settings > General > Notifications required in the app is ticked (it is, unless HR Settings says otherwise) and the site has push turned on: the app does not open until they are allowed, and shows how to undo a refusal. On an iPhone or iPad the app has to be on the Home Screen first. A device that can never have them (iOS before 16.4, for example) is let in; its user stays in the report. When it is not ticked, the app asks, and the user may say no or turn them off in the app's Settings.

## The score of a month

Nobody rates by hand. The score of a KRA is the average of what is measured in it (`hr/scores.py`):

| Measure | Its score |
|---|---|
| Each job with a number | The part of the target reached, at most 100%. A number not given costs its part |
| All other jobs together | Done, of those that fell due |
| All returns and renewals together | Filed by the due date, of those that fell due |

The month is the KRA scores by weight. A KRA of which nothing fell due is left out. Weights that changed within the month count by days. What waits for the manager's check, was not needed, or is not due yet counts neither way. A return counts for whoever had it when it fell due.

- The employee sees the running month in the app, with what makes it up.
- On the 5th it is fixed as a Monthly Score. Later changes do not rewrite it.
- The manager writes one line on it. That is the whole monthly review.
- When something was wrong with it, a role of **HR Settings > Approvals > Work and Targets** has it worked out again, with the reason. What it was before stays in the comments. Nobody does this for themselves.
- It has no effect on the salary.

**The year.** An Appraisal takes its KRAs, weights and scores from the months fixed in its cycle, and follows them while it is a draft. The employee writes their reflections and rates nothing. Feedback of others counts half where somebody gave it. Nobody needs an Appraisal Template whose work is on a KRA Assignment. A cycle with Manual Rating stays as it was, and so does an employee without fixed months.

## SOPs

An SOP is kept like a policy: HR drafts it, the HR Manager publishes it, and from then on a change is a new version. The difference is whom it is for. A policy is for everybody of the company; an SOP with a KRA is for whoever holds it. One without a KRA is nobody's task and is looked up in the SOP Library.

- **New SOP** on the KRA starts one. It has steps, or text, or a PDF. The company is that of the KRA.
- Whoever holds the KRA is asked in the app to read and sign it. Whoever gets the KRA later is asked then. Whoever hands it over is not asked any more; what they have signed stays.
- A job can name the SOP it follows. The app shows its steps inside the job, to be ticked off. The ticks are for the doer; the proof is what the job asks for.
- A new version takes the place of the old one in the jobs on the day it takes effect, and the holders sign it afresh. A retired SOP leaves the jobs.
- **Kept Up to Date By** names who maintains it, and can be changed after publishing.
- Joiners get the policies of the company on their first day, and the SOPs with their KRAs.

### The SOP Library

For what is done now and then: entering the bill of an import, renewing a bank guarantee, what HR does when somebody resigns. Such an SOP has no KRA, gives nobody a task and counts for no score.

- **Who Can See It** is everybody in the company, or chosen departments (with those below them), designations and employees, in any mix. HR, whoever keeps it up to date and whoever holds its KRA always see it. Nobody else finds it, not in the app, the desk or a search. It can be changed after publishing, and it counts for an SOP with a KRA as well.
- **Topic** is the heading it is listed under. **Search Words** are other words people use for it.
- A step can have a picture or file, and a link to the screen it is done on.
- The **SOP Library** tile in the app, and the shortcut of the same name on the desk, show the versions in force. The search looks in the name, topic, search words, steps and text, but not inside attached files. It allows for spelling mistakes and for a word too many, and puts the best fit first.
- **Something is wrong or missing** under an SOP sends a line to whoever keeps it, or to the HR Managers where nobody does. It stays on the SOP as a comment.
- Nobody signs it, unless **Requires Acknowledgement** is ticked: then everybody who can see it does.
- The head of a department drafts SOPs for their own company, and new versions of those they keep or that are shown to their department. The HR Manager is told, and publishes.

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

A row follows the return, challan or report it is linked to. Once filed it stays filed, also when another draft of the same period is saved; it opens again only when its own return is reopened. The one row of Form 16 is filed when everybody tax was deducted from in the year has an issued Form 16.

The usual due dates of the kinds are starting values. HR checks them once against the portals. Kinds without a date in the list, such as DPT-3, MSME-1 and the returns for tax collected at source, wait for HR to enter one.

A late return costs what its Compliance Return Definition says: a rate per year, an amount per day, or both.

## What was there before

The patch `work_by_kra`:

- gives every existing job Who Does It = By Rule, so it goes on as it was. Change it to KRA Holders once the KRA is given to somebody;
- turns the proof types Form and Approval Only into a tick, the second with the manager's check;
- lists on each designation the KRAs of its Appraisal Template and those it was named the owner of;
- removes Department Default KRA, which nothing read. A site that has rows in it keeps them.

The patch `compliance_and_documents` turns the fixed list of returns into Compliance Types with the same names, keeps the person written on an open return, and lets employees read the returns they look after.

The patch `monthly_score_replaces_kpi_snapshot` takes away the weekly KPI Snapshot, which only the app showed. Its table stays in the database. Splitting the head's job into parts is gone as well: a job is given to somebody. Jobs that are split already still finish when their parts do.

The patch `playbook_becomes_sop` carries every Playbook over as an SOP with its steps, copy and comments, and puts it into the jobs that had it. A playbook without a company, used in several, becomes one SOP in each. Nobody is asked to sign what they already work by; the next version asks them. An SOP whose KRA could not be told has an empty KRA: a new version of it asks for a KRA or for who can see it.

## Setting it up

1. One KRA for each piece of work, with its accountable person. Start with one department.
2. The jobs of each KRA, and its SOP where there is one.
3. On the Designation, the KRAs its people may have. Give a weight only where everybody of the designation does that work.
4. Draft KRA Assignments, correct each one, send, approve.
5. The employees accept (unless work is assigned directly), and sign the SOPs of their KRAs.
6. On each KRA, the returns and documents it handles. Enter the documents with their dates.

The HR Command Centre shows what is missing: assignments waiting for approval, employees whose work is not written down, work not accepted after a week, and returns and renewals nobody looks after.
