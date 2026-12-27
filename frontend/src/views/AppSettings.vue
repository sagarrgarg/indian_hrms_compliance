<template>
	<ion-page>
		<ion-content class="ion-padding">
			<div class="flex flex-col h-screen w-screen">
				<div class="w-full sm:max-w-3xl sm:mx-auto">
					<header
						class="flex flex-row bg-white shadow-sm py-4 px-3 items-center justify-between border-b sticky top-0 z-10"
					>
						<div class="flex flex-row items-center">
							<Button
								variant="ghost"
								class="!ps-0 hover:bg-white"
								@click="router.back()"
							>
								<FeatherIcon name="chevron-left" class="h-5 w-5" />
							</Button>
							<h2 class="text-xl font-semibold text-gray-900">{{ __("Settings") }} </h2>
						</div>
					</header>

					<div class="flex flex-col gap-5 my-4 w-full p-4">
						<div class="flex flex-col bg-white rounded">
							<div
								class="flex flex-row cursor-pointer flex-start p-4 items-center justify-between border-b"
							>
								<router-link
									:to="{ name: 'ChangePassword' }"
									class="flex flex-row items-center justify-between w-full"
								>
									<div class="flex flex-row items-center gap-3 grow">
										<FeatherIcon
											name="lock"
											class="h-5 w-5 text-gray-500"
										/>
										<div class="text-base font-normal text-gray-800">
											{{ __("Change Password") }}
										</div>
									</div>
									<FeatherIcon
										name="chevron-right"
										class="h-5 w-5 text-gray-500"
									/>
								</router-link>
							</div>
						</div>

						<div class="flex flex-col bg-white rounded">
							<Switch
								size="md"
								:label="__('Enable Push Notifications')"
								:class="description ? 'p-2' : ''"
								:model-value="pushNotificationState"
								:disabled="disablePushSetting"
								:description="description"
								@update:model-value="togglePushNotifications"
							/>
						</div>

						<div class="flex flex-col gap-3 bg-white rounded p-4" id="location-setting">
							<div class="flex flex-row items-center justify-between gap-3">
								<div class="flex flex-row items-center gap-3">
									<FeatherIcon name="map-pin" class="h-5 w-5 text-gray-500 shrink-0" />
									<div>
										<div class="text-base font-normal text-gray-800">
											{{ __("Location") }}
										</div>
										<div class="text-sm text-gray-600 mt-0.5">
											{{ __("Used only when you check in or check out from the phone.") }}
										</div>
									</div>
								</div>
								<Badge :label="locationLabel.text" :theme="locationLabel.theme" class="shrink-0" />
							</div>
							<LocationHelp v-if="locationProblem" :reason="locationProblem" />
							<div v-else-if="locationResult" class="text-sm text-gray-700">
								{{ locationResult }}
							</div>
							<Button
								variant="subtle"
								class="w-full py-5 text-sm"
								:loading="isLocating"
								@click="askLocation"
							>
								{{ locationLabel.button }}
							</Button>
						</div>

						<div
							v-if="isLoading"
							class="flex -mt-2 items-center justify-center gap-2"
						>
							<LoadingIndicator class="w-3 h-3 text-gray-800" />
							<span class="text-gray-900 text-sm">
								{{ pushNotificationState ? __("Disabling Push Notifications...") : __("Enabling Push Notifications...") }}
							</span>
						</div>
					</div>
				</div>
			</div>
		</ion-content>
	</ion-page>
</template>

<script setup>
import { IonPage, IonContent } from "@ionic/vue"
import { useRouter } from "vue-router"
import { Badge, FeatherIcon, Switch, toast, LoadingIndicator, Button } from "frappe-ui"

import { computed, inject, onBeforeUnmount, onMounted, ref } from "vue"

import LocationHelp from "@/components/LocationHelp.vue"
import { getPosition, locationState, readLocationState } from "@/composables/location"
import { arePushNotificationsEnabled } from "@/data/notifications"
import { session } from "@/data/session"
import { rememberPushChoice } from "@/utils/pushChoice"

const __ = inject("$translate")
const router = useRouter()

// ---- location: see whether the browser allows it, ask, and say how to undo a refusal
const isLocating = ref(false)
const locationResult = ref("")
const locationProblem = ref("")

const locationLabel = computed(() => {
	switch (locationState.value) {
		case "granted":
			return { text: __("Allowed"), theme: "green", button: __("Test Location") }
		case "denied":
			return { text: __("Blocked"), theme: "red", button: __("Try Again") }
		case "unsupported":
		case "insecure":
			return { text: __("Not available"), theme: "red", button: __("Try Again") }
		default:
			return { text: __("Not allowed yet"), theme: "orange", button: __("Allow Location") }
	}
})

async function refreshLocation() {
	const state = await readLocationState()
	if (["denied", "unsupported", "insecure"].includes(state)) {
		locationProblem.value = state
		locationResult.value = ""
	} else if (locationProblem.value !== "unavailable") {
		locationProblem.value = ""
	}
}

async function askLocation() {
	isLocating.value = true
	locationResult.value = ""
	locationProblem.value = ""
	try {
		const { coords } = await getPosition()
		locationResult.value = __("Working: your place was found, to about {0} metres.", [
			Math.round(coords.accuracy),
		])
	} catch (error) {
		locationProblem.value = error.reason || "unavailable"
	} finally {
		isLocating.value = false
	}
}

// back from the phone's settings
const onVisible = () => document.visibilityState === "visible" && refreshLocation()
onMounted(() => {
	refreshLocation()
	document.addEventListener("visibilitychange", onVisible)
})
onBeforeUnmount(() => document.removeEventListener("visibilitychange", onVisible))

const pushNotificationState = ref(
	window.frappePushNotification?.isNotificationEnabled()
)
const isLoading = ref(false)

const disablePushSetting = computed(() => {
	return (
		!(
			window.frappe?.boot.push_relay_server_url &&
			arePushNotificationsEnabled.data
		) || isLoading.value
	)
})

const description = computed(() => {
	return !(
		window.frappe?.boot.push_relay_server_url &&
		arePushNotificationsEnabled.data
	)
		? __("Push notifications have been disabled on your site")
		: ""
})

const togglePushNotifications = (newValue) => {
	if (newValue) {
		enablePushNotifications()
	} else {
		isLoading.value = true
		// first, so that nothing registers the phone again meanwhile
		rememberPushChoice(session.user, false)
		window.frappePushNotification
			.disableNotification()
			.then(() => {
				pushNotificationState.value = false
				toast({
					title: __("Success"),
					text: __("Push notifications disabled"),
					icon: "check-circle",
					position: "bottom-center",
					iconClasses: "text-green-500",
				})
			})
			.catch((error) => {
				toast({
					title: __("Error"),
					text: __(error.message),
					icon: "alert-circle",
					position: "bottom-center",
					iconClasses: "text-red-500",
				})
			})
			.finally(() => {
				isLoading.value = false
			})
	}
}
const enablePushNotifications = () => {
	isLoading.value = true
	rememberPushChoice(session.user, true)

	window.frappePushNotification
		.enableNotification()
		.then((data) => {
			if (data.permission_granted) {
				pushNotificationState.value = true
			} else {
				toast({
					title: __("Error"),
					text: __("Push Notification permission denied"),
					icon: "alert-circle",
					position: "bottom-center",
					iconClasses: "text-red-500",
				})
				pushNotificationState.value = false
			}
		})
		.catch((error) => {
			toast({
				title: __("Error"),
				text: __(error.message),
				icon: "alert-circle",
				position: "bottom-center",
				iconClasses: "text-red-500",
			})
			pushNotificationState.value = false
		})
		.finally(() => {
			isLoading.value = false
		})
}

</script>