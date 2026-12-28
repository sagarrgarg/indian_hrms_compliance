<template>
	<!-- For what belongs to one employment: pay, leave, attendance, claims. Only for whoever has
	     several; a virtual record has none of these and is not one of them. -->
	<label
		v-if="employee.data?.has_multiple_employments"
		class="flex flex-row items-center gap-2 text-sm text-gray-600"
	>
		<span class="shrink-0">{{ label || __("For company") }}</span>
		<select
			class="company-picker min-w-0 grow truncate rounded-lg border border-gray-200 bg-white py-2 text-sm text-gray-900"
			:value="employee.data.name"
			:disabled="changing"
			@change="choose($event.target.value)"
		>
			<option v-for="one in employments" :key="one.name" :value="one.name">{{ one.company }}</option>
		</select>
	</label>
</template>

<script setup>
import { computed, inject, onMounted, ref } from "vue"

import { myEmployees, setActiveEmployee } from "@/data/employees"
import { showError } from "@/utils/toasts"

defineProps({ label: { type: String, default: "" } })

const __ = inject("$translate")
const employee = inject("$employee")
const changing = ref(false)

const employments = computed(() => {
	const real = (myEmployees.data || []).filter((one) => !one.is_virtual_employee)
	return real.length ? real : [employee.data]
})

onMounted(() => {
	if (employee.data?.has_multiple_employments && !myEmployees.data) myEmployees.reload()
})

async function choose(name) {
	changing.value = true
	try {
		await setActiveEmployee(name)
	} catch (e) {
		changing.value = false
		showError(e?.messages?.[0] || __("Could not change the company"))
	}
}
</script>
