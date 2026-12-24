<template>
	<!-- How to undo a refused location, for the phone in hand -->
	<div class="w-full rounded-lg bg-amber-50 text-amber-900 px-4 py-3 text-sm text-start">
		<div class="font-medium">{{ heading }}</div>
		<ol v-if="steps.length" class="list-decimal ps-4 mt-2 flex flex-col gap-1.5 leading-relaxed">
			<li v-for="step in steps" :key="step">{{ step }}</li>
		</ol>
	</div>
</template>

<script setup>
import { computed, inject } from "vue"

import { devicePlatform } from "@/composables/location"

const props = defineProps({
	// denied, unavailable, unsupported or insecure
	reason: { type: String, required: true },
})

const __ = inject("$translate")

const heading = computed(
	() =>
		({
			denied: __("Location is blocked for this app. Allow it again like this:"),
			unavailable: __("The phone could not find where it is."),
			unsupported: __("This browser cannot give the location. Open the app in Chrome or Safari."),
			insecure: __("The browser gives the location only on a secure (https) address. Tell HR."),
		})[props.reason]
)

const LAST = __("Come back to the app and try again.")

const TO_ALLOW = {
	"android-app": [
		__("Open the phone's Settings, then Apps, then this app."),
		__("Open Permissions, then Location, and choose Allow only while using the app."),
		LAST,
	],
	"android-installed": [
		__("Open the phone's Settings, then Apps, then Chrome. Open Permissions, then Location, and choose Allow only while using the app."),
		__("Open Chrome, then its menu (three dots), Settings, Site settings, Location. Under Blocked, tap this site and choose Allow."),
		LAST,
	],
	"android-browser": [
		__("Tap the icon to the left of the web address, then Permissions."),
		__("Turn Location on. If it is not listed, tap Reset permissions and reload the page."),
		LAST,
	],
	"iphone-app": [
		__("Open the iPhone's Settings and scroll down to this app."),
		__("Tap Location and choose While Using the App."),
		LAST,
	],
	"iphone-installed": [
		__("Open the iPhone's Settings, then Privacy & Security, then Location Services, and turn it on."),
		__("In the same list open Safari Websites and choose While Using the App."),
		__("Close this app fully, open it again and tap Allow when it asks."),
	],
	"iphone-browser": [
		__("Open the iPhone's Settings, then Privacy & Security, then Location Services. Turn it on, open Safari Websites and choose While Using the App."),
		__("In Safari tap the button at the left of the web address, then Website Settings, then Location, and choose Allow."),
		LAST,
	],
	computer: [
		__("Click the icon to the left of the web address and open the site settings."),
		__("Set Location to Allow, then reload the page."),
	],
}

const steps = computed(() => {
	if (props.reason === "denied") return TO_ALLOW[devicePlatform()]
	if (props.reason === "unavailable") {
		return [
			__("Turn on Location on the phone (swipe down from the top, or in Settings)."),
			__("Go near a window or outside, and try again."),
		]
	}
	return []
})
</script>
