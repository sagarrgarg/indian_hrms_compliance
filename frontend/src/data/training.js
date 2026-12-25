import { createResource } from "frappe-ui"

import dayjs from "@/utils/dayjs"

export const myTraining = createResource({
	url: "indian_hrms_compliance.api.training.get_my_training",
	auto: true,
	cache: "indian_hrms_compliance:my_training",
})

/** "Tue, 5 Jan 2027, 10:00 AM to 1:00 PM"; both dates when it runs over days. */
export function trainingTime(training, __) {
	const start = dayjs(training.start_time)
	const end = dayjs(training.end_time)
	const day = "ddd, D MMM YYYY, h:mm A"
	return __("{0} to {1}", [
		start.format(day),
		end.format(start.isSame(end, "day") ? "h:mm A" : day),
	])
}

/** The word beside a training, and its colour. */
export function trainingBadge(training, __) {
	if (training.event_status === "Cancelled") return { label: __("Cancelled"), color: "medium" }
	if (training.can_give_feedback) return { label: __("Give Feedback"), color: "warning" }
	if (training.attendance === "Absent") return { label: __("Missed"), color: "danger" }
	if (training.attendance === "Present") return { label: __("Attended"), color: "success" }
	if (training.is_over) return { label: __("Over"), color: "medium" }
	return training.is_mandatory
		? { label: __("Compulsory"), color: "danger" }
		: { label: __("Optional"), color: "medium" }
}
