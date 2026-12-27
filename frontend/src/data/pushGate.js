import { computed, ref } from "vue"
import { createResource } from "frappe-ui"

import { devicePlatform } from "@/composables/location"
import { session } from "@/data/session"
import { isPushOff } from "@/utils/pushChoice"
import { pushGate } from "@/utils/pushGate"

// Not in data/notifications.js: that one needs the user, and this is loaded on the login page too.
const rules = createResource({
	url: "indian_hrms_compliance.hr.push.get_rules",
	cache: "indian_hrms_compliance:push_rules",
})

/** Called by main.js: this file loads before the app knows how to ask the server. Logging in loads
 * the app afresh, so the login page has no need of the rules. */
export const loadPushRules = () => rules.fetch()

const readPermission = () => window.Notification?.permission
const permission = ref(readPermission())

/** After asking, and when the user comes back from the settings of the phone. */
export const refreshPushPermission = () => (permission.value = readPermission())

export const siteHasPush = computed(() =>
	Boolean(window.frappe?.boot?.push_relay_server_url && rules.data?.enabled)
)

/** HR Settings: the app opens only with its notifications allowed. */
export const isPushCompulsory = computed(() => Boolean(rules.data?.compulsory))

/** Turned off by the user in Settings, where that is theirs to choose. */
export async function isTurnedOff() {
	if (!isPushOff(session.user)) return false
	try {
		await rules.promise
	} catch {
		// no answer: what the phone keeps
	}
	return !isPushCompulsory.value
}

/** What components/PushGate.vue shows; null when the app may be used. */
export const pushGateState = computed(() =>
	pushGate({
		loggedIn: session.isLoggedIn,
		siteHasPush: siteHasPush.value,
		compulsory: isPushCompulsory.value,
		secure: window.isSecureContext,
		permission: permission.value,
		platform: devicePlatform(),
		agent: navigator.userAgent,
	})
)
