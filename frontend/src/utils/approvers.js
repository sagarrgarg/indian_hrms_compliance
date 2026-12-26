/**
 * The choices of an approver field, by name. Two people of the same name show their login as well.
 * @param {{name: string, full_name?: string}[]} approvers from the server (hr/request_approvers.py)
 * @param {string} [chosen] who is on the request already, whom HR may have named from outside them
 * @param {string} [chosenName]
 */
export function approverChoices(approvers, chosen, chosenName) {
	const people = (approvers || []).map(({ name, full_name }) => ({ name, label: full_name || name }))
	if (chosen && !people.some((person) => person.name === chosen)) {
		people.unshift({ name: chosen, label: chosenName || chosen })
	}
	return people.map(({ name, label }) => ({
		label: people.filter((person) => person.label === label).length > 1 ? `${label} (${name})` : label,
		value: name,
	}))
}
