<template>
	<!-- HR Settings "Self photo required in the app": nothing in the app opens
	     until the employee's photo shows their face (hr/self_photo.py). -->
	<div
		v-if="show"
		class="fixed inset-0 flex items-center justify-center p-4"
		style="z-index: 100000; background: rgba(17, 24, 39, 0.6)"
		role="dialog"
		aria-modal="true"
	>
		<div class="w-full max-w-sm bg-white rounded-2xl shadow-xl p-5 flex flex-col gap-4">
			<div class="flex flex-col gap-1">
				<h2 class="text-lg font-semibold text-gray-900">{{ __("Add Your Photo") }}</h2>
				<p class="text-sm text-gray-600">
					{{ __("Take a photo of your face, or upload one, to use the app. Only you should be in the photo, facing the camera in good light.") }}
				</p>
				<p v-if="currentPhotoProblem" class="text-sm text-amber-800 bg-amber-50 rounded-lg p-2">
					{{ __("Your photo on file cannot be used: {0}", [currentPhotoProblem]) }}
				</p>
			</div>
			<SelfPhotoPicker :busy="saving" @checked="save" />
			<div v-if="saving" class="text-sm text-gray-600 text-center">{{ __("Saving your photo…") }}</div>
			<Button v-else variant="ghost" :loading="session.logout.loading" @click="session.logout.submit()">
				{{ __("Log Out") }}
			</Button>
		</div>
	</div>
</template>

<script setup>
import { computed, inject, ref, watch } from "vue"
import { Button, call, createResource, toast } from "frappe-ui"

import SelfPhotoPicker from "@/components/SelfPhotoPicker.vue"
import { session } from "@/data/session"
import { employeeResource } from "@/data/employee"
import { userResource } from "@/data/user"
import { blobToBase64, loadFaceCheck } from "@/utils/faceCheck"
import { selfPhotoGateOpen } from "@/data/selfPhotoGate"

const M = "indian_hrms_compliance.hr.self_photo"
const __ = inject("$translate")

const saving = ref(false)
const checkedCurrent = ref(false)
const currentPhotoProblem = ref("")

const state = createResource({
	url: `${M}.get_self_photo_state`,
	onSuccess(data) {
		if (data && data.needed && data.image && !checkedCurrent.value) checkCurrentPhoto(data.image)
	},
})

// The popup waits until the photo already on file (if any) has been checked,
// so an employee with a good photo never sees it.
const show = computed(
	() => session.isLoggedIn && !!state.data?.needed && (!state.data.image || checkedCurrent.value)
)
// Also while the photo on file is still being checked: no other prompt may
// open just before the popup does.
watch(
	() => show.value || (session.isLoggedIn && !!state.data?.needed),
	(open) => (selfPhotoGateOpen.value = open),
	{ immediate: true }
)

watch(
	() => session.isLoggedIn,
	(loggedIn) => {
		if (loggedIn) state.fetch()
	},
	{ immediate: true }
)

async function checkCurrentPhoto(url) {
	try {
		const { checkFaceAtUrl } = await loadFaceCheck()
		const result = await checkFaceAtUrl(url)
		if (result.ok) {
			await call(`${M}.accept_current_photo`)
			checkedCurrent.value = true
			await state.reload()
			return
		}
		currentPhotoProblem.value = __(result.message, result.args)
	} catch (e) {
		console.error(e)
	}
	checkedCurrent.value = true
}

async function save(photo) {
	saving.value = true
	try {
		await call(`${M}.save_self_photo`, { content: await blobToBase64(photo) })
		toast({
			title: __("Photo Saved"),
			text: __("Thank you. You can use the app now."),
			icon: "check-circle",
			position: "bottom-center",
			iconClasses: "text-green-500",
		})
		await state.reload()
		employeeResource.reload()
		userResource.reload()
	} catch (e) {
		toast({
			title: __("Photo Not Saved"),
			text: (e.messages && e.messages.join(", ")) || e.message || "",
			icon: "alert-circle",
			position: "bottom-center",
			iconClasses: "text-red-500",
		})
	} finally {
		saving.value = false
	}
}
</script>
