<template>
	<!-- whose job or paper it is, for whoever works for several companies -->
	<span
		v-if="company && employee.data?.company_count > 1"
		class="company-tag inline-flex max-w-full items-center gap-1 text-xs text-gray-600"
	>
		<FeatherIcon name="briefcase" class="h-3 w-3 shrink-0" />
		<span class="truncate">{{ company }}</span>
	</span>
</template>

<script setup>
import { inject } from "vue"
import { FeatherIcon } from "frappe-ui"

defineProps({ company: { type: String, default: "" } })
const employee = inject("$employee")
</script>
