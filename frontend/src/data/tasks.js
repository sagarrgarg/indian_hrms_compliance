import { createResource } from "frappe-ui"

export const myTaskSummary = createResource({
	url: "indian_hrms_compliance.api.get_my_task_summary",
	auto: true,
	cache: "indian_hrms_compliance:my_task_summary",
})

export const myTasks = createResource({
	url: "indian_hrms_compliance.api.get_my_task_instances",
	auto: true,
	cache: "indian_hrms_compliance:my_tasks",
})

// The My Work page besides the jobs: what to accept, what to file or renew, the
// score of the month, and the notes a manager still has to write.
export const myWork = createResource({
	url: "indian_hrms_compliance.api.my_work.get_my_work",
	auto: true,
	cache: "indian_hrms_compliance:my_work",
})

// Its jobs, in 5 buckets: { summary, today, adhoc, upcoming, overdue, completed_week }.
export const myTasksDashboard = createResource({
	url: "indian_hrms_compliance.api.get_my_tasks_dashboard",
	auto: true,
	cache: "indian_hrms_compliance:my_tasks_dashboard",
})

export const completeTask = createResource({
	url: "indian_hrms_compliance.api.complete_task_instance",
})

export const reopenTask = createResource({
	url: "indian_hrms_compliance.api.reopen_task_instance",
})

export const myTeam = createResource({
	url: "indian_hrms_compliance.api.get_my_team",
	auto: true,
	cache: "indian_hrms_compliance:my_team",
})

export const createTeamTask = createResource({
	url: "indian_hrms_compliance.api.create_team_task",
})

// "I can't do it", with the reason: the manager decides.
export const cannotDo = createResource({
	url: "indian_hrms_compliance.hr.task_moves.cannot_do",
})
