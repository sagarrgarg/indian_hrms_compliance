// Whether the user turned push messages off in the Settings of the app. Kept on the phone and for
// each user of it: logging out stops the messages too, but is no such choice.
const key = (user) => `ihc-push-off:${user}`

export const isPushOff = (user) => Boolean(window.localStorage.getItem(key(user)))

export function rememberPushChoice(user, on) {
	if (on) window.localStorage.removeItem(key(user))
	else window.localStorage.setItem(key(user), "1")
}
