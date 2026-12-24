<template>
	<div class="flex flex-col bg-indigo-600 rounded-2xl w-full py-6 px-5 shadow-md">
		<h2 class="text-xl font-bold text-white">
			{{ __("Hey, {0} 👋", [employee?.data?.first_name]) }}
		</h2>

		<template v-if="settings.data?.allow_employee_checkin_from_mobile_app">
			<div class="font-medium text-sm text-white/80 mt-1.5" v-if="lastLog?.time">
				<span>{{ __("Last {0} was at {1}", [__(lastLogType), formatTimestamp(lastLog.time)]) }}</span>
				<span class="whitespace-pre"> &middot; </span>
				<router-link :to="{ name: 'EmployeeCheckinListView' }" v-slot="{ navigate }">
					<span @click="navigate" class="underline text-white">{{ __("View List") }}</span>
				</router-link>
			</div>
			<Button
				class="mt-4 mb-1 drop-shadow-sm py-5 text-base"
				id="open-checkin-modal"
				:loading="checkins.list.loading"
				@click="handleEmployeeCheckin"
			>
				<template #prefix>
					<FeatherIcon
						:name="nextAction.action === 'IN' ? 'arrow-right-circle' : 'arrow-left-circle'"
						class="w-4"
					/>
				</template>
				{{ nextAction.label }}
			</Button>
		</template>

		<div v-else class="font-medium text-sm text-white/80 mt-1.5">
			{{ dayjs().format("ddd, D MMMM, YYYY") }}
		</div>
	</div>

	<ion-modal
		v-if="settings.data?.allow_employee_checkin_from_mobile_app"
		ref="modal"
		trigger="open-checkin-modal"
		:initial-breakpoint="1"
		:breakpoints="[0, 1]"
	>
		<div class="h-120 w-full flex flex-col items-center justify-center gap-5 p-4 mb-5">
			<div class="flex flex-col gap-1.5 mt-2 items-center justify-center">
				<div class="font-bold text-xl">
					{{ dayjs(checkinTimestamp).format("hh:mm:ss a") }}
				</div>
				<div class="font-medium text-gray-500 text-sm">
					{{ dayjs().format("D MMM, YYYY") }}
				</div>
			</div>

			<template v-if="settings.data?.allow_geolocation_tracking">
				<span v-if="locationStatus" class="font-medium text-gray-500 text-sm">
					{{ locationStatus }}
				</span>

				<template v-if="locationProblem">
					<LocationHelp :reason="locationProblem" />
					<Button variant="subtle" class="w-full py-5 text-sm" @click="fetchLocation">
						{{ __("Try Again") }}
					</Button>
				</template>

				<div v-if="hasLocation" class="rounded border-4 translate-z-0 block overflow-hidden w-full h-170">
					<iframe
						width="100%"
						height="170"
						frameborder="0"
						scrolling="no"
						marginheight="0"
						marginwidth="0"
						style="border: 0"
						:src="`https://maps.google.com/maps?q=${latitude},${longitude}&hl=en&z=15&amp;output=embed`"
					>
					</iframe>
				</div>
			</template>

			<div
				v-if="nextAction.action === 'OUT' && shiftHours.data?.required_hours"
				class="w-full rounded-lg px-4 py-3 text-sm"
				:class="hoursShort > 0 ? 'bg-amber-50 text-amber-800' : 'bg-green-50 text-green-800'"
			>
				<div class="font-medium">
					{{
						__("Worked {0} of {1} required hours", [
							formatHours(shiftHours.data.worked_hours),
							formatHours(shiftHours.data.required_hours),
						])
					}}
				</div>
				<div v-if="hoursShort > 0" class="mt-0.5">
					{{ __("Checking out now leaves you {0} short.", [formatHours(hoursShort)]) }}
				</div>
			</div>

			<Button :loading="checkins.insert.loading" :disabled="needsLocation && !hasLocation" variant="solid" class="w-full py-5 text-sm disabled:bg-gray-700" @click="submitLog(nextAction.action)">
				{{ __("Confirm {0}", [nextAction.label]) }}
			</Button>
		</div>
	</ion-modal>
</template>

<script setup>
import { createListResource, createResource, toast, FeatherIcon } from "frappe-ui"
import { computed, inject, ref, onMounted, onBeforeUnmount } from "vue"
import { IonModal, modalController } from "@ionic/vue"

import { formatTimestamp } from "@/utils/formatters"
import { settings } from "@/data/settings"
import LocationHelp from "@/components/LocationHelp.vue"
import { getPosition } from "@/composables/location"

const DOCTYPE = "Employee Checkin"

const socket = inject("$socket")
const employee = inject("$employee")
const dayjs = inject("$dayjs")
const __ = inject("$translate")
const checkinTimestamp = ref(null)
const latitude = ref(null)
const longitude = ref(null)
const locationStatus = ref("")
const locationProblem = ref("")
// the server takes no punch from the phone without its place (hr/phone_punch.py)
const needsLocation = computed(() => Boolean(settings.data?.allow_geolocation_tracking))
const hasLocation = computed(() => latitude.value !== null && longitude.value !== null)

const checkins = createListResource({
	doctype: DOCTYPE,
	fields: ["name", "employee", "employee_name", "log_type", "time", "device_id"],
	filters: {
		employee: employee.data.name,
	},
	orderBy: "time desc",
})
checkins.reload()

const lastLog = computed(() => {
	if (!checkins.data?.length) return null
	return checkins.data[0]
})

const lastLogType = computed(() => {
	return lastLog?.value?.log_type === "IN" ? "check-in" : "check-out"
})

// Hours worked so far in the current shift, against the shift's Required Working
// Hours: shown before check-out so an early check-out is a conscious choice.
const shiftHours = createResource({
	url: "indian_hrms_compliance.api.working_hours.get_current_shift_hours",
})

const hoursShort = computed(() => {
	const data = shiftHours.data
	if (!data?.required_hours) return 0
	return Math.max(data.required_hours - (data.worked_hours || 0), 0)
})

const formatHours = (hours) => {
	const minutes = Math.round((hours || 0) * 60)
	return __("{0}h {1}m", [Math.floor(minutes / 60), minutes % 60])
}

const nextAction = computed(() => {
	return lastLog?.value?.log_type === "IN"
		? { action: "OUT", label: __("Check Out") }
		: { action: "IN", label: __("Check In") }
})

let locationRequest = 0

async function fetchLocation() {
	const request = ++locationRequest
	// never the place of an earlier punch
	latitude.value = longitude.value = null
	locationProblem.value = ""
	locationStatus.value = __("Locating...")
	try {
		const { coords } = await getPosition()
		if (request !== locationRequest) return
		latitude.value = coords.latitude
		longitude.value = coords.longitude
		locationStatus.value = [
			__("Latitude: {0}°", [Number(coords.latitude).toFixed(5)]),
			__("Longitude: {0}°", [Number(coords.longitude).toFixed(5)]),
		].join(", ")
	} catch (error) {
		if (request !== locationRequest) return
		locationStatus.value = ""
		locationProblem.value = error.reason || "unavailable"
	}
}

const handleEmployeeCheckin = () => {
	checkinTimestamp.value = dayjs().format("YYYY-MM-DD HH:mm:ss")
	if (nextAction.value.action === "OUT") shiftHours.reload()

	if (needsLocation.value) fetchLocation()
}

const submitLog = (logType) => {
	const actionLabel = logType === "IN" ? __("Check-in") : __("Check-out")

	checkins.insert.submit(
		{
			employee: employee.data.name,
			log_type: logType,
			time: checkinTimestamp.value,
			latitude: latitude.value,
			longitude: longitude.value,
		},
		{
			onSuccess(data) {
				if (!data?.name) {
					toast({
						title: __("Error"),
						text: __("{0} failed!", [actionLabel]),
						icon: "alert-circle",
						position: "bottom-center",
						iconClasses: "text-red-500",
					})
					return
				}

				modalController.dismiss()
				toast({
					title: __("Success"),
					text: __("{0} successful!", [actionLabel]),
					icon: "check-circle",
					position: "bottom-center",
					iconClasses: "text-green-500",
				})
			},
			onError(error) {
				let messages = error.messages?.length ? error.messages : [__("{0} failed!", [actionLabel])]

				for (const message of messages) {
					toast({
						title: __("Error"),
						text: message || __("{0} failed!", [actionLabel]),
						icon: "alert-circle",
						position: "bottom-center",
						iconClasses: "text-red-500",
					})
				}
			},
		}
	)
}

function onListUpdate(data) {
	if (data.doctype === DOCTYPE) checkins.reload()
}

onMounted(() => {
	socket.emit("doctype_subscribe", DOCTYPE)
	socket.on("list_update", onListUpdate)
})

onBeforeUnmount(() => {
	socket.emit("doctype_unsubscribe", DOCTYPE)
	socket.off("list_update", onListUpdate) // only ours: other screens listen too
})
</script>
