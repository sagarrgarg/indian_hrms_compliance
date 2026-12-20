<template>
	<span
		:class="[
			'relative inline-flex shrink-0 rounded-full',
			SIZES[size] || SIZES.md,
			RINGS[tone] || '',
		]"
	>
		<img
			v-if="person.photo && !failed"
			:src="person.photo"
			alt=""
			loading="lazy"
			decoding="async"
			class="h-full w-full rounded-full object-cover bg-gray-100"
			@error="failed = true"
		/>
		<span
			v-else
			class="flex h-full w-full select-none items-center justify-center rounded-full font-semibold"
			:style="{ background: `hsl(${hue}, 55%, 90%)`, color: `hsl(${hue}, 45%, 30%)` }"
			aria-hidden="true"
		>
			{{ initials }}
		</span>
	</span>
</template>

<script setup>
// A person's photo (a thumbnail from people_photos.get_photo), or their initials on a colour
// of their own when there is none or it does not load. The ring is the person's day.
import { computed, ref, watch } from "vue"

const props = defineProps({
	person: { type: Object, required: true },
	size: { type: String, default: "md" },
	tone: { type: String, default: "" },
})

const failed = ref(false)
watch(
	() => props.person.photo,
	() => (failed.value = false)
)

const SIZES = {
	sm: "h-8 w-8 text-[11px]",
	md: "h-11 w-11 text-sm",
	lg: "h-14 w-14 text-base",
	xl: "h-20 w-20 text-xl",
}
const RINGS = {
	green: "ring-2 ring-offset-2 ring-green-500",
	orange: "ring-2 ring-offset-2 ring-orange-500",
	blue: "ring-2 ring-offset-2 ring-blue-500",
	red: "ring-2 ring-offset-2 ring-red-500",
	grey: "ring-2 ring-offset-2 ring-gray-300",
}

const initials = computed(() =>
	(props.person.name || "?")
		.split(/\s+/)
		.filter(Boolean)
		.slice(0, 2)
		.map((word) => word[0].toUpperCase())
		.join("")
)
const hue = computed(() => {
	let h = 0
	for (const ch of props.person.name || "") h = (h * 31 + ch.charCodeAt(0)) % 360
	return h
})
</script>
