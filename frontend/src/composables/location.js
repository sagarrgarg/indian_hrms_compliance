import { ref } from "vue"

import { isNativeApp } from "@/composables/useNativePush"

/**
 * Where the browser stands on giving this app the phone's location:
 *   granted      allowed
 *   prompt       not asked yet, or asked every time
 *   denied       refused before; the browser no longer asks, only its own settings undo it
 *   unknown      the browser does not say (older Safari): asking is the only way to know
 *   unsupported  no location in this browser
 *   insecure     the page is not on https, so the browser gives none
 */
export const locationState = ref("unknown")

let permission = null

export async function readLocationState() {
	if (!window.isSecureContext) {
		locationState.value = "insecure"
	} else if (!navigator.geolocation) {
		locationState.value = "unsupported"
	} else {
		try {
			if (!permission) {
				permission = await navigator.permissions.query({ name: "geolocation" })
				permission.onchange = () => (locationState.value = permission.state)
			}
			locationState.value = permission.state
		} catch {
			// no Permissions API: keep what asking told us
		}
	}
	return locationState.value
}

const DENIED = 1

function ask(options) {
	return new Promise((resolve, reject) =>
		navigator.geolocation.getCurrentPosition(resolve, reject, options)
	)
}

/** The position now; the browser asks the person if it has to. Rejects with a `reason` of
 * insecure, unsupported, denied or unavailable. */
export async function getPosition() {
	const state = await readLocationState()
	if (state === "insecure" || state === "unsupported") throw { reason: state }
	try {
		let position
		try {
			position = await ask({ enableHighAccuracy: true, timeout: 15000, maximumAge: 0 })
		} catch (error) {
			if (error.code === DENIED) throw error
			// no satellite fix indoors: the network position will do
			position = await ask({ enableHighAccuracy: false, timeout: 15000, maximumAge: 60000 })
		}
		locationState.value = "granted"
		return position
	} catch (error) {
		if (error.code === DENIED) {
			locationState.value = "denied"
			throw { reason: "denied" }
		}
		throw { reason: "unavailable" }
	}
}

export function devicePlatform() {
	const agent = navigator.userAgent
	const installed =
		window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone === true
	// an iPad calls itself a Mac, but has a touch screen
	const apple = /iPad|iPhone|iPod/.test(agent) || (/Mac/.test(agent) && navigator.maxTouchPoints > 1)
	const android = /Android/.test(agent)
	if (isNativeApp()) return apple ? "iphone-app" : "android-app"
	if (apple) return installed ? "iphone-installed" : "iphone-browser"
	if (android) return installed ? "android-installed" : "android-browser"
	return "computer"
}
