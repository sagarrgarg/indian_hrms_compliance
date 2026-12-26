<template>
	<button
		v-if="isAddress"
		type="button"
		class="text-start break-all"
		:aria-label="shown ? __('Hide the address') : __('Show the address')"
		@click="shown = !shown"
	>
		{{ shown ? value : "••••••••" }}
		<span class="text-blue-600 text-sm ms-1">{{ shown ? __("Hide") : __("Show") }}</span>
	</button>
	<template v-else>{{ value }}</template>
</template>

<script setup>
// A mail address is shown to who asks for it, not to who looks over a shoulder. Any other text
// is shown as it is.
import { computed, inject, ref } from "vue"

const __ = inject("$translate")

const props = defineProps({
	value: [String, Number, Boolean, Array, Object],
})

const isAddress = computed(() => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(props.value || ""))
const shown = ref(false)
</script>
