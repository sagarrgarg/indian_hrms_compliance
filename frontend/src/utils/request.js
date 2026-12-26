import { frappeRequest } from "frappe-ui"

// A page and its parts often ask for the same thing at the same moment. One request answers
// them all. Only for reading, and only for a moment: after something was saved, or a push
// from the server, the question has to be asked again.
const READS = /\.(get|is|are|can)_\w+$|\.search_link$/
const MOMENT = 400 // ms
let running = new Map()

export function askAgain() {
	running = new Map()
}

export function request({ onError, ...options }) {
	// The resource that asks calls its onError itself; frappeRequest would call it two times more,
	// and every message would be there three times.
	if (!READS.test(options.url || "")) {
		return frappeRequest(options).finally(askAgain)
	}

	const key = JSON.stringify([options.url, options.params || null])
	const now = Date.now()
	let same = running.get(key)
	if (!same || now - same.asked > MOMENT) {
		same = { asked: now, answer: frappeRequest(options) }
		running.set(key, same)
	}
	// a copy each: a page changes the rows it gets. The answer was JSON, and older phones know no
	// other way to copy it.
	return same.answer.then((data) => (data === undefined ? data : JSON.parse(JSON.stringify(data))))
}
