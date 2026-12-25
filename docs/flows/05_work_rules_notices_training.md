# Flow 5 — Work rules by state, notice board and training

**Status**: as built, December 2026.
**Read with**: [Flow 1](01_employee_master.md) (branch and leave policy of an employee) and [Flow 4](04_approvals_access_and_exit.md) (who approves pay).

---

## Work rules by state

When overtime starts, how much of it a quarter may hold, what work on a weekly off earns, and which leave a person gets differ from state to state. The figures are kept on the **Indian State**, in the section Overtime, Weekly Off and Leave. They reach an employee through the **State of their Branch** (`hr/state_rules.py`).

| Field on Indian State | What it does | Blank |
|---|---|---|
| Overtime After (hours a day) | Hours of a day over this are overtime | HR Settings |
| Overtime After (hours a week) | Hours of a week over this are overtime | HR Settings |
| Most Overtime in a Quarter (hours) | The register names whoever is over it; nothing is stopped | HR Settings |
| Work on a Weekly Off Earns | Day Off Only, or Double Pay and a Day Off | Day Off Only |
| Leave Policy | Given to new joiners and at the start of a leave year | The company's |
| Where These Figures Come From | The rule and its date, for whoever checks the figures | |

- Only the Branch counts. Professional tax also falls back on the address of the branch or the company; pay for overtime does not, so nothing here applies until HR sets the State on the Branch. The Command Centre lists branches in use without one.
- The figures are used from the day they are entered, also for a past period that is worked out again. Overtime already paid is not changed.

### Reported, not paid

**Pay Overtime and Weekly-off Work** in HR Settings is off by default. The Time and Overtime Register then shows the hours, the days off owed and who is over the quarter limit, and nothing more: there is no Create Overtime Pay button, the server refuses the call, and nobody is stopped from working or punching. What HR decides to pay goes through an Additional Salary by hand.

A System Manager switches it on when the company is ready to pay from the register.

### What is filled in

The patch `state_work_rules_of_2026` fills only fields that are empty, so a figure HR changed stays.

| State | Overtime over | Quarter | Work on a weekly off | Basis |
|---|---|---|---|---|
| Uttar Pradesh | 8 a day, 48 a week | 115 | Double pay and a day off | Final rules, August 2026 |
| Delhi | 48 a week; the day follows HR Settings | 144 | Double pay and a day off | Final rules, November 2026 |
| Haryana | HR Settings | HR Settings | Day off only | Draft rules only in December 2026 |

The final rules speak of every employee, so the hours of office staff of the branch count as well. If a labour consultant advises otherwise for a state, HR changes the field to Day Off Only.

### Work on a weekly off

- The Time and Overtime Register shows the hours the state pays for in **Weekly-off Hours**, apart from the overtime of working days. They count neither towards the day nor towards the week.
- A full day counts eight hours, or the hours clocked when they are longer. A half day counts half.
- Counted only with punches, or with an attendance request.
- The day off is owed as well, through a Compensatory Leave Request.
- A holiday that is not a weekly off earns another day off and no pay.
- With the switch on, Create Overtime Pay puts overtime and weekly-off hours together on the Overtime component, at the overtime rate, as Additional Salary. It names weekly offs marked present by hand, for HR to check. It is a step HR takes; nothing is paid by itself.

### Leave policy

`leave_policy_for` answers for the joining form, the new employee and the yearly grant: the employee's own policy, else that of the state, else the company's. The policy on a state has to be submitted. A policy chosen by HR on the joining form is kept when the branch changes.

Not covered: unused leave is not carried to the next year. The yearly grant allocates without carry forward, whatever the Leave Type says.

---

## Notice board

**HRMS Notice** is for what people should know. What they have to agree to is an HRMS Policy.

1. HR writes the notice: title, message or attachment, and who it is for. Company, branch and department narrow it; all three blank means everybody. A department includes those below it.
2. The HR Manager submits it. It is then on the Home screen of the employee app, and the people it is for get a notification.
3. It leaves the board after Show Until, or when it is cancelled. Show Until and Keep on Top can be changed after submission, the text cannot: cancel and amend.

- An employee sees only what is for them, in the app, on the desk and as an attachment (`on_the_board`). Somebody employed by two companies sees the notices of both.
- HR limited to certain companies has to choose one.
- The form says how many of the people it is for have read it, and names who has not. People without a login are marked, so that somebody tells them. A notice counts as read when it is opened in the app.

---

## Training in the app

The **Training** page lists an employee's own trainings, coming and over. HR plans them as Training Events, as before.

| When | What the employee gets |
|---|---|
| The event is submitted, or the person is added later | A notification with time and place; the training is under Coming |
| The event is cancelled | A notification |
| The event is Completed | A notification that asks for feedback |
| The Training Result is submitted | Grade, hours and comments on the page |

- Feedback is given once, after the training, by somebody who was there.
- HR marks attendance on the submitted event. The page shows it once the event is Completed, because every row starts as Present.
- Submitting a Training Result completes the event. The status of people who gave feedback stays Feedback Submitted.
- An employee has no access to the Training Event itself, which lists everybody invited (`api/training.py`).
