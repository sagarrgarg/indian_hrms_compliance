# Flow 7 — Pay, professional tax, income tax and payments

**Status**: as built, December 2026.
**Read with**: [Flow 4](04_approvals_access_and_exit.md) (who approves a salary) and [Flow 5](05_work_rules_notices_training.md) (work rules by state, PF and ESIC files).

What the payroll of an Indian company has to get right beyond adding up a structure. Tests: `tests/test_payroll_rules.py`.

---

## The slip

- **A day is paid once.** A slip whose period shares days with another slip of the same person is refused with its number, and a payroll run leaves such a person out. A weekly slip and a monthly one are different pay and do not exclude each other.
- **A raise in the middle of a month** counts from the next slip. What is due for the days before is an Arrear. A salary that starts after the first day of the month makes no slip for that month, except for somebody who joins in it.
- **Leave paid in part** takes off the part that is not paid: a leave type that pays a quarter takes three quarters of a day, half of that for a half day.
- **Additional Salary.** Two that overwrite the same component in one month are refused. A recurring one that ends on the last working day of a leaver is paid with the last slip.
- **Arrear.** Lower amounts are set off against higher ones, so pay that only moved from one component to another is not paid twice. When the total went down there is no arrear.
- **An Employee Advance recovered from salary** is deducted only as far as it is still open. What was claimed as expenses, returned in cash or deducted since the recovery was planned is not taken again. The deduction is booked on the account the advance was paid from, whatever account the Salary Component names.
- **Payroll Correction.** Gives back the unpaid days of a month, for what the row itself lost and for what it lost because Basic came down: an allowance worked on Basic by formula, with its own "Depends on Payment Days" off, is given back too.
- **A box a structure row leaves unset** ("Depends on Payment Days", "Do Not Include in Total", "Do Not Include in Accounting Entries") is that of its component. The desk form always filled it; a structure made over the API or by code gets it now too.
- **Previews.** Preview CTC, Preview Salary and the pay of a Job Offer are worked out by the same code: the functions of the payslip (also `min` and `max`), formulas on several lines, and rows marked "Do Not Include in Total" outside gross, deductions and net.
- **Minimum wage and ESI** are checked when a salary is assigned, on the pay of that person, because a structure alone has no amount.

## Professional tax and welfare fund

The slabs are on the **Indian State**, by gender and with the date from which they count. `overrides/state_statutory.py` works out what a slip takes; the return expects the same through `pt_return_generator.expected_for_slips`.

| Rule | How |
|---|---|
| A rate that is revised | New rows with their Effective From, also for one gender alone. Where men and women get the same slabs from now on, the old rows need an Effective To |
| A move to another state | Each state taxes the pay earned in it |
| Two slips in a month | Taxed on the pay of the month. The second slip takes the rest |
| Half-yearly states (Kerala, Tamil Nadu) | On the pay of April to September and of October to March, taken in August and January. A later slip takes the difference when the pay turns out higher. A leaver pays on the last slip |
| Yearly limit | Never more than 2,500 a year |
| Special month (Maharashtra, February) | From the slab of that month |
| Welfare fund | By the state's rate and limit, once a period, also with two slips |

The patch `state_rates_of_2026` moves the figures of Karnataka, Maharashtra, Punjab and Kerala to the rates in force. A record HR has changed is left alone. **Tamil Nadu**: the slabs differ by municipality, so HR enters those of the city.

## Income tax

- **House rent.** The employee declares the monthly rent, and the exemption is the least of the HRA received, the rent above a tenth of the basic pay, and 40% or 50% of the basic pay, for the months with pay. The old line "House Rent Paid (HRA)", which took the whole rent off, is switched off by the patch `house_rent_is_worked_out`. Declarations submitted with it keep it: **HR checks those**.
- **The rebate, its marginal relief and the house rent exemption** follow the country of the company. The country in the System Settings plays no part.
- **Income Tax Computation** shows the tax of the year for everybody: what the submitted slips paid and what those still to come will pay by the structures assigned. It reads the data once for all employees, so it stays quick with many. A month to come knows the months before it: a benefit held back to the end of the year, the yearly cap of the professional tax, a formula on the pay to date.
- **Form 16 and the quarterly return** take the slips of that employer and that year only. Statistical components are no income, and only what may be set off is deducted. The return is Form 138 from April 2026 on, Form 24Q before; the section of a private employer is 1002 there and 92B here.
- **TDS Challan** is made for the tax not deposited yet, so a second one of a quarter holds the rest.
- The two Income Tax Slabs that ship with the app are for every company, and a new salary gets the slab in its own currency.

## Paying

- A Payroll Entry makes slips after it is submitted. Payroll Control submits the run it makes. When a slip fails, the run stays open with the reason.
- While a draft Bank Entry of a run exists, no second one is made, and all payments together cannot exceed the slips.
- The bank files hold what is still to be paid. Once the whole month is paid they show the payments made. A withheld salary is never in them.
- **Salary Withholding** follows the period in which the pay falls due. Releasing one month leaves the others withheld.
