<template>
	<!-- HR Settings "Notifications required in the app": nothing in the app opens until they
	     are allowed (utils/pushGate.js). -->
	<div
		v-if="state"
		class="fixed inset-0 flex items-center justify-center p-4 overflow-y-auto"
		style="z-index: 100001; background: rgba(17, 24, 39, 0.6)"
		role="dialog"
		aria-modal="true"
	>
		<div class="w-full max-w-sm bg-white rounded-2xl shadow-xl p-5 flex flex-col gap-4">
			<div class="flex flex-col gap-1">
				<h2 class="text-lg font-semibold text-gray-900">{{ __("Turn On Notifications") }}</h2>
				<p class="text-sm text-gray-600">
					{{ __("The app needs notifications, so that approvals, jobs and notices reach you.") }}
				</p>
			</div>
			<div v-if="state !== 'ask'" class="rounded-lg bg-amber-50 text-amber-900 px-4 py-3 text-sm text-start">
				<div class="font-medium">
					{{
						state === "install"
							? __("On an iPhone or iPad, add the app to the Home Screen first:")
							: __("Notifications are blocked for this app. Allow them again like this:")
					}}
				</div>
				<ol class="list-decimal ps-4 mt-2 flex flex-col gap-1.5 leading-relaxed">
					<li v-for="step in steps" :key="step">{{ step }}</li>
				</ol>
			</div>
			<Button v-if="state === 'ask'" variant="solid" class="w-full py-5" :loading="asking" @click="ask">
				{{ __("Turn On Notifications") }}
			</Button>
			<Button v-else-if="state === 'blocked'" variant="solid" class="w-full py-5" @click="reload">
				{{ __("I Have Allowed Them") }}
			</Button>
			<Button variant="ghost" :loading="session.logout.loading" @click="session.logout.submit()">
				{{ __("Log Out") }}
			</Button>
		</div>
	</div>
</template>

<script setup>
import { computed, inject, onBeforeUnmount, onMounted, ref } from "vue"
import { Button } from "frappe-ui"

import { devicePlatform } from "@/composables/location"
import { pushGateState as state, refreshPushPermission } from "@/data/pushGate"
import { session } from "@/data/session"

const __ = inject("$translate")
const asking = ref(false)

async function ask() {
	asking.value = true
	try {
		// before anything else: an iPhone asks only straight after the tap
		await Notification.requestPermission()
		refreshPushPermission()
		// The permission is what the app waits for. A relay that does not answer locks nobody out:
		// the app registers again the next time it opens.
		if (Notification.permission === "granted") {
			window.frappePushNotification
				?.enableNotification()
				.catch((error) => console.error("Not registered for push messages", error))
		}
	} finally {
		asking.value = false
	}
}

const reload = () => window.location.reload()

// back from the settings of the phone
const onVisible = () => document.visibilityState === "visible" && refreshPushPermission()
onMounted(() => document.addEventListener("visibilitychange", onVisible))
onBeforeUnmount(() => document.removeEventListener("visibilitychange", onVisible))

const LAST = __("Come back to the app and tap the button below.")
const TO_ALLOW = {
	"android-installed": [
		__("Open the phone's Settings, then Apps, then this app or Chrome. Open Notifications and turn them on."),
		__("Open Chrome, then its menu (three dots), Settings, Site settings, Notifications. Under Blocked, tap this site and choose Allow."),
		LAST,
	],
	"android-browser": [
		__("Tap the icon to the left of the web address, then Permissions."),
		__("Turn Notifications on. If it is not listed, tap Reset permissions."),
		LAST,
	],
	"iphone-installed": [
		__("Open the iPhone's Settings, then Notifications, then this app."),
		__("Turn on Allow Notifications."),
		LAST,
	],
	computer: [
		__("Click the icon to the left of the web address and open the site settings."),
		__("Set Notifications to Allow."),
		LAST,
	],
}
const TO_INSTALL = [
	__("Tap the Share button of the browser, then Add to Home Screen, then Add."),
	__("Open the app from the Home Screen and log in there."),
	__("Tap Turn On Notifications, then Allow."),
]
const steps = computed(() =>
	state.value === "install" ? TO_INSTALL : TO_ALLOW[devicePlatform()] || TO_ALLOW.computer
)
</script>
