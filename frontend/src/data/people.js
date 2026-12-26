import { call } from "frappe-ui"
import { reactive } from "vue"

// {login: {full_name, designation, image}} as the server gave them
const people = reactive({})
const asked = new Set()

/** Whose login it is, by name and designation; undefined until the server has answered. */
export function personOf(login) {
	if (login && !asked.has(login)) {
		asked.add(login)
		call("indian_hrms_compliance.api.get_person", { user: login })
			.then((person) => (people[login] = person || {}))
			.catch(() => asked.delete(login)) // the next form that needs it asks again
	}
	return people[login]
}
