import { computed, reactive } from "vue"
import { createResource, call } from "frappe-ui"
import { userResource } from "./user"
import { employeeResource } from "./employee"
import router from "@/router"
import { forgetCachedData } from "./cache"

export function sessionUser() {
	let cookies = new URLSearchParams(document.cookie.split("; ").join("&"))
	let _sessionUser = cookies.get("user_id")
	if (_sessionUser === "Guest") {
		_sessionUser = null
	}
	return _sessionUser
}

function handleLogin(response) {
	if (response.message === "Logged In") {
		session.user = sessionUser()
		// Load the app afresh: this page still carries the guest session's CSRF token, and
		// any page rendered for the new session (another tab, the desk) makes the server
		// expect a new one, failing every save here until a reload.
		window.location.replace(router.resolve({ path: "/" }).href)
	}
}

// While the session still stands: this phone gets no more messages of the person who leaves it.
async function stopPush() {
	const stopping = async () => {
		const { teardownNativePush } = await import("@/composables/useNativePush")
		await teardownNativePush()
		await window.frappePushNotification?.disableNotification()
	}
	// without a network nobody waits longer than this to log out
	const enough = new Promise((resolve) => setTimeout(resolve, 4000))
	await Promise.race([stopping().catch(() => {}), enough])
}

export const session = reactive({
	login: async (email, password) => {
		const response = await call("login", { usr: email, pwd: password })
		handleLogin(response)
		return response
	},
	otp: async (tmp_id, otp) => {
		const response = await call("login", { tmp_id, otp })
		handleLogin(response)
		return response
	},
	logout: createResource({
		url: "logout",
		validate: stopPush, // awaited before the request
		async onSuccess() {
			userResource.reset()
			employeeResource.reset()
			await forgetCachedData()

			session.user = sessionUser()
			router.replace({ name: "Login" })
			window.location.reload()
		},
	}),
	user: sessionUser(),
	isLoggedIn: computed(() => !!session.user),
})
