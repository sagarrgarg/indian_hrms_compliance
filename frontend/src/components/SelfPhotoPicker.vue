<template>
	<div class="flex flex-col gap-3">
		<div v-if="preview" class="flex justify-center">
			<img :src="preview" class="h-40 w-40 rounded-full object-cover border-4 border-green-100" alt="" />
		</div>

		<div v-if="checking" class="text-sm text-gray-600 text-center">
			{{ __("Checking the photo…") }}
		</div>
		<div
			v-else-if="error"
			class="bg-red-50 border border-red-100 rounded-lg p-3 text-sm text-red-800"
		>
			{{ error }}
		</div>
		<div v-else-if="preview" class="text-sm text-green-700 text-center">
			{{ __("One face found. This photo can be used.") }}
		</div>

		<div class="flex gap-2">
			<Button variant="solid" class="flex-1 py-5" :disabled="checking || busy" @click="pick('camera')">
				<template #prefix><FeatherIcon name="camera" class="h-4 w-4" /></template>
				{{ __("Take Photo") }}
			</Button>
			<Button variant="subtle" class="flex-1 py-5" :disabled="checking || busy" @click="pick('file')">
				<template #prefix><FeatherIcon name="upload" class="h-4 w-4" /></template>
				{{ __("Upload Photo") }}
			</Button>
		</div>

		<!-- capture="user" opens the front camera on a phone; the other input opens the gallery -->
		<input ref="cameraInput" type="file" accept="image/*" capture="user" class="hidden" @change="onFile" />
		<input ref="fileInput" type="file" accept="image/*" class="hidden" @change="onFile" />
	</div>
</template>

<script setup>
import { inject, onBeforeUnmount, onMounted, ref } from "vue"
import { Button, FeatherIcon } from "frappe-ui"

import { loadFaceCheck } from "@/utils/faceCheck"

// Emits "checked" with the upright JPEG of a photo that shows exactly one face.
const props = defineProps({ busy: { type: Boolean, default: false } })
const emit = defineEmits(["checked"])
const __ = inject("$translate")

const cameraInput = ref(null)
const fileInput = ref(null)
const checking = ref(false)
const error = ref("")
const preview = ref("")

onMounted(() => {
	// Load the face detector while the person reads the popup; on a phone that
	// cannot run it, say so before a photo is taken.
	loadFaceCheck()
		.then((m) => {
			if (!m.isSupported()) error.value = __(m.MESSAGES.unsupported)
			else return m.warmUp()
		})
		.catch(() => {})
})

onBeforeUnmount(() => {
	if (preview.value) URL.revokeObjectURL(preview.value)
})

function pick(kind) {
	if (props.busy) return
	const input = kind === "camera" ? cameraInput.value : fileInput.value
	input.value = ""
	input.click()
}

async function onFile(event) {
	const file = event.target.files && event.target.files[0]
	if (!file) return
	error.value = ""
	if (preview.value) URL.revokeObjectURL(preview.value)
	preview.value = ""
	checking.value = true
	try {
		const { checkFace } = await loadFaceCheck()
		const result = await checkFace(file)
		if (!result.ok) {
			error.value = __(result.message, result.args)
			return
		}
		preview.value = URL.createObjectURL(result.photo)
		emit("checked", result.photo)
	} catch (e) {
		console.error(e)
		error.value = __("The face check could not start on this device. Update the browser, or use another phone.")
	} finally {
		checking.value = false
	}
}
</script>
