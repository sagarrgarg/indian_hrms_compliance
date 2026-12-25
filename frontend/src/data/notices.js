import { createResource } from "frappe-ui"

export const notices = createResource({
	url: "indian_hrms_compliance.api.notices.get_notices",
	auto: true,
	cache: "indian_hrms_compliance:notices",
})
