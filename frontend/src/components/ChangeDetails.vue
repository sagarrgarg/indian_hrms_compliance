<template>
	<div class="flex flex-col gap-2">
		<div
			v-for="(warning, i) in item.warnings || []"
			:key="i"
			class="bg-amber-50 border border-amber-100 rounded-lg p-2 text-xs text-amber-900"
		>
			{{ warning }}
		</div>
		<div v-if="item.reason" class="text-xs text-gray-600">
			<span class="font-semibold">{{ __("Reason:") }}</span> {{ item.reason }}
		</div>
		<div v-for="c in item.changes" :key="c.fieldname" class="bg-gray-50 rounded-lg p-2 text-sm">
			<div class="text-xs text-gray-500">{{ c.label }}</div>
			<div class="text-xs text-gray-500 whitespace-pre-line break-words">
				{{ __("Now:") }} <AddressText :value="c.current || __('empty')" />
			</div>
			<div class="font-medium text-gray-900 whitespace-pre-line break-words">
				{{ __("Change to:") }} <AddressText :value="c.new || __('empty')" />
			</div>
		</div>
		<a
			v-for="paper in item.papers || []"
			:key="paper.url"
			:href="paper.url"
			target="_blank"
			rel="noopener"
			class="text-sm text-indigo-700 underline"
		>
			{{ paper.label }}
		</a>
	</div>
</template>

<script setup>
// What an employee change request asks for: the value on record, the new one, the papers and
// what the approver should know (approval_item in employee_profile_change_request.py).
import { inject } from "vue"

import AddressText from "@/components/AddressText.vue"

const __ = inject("$translate")

defineProps({
	item: { type: Object, required: true },
})
</script>
