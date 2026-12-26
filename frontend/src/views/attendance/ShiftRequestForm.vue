<template>
	<ion-page>
		<ion-content :fullscreen="true">
			<FormView
				v-if="formFields.data"
				doctype="Shift Request"
				v-model="shiftRequest"
				:isSubmittable="true"
				:fields="formFields.data"
				:id="props.id"
				@validateForm="validateForm"
			/>
		</ion-content>
	</ion-page>
</template>

<script setup>
import { IonPage, IonContent } from "@ionic/vue"
import { createResource } from "frappe-ui"
import { ref, watch, inject } from "vue"

import FormView from "@/components/FormView.vue"
import { approverChoices } from "@/utils/approvers"

const __ = inject("$translate")
const employee = inject("$employee")

const props = defineProps({
	id: {
		type: String,
		required: false,
	},
})

// reactive object to store form data
const shiftRequest = ref({})

// get form fields
const formFields = createResource({
	url: "indian_hrms_compliance.api.get_doctype_fields",
	params: { doctype: "Shift Request" },
	auto: true,
	transform(data) {
		if (props.id) return data
		return data.filter(
			(field) => !["employee", "employee_name", "status", "company"].includes(field.fieldname)
		)
	},
})

// whoever may approve it for its employee; a saved request keeps the one chosen on it
const approvers = createResource({
	url: "indian_hrms_compliance.api.get_shift_request_approvers",
	params: { employee: employee.data.name },
	auto: !props.id,
	onSuccess(data) {
		if (!props.id) shiftRequest.value.approver = data[0]?.name
	},
})
watch(
	() => [formFields.data, approvers.data, shiftRequest.value.approver],
	([fields, choices, chosen]) => {
		const approver = fields?.find((field) => field.fieldname === "approver")
		if (approver && choices) approver.documentList = approverChoices(choices, chosen)
	}
)

// form scripts
watch(
	() => shiftRequest.value.employee,
	(employee_id) => {
		if (props.id && employee_id !== employee.data.name) {
			// if employee is not the current user, set form as read only
			setFormReadOnly()
		}
		if (props.id && employee_id) approvers.fetch({ employee: employee_id })
	}
)

watch(
	() => [shiftRequest.value.from_date, shiftRequest.value.to_date],
	([from_date, to_date]) => {
		validateDates(from_date, to_date)
	}
)

// helper functions
function setFormReadOnly() {
	if (shiftRequest.value.approver === employee.data.user_id) return
	formFields.data.map((field) => (field.read_only = true))
}

function validateDates(from_date, to_date) {
	if (!(from_date && to_date)) return

	const error_message = from_date > to_date ? __("To Date cannot be before From Date") : ""

	const from_date_field = formFields.data.find((field) => field.fieldname === "from_date")
	from_date_field.error_message = error_message
}

function validateForm() {
	// a saved one stays with whoever it is for: the approver saves it too
	if (!props.id) shiftRequest.value.employee = employee.data.name
}
</script>
