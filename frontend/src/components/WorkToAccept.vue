<template>
	<div class="flex flex-col gap-3 bg-white rounded-xl border p-4" :class="assigned ? 'border-gray-200' : 'border-indigo-200'">
		<div class="flex flex-col gap-0.5">
			<span class="text-base font-semibold text-gray-900">{{ __("Your work") }}</span>
			<CompanyTag :company="sheet.company" />
			<span class="text-sm text-gray-500">
				{{
					assigned
						? __("From {0}.", [dayjs(sheet.from_date).format("D MMM YYYY")])
						: __("From {0}. Read it and accept it.", [dayjs(sheet.from_date).format("D MMM YYYY")])
				}}
			</span>
		</div>

		<p v-if="!sheet.kras.length" class="text-sm text-gray-700">
			{{ __("No work is given to you from this date.") }}
		</p>
		<details
			v-for="row in sheet.kras"
			:key="row.kra"
			class="rounded-lg bg-gray-50 p-3"
			:open="sheet.kras.length === 1"
		>
			<summary class="flex cursor-pointer list-none items-center justify-between gap-2">
				<span class="text-sm font-medium text-gray-900">{{ row.title }}</span>
				<span class="flex items-center gap-1 text-sm font-semibold text-indigo-600">
					{{ row.weight }}%
					<FeatherIcon name="chevron-down" class="h-4 w-4 text-gray-400" />
				</span>
			</summary>
			<div class="flex flex-col gap-2 pt-2 text-sm text-gray-700">
				<div v-for="(job, i) in row.jobs" :key="i" class="flex justify-between gap-3">
					<span>
						{{ job.job }}
						<span v-if="job.target !== null" class="block text-xs text-gray-500">
							{{ job.at_most ? __("At most") : __("Target") }} {{ job.target }}
							{{ job.unit || "" }} {{ job.per ? `(${job.per})` : "" }}
						</span>
					</span>
					<span class="shrink-0 text-xs text-gray-500">{{ job.often }}</span>
				</div>
				<div v-for="(item, i) in row.handles" :key="`h${i}`" class="flex justify-between gap-3">
					<span>{{ item.kind }}</span>
					<span class="shrink-0 text-xs text-gray-500">{{ item.company }}</span>
				</div>
				<div v-for="sop in row.sops" :key="sop.name">
					<router-link :to="{ name: 'PoliciesDashboard' }" class="text-blue-600">
						{{ __("SOP") }}: {{ sop.title }} ({{ __("v{0}", [sop.version]) }})
					</router-link>
				</div>
				<div v-if="row.backup" class="text-xs text-gray-500">
					{{ __("{0} stands in while you are on leave.", [row.backup]) }}
				</div>
			</div>
		</details>

		<Button
			v-if="!assigned"
			variant="solid"
			class="w-full py-5 text-base"
			:loading="accept.loading"
			@click="onAccept"
		>
			{{ __("Accept") }}
		</Button>
	</div>
</template>

<script setup>
import { inject } from "vue"
import { Button, FeatherIcon, createResource } from "frappe-ui"

import CompanyTag from "@/components/CompanyTag.vue"
import { showError, showSuccess } from "@/utils/toasts"

const __ = inject("$translate")
const dayjs = inject("$dayjs")

const props = defineProps({
	sheet: { type: Object, required: true },
	// given without being asked: to read, with nothing to accept
	assigned: { type: Boolean, default: false },
})
const emit = defineEmits(["done"])

const accept = createResource({ url: "indian_hrms_compliance.hr.work.accept" })

async function onAccept() {
	try {
		await accept.submit({ name: props.sheet.name })
		showSuccess(__("Accepted"))
		emit("done")
	} catch (e) {
		showError(e?.messages?.[0] || __("Could not accept"))
	}
}
</script>
