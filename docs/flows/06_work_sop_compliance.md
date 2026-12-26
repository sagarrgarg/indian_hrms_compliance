# Flow 6 — Who does which work: KRA, jobs, targets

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

## What was there before

The patch `work_by_kra`:

- gives every existing job Who Does It = By Rule, so it goes on as it was. Change it to KRA Holders once the KRA is given to somebody;
- turns the proof types Form and Approval Only into a tick, the second with the manager's check;
- lists on each designation the KRAs of its Appraisal Template and those it was named the owner of;
- removes Department Default KRA, which nothing read. A site that has rows in it keeps them.

## Setting it up

1. One KRA for each piece of work, with its accountable person. Start with one department.
2. The jobs of each KRA.
3. On the Designation, the KRAs its people may have. Give a weight only where everybody of the designation does that work.
4. Draft KRA Assignments, correct each one, send, approve.
5. The employees accept.
