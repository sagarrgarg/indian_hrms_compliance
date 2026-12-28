import { createResource, call } from "frappe-ui"
import { reactive } from "vue"
import { employeeResource } from "./employee"
import { forgetCachedData } from "./cache"

// All Active Employee records linked to the logged-in user, one in each company.
export const myEmployees = createResource({
	url: "indian_hrms_compliance.api.get_my_employees",
	cache: "indian_hrms_compliance:my_employees",
	auto: false,
})

// Another employment for the pages about pay, leave, attendance and claims, on the page the
// person is on. It loads again, so that nothing of the other employment stays on it.
export async function setActiveEmployee(employeeName) {
	await call("indian_hrms_compliance.api.set_active_employee", {
		employee: employeeName,
	})
	// Clear the cached single-employee context so it refetches on reload.
	employeeResource.reset()
	await forgetCachedData()
	window.location.reload()
}

// Name and photo by employee, asked for those that are on the page: {name: {employee_name, image}}
const cards = reactive({})
const asked = new Set()
let wanted = []
let timer = null

async function fetchCards() {
	const employees = wanted
	wanted = []
	timer = null
	try {
		const rows = await call("indian_hrms_compliance.api.get_employee_cards", { employees })
		rows.forEach((row) => (cards[row.name] = row))
	} catch (error) {
		employees.forEach((name) => asked.delete(name)) // the next page asks again
	}
}

/** Undefined until the server has answered, and for whom the user may not see. */
export function getEmployeeInfo(employeeID) {
	const name = employeeID || employeeResource.data?.name
	if (name && !asked.has(name)) {
		asked.add(name)
		wanted.push(name)
		timer = timer || setTimeout(fetchCards, 50)
	}
	return cards[name]
}
