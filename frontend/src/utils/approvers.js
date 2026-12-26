import { __ } from "@/plugins/translationsPlugin"

/**
 * The choices of an approver field: the name, and the designation beside it. Never the login.
 * @param {{name: string, full_name?: string, designation?: string, employee?: string}[]} approvers
 *   from the server (hr/request_approvers.py)
 * @param {string} [chosen] who is on the request already, whom HR may have named from outside them
 * @param {string} [chosenName] left out, the field asks for it (data/people.js)
 */
export function approverChoices(approvers, chosen, chosenName) {
	const people = [...(approvers || [])]
	if (chosen && chosenName && !people.some((person) => person.name === chosen)) {
		people.unshift({ name: chosen, full_name: chosenName })
	}
	const alike = (person, other) => person !== other && nameOf(person) === nameOf(other)
	return people.map((person) => {
		// two people of one name: what tells them apart
		const apart = people.some((other) => alike(person, other) && other.designation === person.designation)
			? person.employee
			: people.some((other) => alike(person, other)) && person.designation
		return {
			label: apart ? `${nameOf(person)} (${apart})` : nameOf(person),
			value: person.name,
			description: person.designation || "",
		}
	})
}

const nameOf = (person) => person.full_name || __("Name not available")
