import { createApp } from "vue"
import App from "./App.vue"
import router from "./router"
import { initSocket } from "./socket"

import {
	Button,
	Input,
	setConfig,
	frappeRequest,
	resourcesPlugin,
	FormControl,
} from "frappe-ui"
import { __ as translate, translationsPlugin } from "./plugins/translationsPlugin.js"
import { showError } from "@/utils/toasts"
import EmptyState from "@/components/EmptyState.vue"

import { IonicVue } from "@ionic/vue"

import { session } from "@/data/session"
import { userResource } from "@/data/user"
import { employeeResource } from "@/data/employee"

import dayjs from "@/utils/dayjs"
import { request } from "@/utils/request"
import getIonicConfig from "@/utils/ionicConfig"

import FrappePushNotification from "../public/frappe-push-notification"
import { isTurnedOff, loadPushRules } from "@/data/pushGate"

/* Core CSS required for Ionic components to work properly */
import "@ionic/vue/css/core.css"

/* Theme variables */
import "./theme/variables.css"

import "./main.css"

const app = createApp(App)
const socket = initSocket()

setConfig("resourceFetcher", request)
app.use(resourcesPlugin)
app.use(translationsPlugin)

app.component("Button", Button)
app.component("Input", Input)
app.component("FormControl", FormControl)
app.component("EmptyState", EmptyState)

app.use(router)
app.use(IonicVue, getIonicConfig())

if (session?.isLoggedIn && !employeeResource?.data) {
	employeeResource.reload()
}

app.provide("$session", session)
app.provide("$user", userResource)
app.provide("$employee", employeeResource)
app.provide("$socket", socket)
app.provide("$dayjs", dayjs)

const registerServiceWorker = async () => {
	// "hrms" is the project name on the Frappe push-notification relay
	// (push-notification-relay.frappe.cloud). The relay keys Firebase + VAPID
	// config off this name; "indian_hrms_compliance" is not on the allowlist.
	// Keep this in sync with hr/doctype/pwa_notification/pwa_notification.py.
	window.frappePushNotification = new FrappePushNotification("hrms")

	if ("serviceWorker" in navigator) {
		let serviceWorkerURL = "/assets/indian_hrms_compliance/frontend/sw.js"
		let config = ""

		if (window.frappe?.boot?.push_relay_server_url) {
			try {
				config = await window.frappePushNotification.fetchWebConfig()
				serviceWorkerURL = `${serviceWorkerURL}?config=${encodeURIComponent(
					JSON.stringify(config)
				)}`
			} catch (err) {
				console.error("Failed to fetch FCM config", err)
			}
		}

		navigator.serviceWorker
			.register(serviceWorkerURL, {
				type: "classic",
			})
			.then((registration) => {
				if (config) {
					window.frappePushNotification.initialize(registration).then(async () => {
						if (!session.isLoggedIn || (await isTurnedOff())) return
						return window.frappePushNotification.refreshRegistration()
					}).catch((err) => {
						console.error("Push registration was not refreshed", err)
					})
				}
			})
			.catch((err) => {
				console.error("Failed to register service worker", err)
			})
	} else {
		console.error("Service worker not enabled/supported by the browser")
	}
}

router.isReady().then(async () => {
	if (import.meta.env.DEV) {
		await frappeRequest({
			url: "/api/method/indian_hrms_compliance.www.indian_hrms_compliance.get_context_for_dev",
		}).then(async (values) => {
			if (!window.frappe) window.frappe = {}
			window.frappe.boot = values
		})
	}

	translationsPlugin.load()

	const boot = window.frappe?.boot
	if (boot?.lang) document.documentElement.lang = boot.lang
	document.documentElement.dir = boot?.layout_direction || "ltr"
	// without an answer the phone goes by what it keeps from before
	if (session.isLoggedIn) loadPushRules()?.catch?.(() => {})
	registerServiceWorker()
	app.mount("#app")
})

/** The employee of the session; what the phone keeps when the server cannot be reached. */
async function currentEmployee() {
	try {
		// a request that failed is made again by the next page
		await (employeeResource.error ? employeeResource.reload() : employeeResource.promise)
	} catch (error) {
		if (!employeeResource.data && !isLoggedOutError(error)) throw error
	}
	return employeeResource.data
}

const isLoggedOutError = (error) =>
	["AuthenticationError", "SessionExpired", "PermissionError", "CSRFTokenError"].includes(error?.exc_type)

// whether the session still stands is asked once a minute, not before every page
const SESSION_CHECK = 60 * 1000
let checkedOn = 0

router.beforeEach(async (to, _, next) => {
	let isLoggedIn = session.isLoggedIn

	try {
		if (isLoggedIn && Date.now() - checkedOn > SESSION_CHECK) {
			await userResource.reload()
			checkedOn = Date.now()
		}
	} catch (error) {
		// Only the server ends a session. Without a network the person stays logged in and
		// sees what the phone keeps.
		if (isLoggedOutError(error)) isLoggedIn = false
	}

	if (!isLoggedIn) {
		// password reset page is outside the PWA scope
		if (to.path === "/update-password") {
			return next(false)
		} else if (!["Login", "ForgotPassword"].includes(to.name)) {
			return next({ name: "Login" })
		}
	}

	if (isLoggedIn && to.name !== "InvalidEmployee") {
		let employee
		try {
			employee = await currentEmployee()
		} catch (error) {
			showError(translate("The server cannot be reached. Try again."))
			return next(false)
		}
		// user should be an employee to access the app
		// since all views are employee specific
		if (!employee || employee.user_id !== userResource.data?.name) {
			next({ name: "InvalidEmployee" })
		} else if (["Login", "ForgotPassword"].includes(to.name)) {
			next({ name: "Home" })
		} else {
			next()
		}
	} else {
		next()
	}
})
