// yarn test: the registration for push messages, with the browser, Firebase and the site replaced.
import assert from "node:assert/strict"
import { registerHooks } from "node:module"
import { beforeEach, test } from "node:test"

// what the app gets from packages and from its other files
const STAND_INS = {
	"firebase/app": "export const initializeApp = () => ({})",
	"firebase/messaging": `
		export const getMessaging = () => ({})
		export const onMessage = () => {}
		export const isSupported = async () => true
		export const deleteToken = async () => {}
		export const getToken = async () => world.token`,
}
registerHooks({
	resolve(name, context, next) {
		if (STAND_INS[name]) return { url: `stand-in:${name}`, shortCircuit: true, format: "module" }
		return next(name, context)
	},
	load(url, context, next) {
		if (!url.startsWith("stand-in:")) return next(url, context)
		return { source: STAND_INS[url.slice("stand-in:".length)], format: "module", shortCircuit: true }
	},
})

const WEB_KEY = "firebase_token_hrms"
const SUBSCRIBE = "indian_hrms_compliance.hr.push.subscribe"

const { default: FrappePushNotification } = await (async () => {
	globalThis.window = globalThis
	return import("../public/frappe-push-notification.js")
})()
const { isPushOff, rememberPushChoice } = await import("../src/utils/pushChoice.js")
const { pushGate } = await import("../src/utils/pushGate.js")

const answer = (message, status = 200) => ({ status, json: async () => ({ message }) })

beforeEach(() => {
	const kept = new Map()
	globalThis.localStorage = {
		getItem: (key) => (kept.has(key) ? kept.get(key) : null),
		setItem: (key, value) => kept.set(key, String(value)),
		removeItem: (key) => kept.delete(key),
	}
	globalThis.Notification = {
		permission: "granted",
		requestPermission: async () => Notification.permission,
	}
	globalThis.world = { token: "T1", calls: [], reply: { success: true } }
	globalThis.fetch = async (url, options) => {
		world.calls.push([url, options])
		if (world.reply instanceof Error) throw world.reply
		return answer(world.reply, world.status)
	}
	globalThis.csrf_token = "CSRF"
	console.warn = console.error = console.info = () => {}
})

function browser() {
	const push = new FrappePushNotification("hrms")
	push.initialized = true
	push.vapidPublicKey = "KEY"
	return push
}
const subscribed = () => world.calls.filter(([url]) => url.endsWith(SUBSCRIBE))

// ---------------------------------------------------------------- the browser
test("the app registers again as it opens, though the token is the same", async () => {
	localStorage.setItem(WEB_KEY, "T1")
	assert.equal(await browser().refreshRegistration(), true)
	const [[, options]] = subscribed()
	assert.equal(options.method, "POST")
	assert.equal(options.headers["X-Frappe-CSRF-Token"], "CSRF")
	assert.deepEqual(JSON.parse(options.body), { fcm_token: "T1" })
})

test("a phone that lost what it saved registers again too", async () => {
	await browser().refreshRegistration()
	assert.equal(localStorage.getItem(WEB_KEY), "T1")
})

test("without the permission nothing is asked and nothing sent", async () => {
	for (const permission of ["default", "denied"]) {
		Notification.permission = permission
		Notification.requestPermission = () => assert.fail("asked")
		assert.equal(await browser().refreshRegistration(), false)
	}
	assert.equal(world.calls.length, 0)
})

test("an old token is taken back before the new one is registered", async () => {
	localStorage.setItem(WEB_KEY, "T0")
	await browser().refreshRegistration()
	assert.match(world.calls[0][0], /push_notification\.unsubscribe\?fcm_token=T0/)
	assert.equal(localStorage.getItem(WEB_KEY), "T1")
})

test("a refusal with HTTP 200 is no registration", async () => {
	localStorage.setItem(WEB_KEY, "T1")
	for (const reply of [{ success: false, message: "no" }, undefined, { success: "true" }]) {
		world.reply = reply
		const push = browser()
		assert.equal(await push.registerTokenHandler("T1"), false)
		await assert.rejects(push.enableNotification(), /Failed to subscribe/)
		assert.equal(localStorage.getItem(WEB_KEY), null)
		assert.equal(push.token, null)
	}
})

test("without an answer what was saved stays", async () => {
	localStorage.setItem(WEB_KEY, "T1")
	world.reply = new Error("offline")
	await assert.rejects(browser().refreshRegistration())
	world.reply = { success: true }
	world.status = 500
	await assert.rejects(browser().refreshRegistration())
	assert.equal(localStorage.getItem(WEB_KEY), "T1")
})

// ------------------------------------------------ compulsory, before the app opens
const IPHONE = (os) => `Mozilla/5.0 (iPhone; CPU iPhone OS ${os} like Mac OS X) AppleWebKit/605.1.15`
const IPAD = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Version/17.4 Safari/605.1.15"
const gate = (values) =>
	pushGate({
		loggedIn: true,
		siteHasPush: true,
		compulsory: true,
		secure: true,
		permission: "default",
		platform: "android-browser",
		agent: "",
		...values,
	})

test("the app opens only with the notifications allowed", () => {
	assert.equal(gate(), "ask")
	assert.equal(gate({ permission: "denied" }), "blocked")
	assert.equal(gate({ permission: "granted" }), null)
})

test("where HR Settings does not ask for them, the app opens without", () => {
	for (const permission of ["default", "denied"]) {
		assert.equal(gate({ compulsory: false, permission }), null)
	}
})

test("the login page and a site without push ask for nothing", () => {
	assert.equal(gate({ loggedIn: false }), null)
	assert.equal(gate({ siteHasPush: false }), null)
})

test("an iPhone or iPad has to put the app on the Home Screen first", () => {
	const safari = { permission: undefined, platform: "iphone-browser" }
	for (const agent of [IPHONE("16_4"), IPHONE("17_0_1"), IPHONE("26_1"), IPAD]) {
		assert.equal(gate({ ...safari, agent }), "install", agent)
	}
})

test("what can never have notifications is not locked out", () => {
	for (const os of ["15_8", "16_3_1"]) {
		assert.equal(gate({ permission: undefined, platform: "iphone-browser", agent: IPHONE(os) }), null)
	}
	assert.equal(gate({ permission: undefined }), null)
	// without https a browser says denied, and no setting undoes it
	assert.equal(gate({ secure: false, permission: "denied" }), null)
})

test("push turned off is remembered for the user, not for the phone", () => {
	rememberPushChoice("one@example.com", false)
	assert.equal(isPushOff("one@example.com"), true)
	assert.equal(isPushOff("two@example.com"), false)
	rememberPushChoice("one@example.com", true)
	assert.equal(isPushOff("one@example.com"), false)
})
