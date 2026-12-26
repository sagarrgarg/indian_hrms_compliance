<template>
	<div v-if="showLabel" class="flex flex-row items-center gap-2">
		<Avatar
			v-if="employee"
			:label="employee?.employee_name"
			:image="employee?.image"
			:size="props.size"
		/>
		<div class="text-base text-gray-800 grow">
			{{ employee?.employee_name || props.employeeID }}
		</div>
	</div>

	<Avatar
		v-else
		:label="employee?.employee_name"
		:image="employee?.image"
		:size="props.size"
	/>
</template>

<script setup>
import { computed } from "vue"
import { Avatar } from "frappe-ui"
import { getEmployeeInfo } from "@/data/employees"
import { personOf } from "@/data/people"

const props = defineProps({
	employeeID: {
		type: String,
		required: false,
	},
	userID: {
		type: String,
		required: false,
	},
	size: {
		type: String,
		default: "sm",
	},
	showLabel: {
		type: Boolean,
		default: false,
	},
})

const employee = computed(() => {
	if (props.employeeID) {
		return getEmployeeInfo(props.employeeID)
	} else if (props.userID) {
		const person = personOf(props.userID)
		return { employee_name: person?.full_name, image: person?.image }
	}
})
</script>
