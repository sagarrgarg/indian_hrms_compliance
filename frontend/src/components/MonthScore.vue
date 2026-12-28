<template>
	<div class="flex flex-col gap-3 bg-white rounded-xl border border-gray-100 p-4">
		<CompanyTag :company="company" />
		<div v-if="month" class="flex items-center justify-between">
			<span class="flex flex-col">
				<span class="text-base font-semibold text-gray-900">{{ month.label }}</span>
				<span class="text-xs text-gray-500">{{ __("So far") }}</span>
			</span>
			<span class="text-2xl font-bold" :class="colour(month.score)">{{ shown(month.score) }}</span>
		</div>
		<details v-for="row in month?.kras || []" :key="row.kra" class="flex flex-col">
			<summary class="flex cursor-pointer list-none items-center justify-between gap-2 text-sm">
				<span class="text-gray-800">{{ row.title }} ({{ row.weight }}%)</span>
				<span class="font-semibold" :class="colour(row.score)">{{ shown(row.score) }}</span>
			</summary>
			<div class="flex flex-col gap-1 py-1.5 pl-3 text-xs text-gray-500">
				<span v-if="!row.measures.length">{{ __("Nothing has fallen due yet.") }}</span>
				<span v-for="(m, i) in row.measures" :key="i" class="flex justify-between gap-2">
					<span>{{ m.label }}: {{ m.detail }}</span>
					<span>{{ shown(m.score) }}</span>
				</span>
			</div>
		</details>
		<div
			v-if="fixed.length"
			class="flex flex-col gap-1.5"
			:class="month ? 'border-t border-gray-100 pt-3' : ''"
		>
			<div v-for="row in fixed" :key="row.name" class="flex flex-col text-sm">
				<span class="flex justify-between">
					<span class="text-gray-600">{{ row.label }}</span>
					<span class="font-semibold" :class="colour(row.score)">{{ shown(row.score) }}</span>
				</span>
				<span v-if="row.note" class="text-xs text-gray-500">{{ row.note }}</span>
			</div>
		</div>
	</div>
</template>

<script setup>
import CompanyTag from "@/components/CompanyTag.vue"

defineProps({
	company: { type: String, default: "" },
	month: { type: Object, default: null },
	fixed: { type: Array, default: () => [] },
})

const shown = (score) => (score === null || score === undefined ? "–" : `${Math.round(score)}%`)
function colour(score) {
	if (score === null || score === undefined) return "text-gray-400"
	return score >= 90 ? "text-green-600" : score >= 70 ? "text-amber-600" : "text-red-600"
}
</script>
