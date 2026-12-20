// One person's day as the org chart shows it (the desk's organizational_chart.js day_label):
// [text, tone], the tone one of green, orange, blue, red, grey. `s` is a state from the server
// (organizational_chart._today), `__` the app's translate function.
export function dayLabel(s, __) {
	if (!s) return null
	const late = s.late ? __("Late {0}", [s.in]) : null
	switch (s.s) {
		case "in":
			return [late || __("In {0}", [s.in]), s.late ? "orange" : "green"]
		case "out":
			return [__("Left {0}", [s.out]), s.late ? "orange" : "grey"]
		case "present":
			return [
				late || (s.in ? __("Present {0}", [s.in]) : __("Present")),
				s.late ? "orange" : "green",
			]
		case "half":
			return [__("Half day"), "orange"]
		case "leave":
			return [__("On leave"), "blue"]
		case "off":
			return [s.weekly ? __("Weekly off") : __("Holiday"), "grey"]
		case "absent":
			return [__("Absent"), "red"]
		case "not_marked":
			return [__("Not marked"), "red"]
		case "no_shift":
			return [__("No shift"), "red"]
		case "untracked":
			return [__("Not tracked"), "grey"]
		case "not_in": {
			const now = new Date().toTimeString().slice(0, 5)
			if (s.starts && now < s.starts) return [__("Starts {0}", [s.starts]), "grey"]
			return [__("Not in"), "red"]
		}
	}
	return null
}

// Full class strings, so Tailwind keeps them.
export const TONE_CHIP = {
	green: "bg-green-50 text-green-700",
	orange: "bg-orange-50 text-orange-700",
	blue: "bg-blue-50 text-blue-700",
	red: "bg-red-50 text-red-700",
	grey: "bg-gray-100 text-gray-600",
}
