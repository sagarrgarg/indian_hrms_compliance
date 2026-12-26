import { createResource } from "frappe-ui"
import { employeeResource } from "./employee"

import dayjs from "@/utils/dayjs"

const transformLeaveData = (data) => {
	return data.map((leave) => {
		leave.leave_dates = getLeaveDates(leave)
		leave.doctype = "Leave Application"
		return leave
	})
}

export const getLeaveDates = (leave) => {
	if (leave.from_date == leave.to_date)
		return dayjs(leave.from_date).format("D MMM")
	else
		return `${dayjs(leave.from_date).format("D MMM")} - ${dayjs(
			leave.to_date
		).format("D MMM")}`
}

// an approver's decision on a draft is not final until submission, so show that it is still a draft
export const getLeaveStatus = (leave) => {
	if (!leave.docstatus && ["Approved", "Rejected"].includes(leave.status)) return `${leave.status} & Draft`
	return leave.status
}

let leavesShown = false

export const myLeaves = createResource({
	url: "indian_hrms_compliance.api.get_leave_applications",
	params: {
		employee: employeeResource.data.name,
		limit: 10,
	},
	auto: true,
	cache: "indian_hrms_compliance:my_leaves",
	transform(data) {
		return transformLeaveData(data)
	},
	onSuccess() {
		// the leaves have changed: so has the balance, where it is on the screen
		if (leavesShown && leaveBalance.fetched) leaveBalance.reload()
		leavesShown = true
	},
})

export const teamLeaves = createResource({
	url: "indian_hrms_compliance.api.get_leave_applications",
	params: {
		employee: employeeResource.data.name,
		approver_id: employeeResource.data.user_id,
		for_approval: 1,
		limit: 10,
	},
	auto: true,
	cache: "indian_hrms_compliance:team_leaves",
	transform(data) {
		return transformLeaveData(data)
	},
})

// loaded by the card that shows it, not on every page
export const leaveBalance = createResource({
	url: "indian_hrms_compliance.api.get_leave_balance_map",
	cache: "indian_hrms_compliance:leave_balance",
	transform: (data) => {
		// Calculate balance percentage for each leave type
		return Object.fromEntries(
			Object.entries(data).map(([leave_type, allocation]) => {
				allocation.balance_percentage =
					(allocation.balance_leaves / allocation.allocated_leaves) * 100
				return [leave_type, allocation]
			})
		)
	},
})
