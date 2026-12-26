<template>
	<ion-page>
		<ion-content :fullscreen="true">
			<FormView
				v-if="formFields.data"
				doctype="Attendance Request"
				v-model="attendanceRequest"
				:isSubmittable="true"
				:fields="formFields.data"
				:id="props.id"
				@validateForm="validateForm"
				@formReloaded="onFormReloaded"
			/>
		</ion-content>
	</ion-page>
</template>

<script setup>
import { IonPage, IonContent } from "@ionic/vue"
import { createResource } from "frappe-ui"
import { ref, watch, inject } from "vue"

import FormView from "@/components/FormView.vue"

const employee = inject("$employee")
const __ = inject("$translate")

const props = defineProps({
	id: {
		type: String,
		required: false,
	},
})

// reactive object to store form data
const attendanceRequest = ref({})

// get form fields
const formFields = createResource({
	url: "indian_hrms_compliance.api.get_doctype_fields",
	params: { doctype: "Attendance Request" },
	auto: true,
	transform(data) {
		if (props.id) return data
		return data.filter(
			(field) => !["employee", "employee_name", "status", "company"].includes(field.fieldname)
		)
	},
})

// form scripts
watch(
	() => attendanceRequest.value.employee,
	(employee_id) => {
		if (props.id && employee_id !== employee.data.name) {
			// if employee is not the current user, set form as read only
			setFormReadOnly()
		}
	}
)

// the to date this form filled in, as opposed to one the user picked or the saved doc has
let autoFilledToDate = null

watch(
	() => attendanceRequest.value.from_date,
	(from_date) => {
		// a date input emits partial years while typing (0002, 0020, ...), so keep an
		// auto filled to date in step with from date until the user sets it themselves
		const to_date = attendanceRequest.value.to_date
		if (!to_date || to_date === autoFilledToDate) {
			attendanceRequest.value.to_date = autoFilledToDate = from_date
		}
	}
)

watch(
	() => [attendanceRequest.value.from_date, attendanceRequest.value.to_date],
	([from_date, to_date]) => {
		validateDates(from_date, to_date)
	}
)

watch(
	() => attendanceRequest.value.half_day,
	(half_day) => {
		const half_day_date = formFields.data.find((field) => field.fieldname === "half_day_date")
		half_day_date.hidden = !half_day
	}
)

// helper functions
function setFormReadOnly() {
	formFields.data.map((field) => (field.read_only = true))
}

function validateDates(from_date, to_date) {
	if (!(from_date && to_date)) return

	const from = from_date.slice(0, 10)
	const to = to_date.slice(0, 10)

	// Local calendar "today" (backend re-checks authoritatively in the site TZ).
	const now = new Date()
	const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(
		now.getDate()
	).padStart(2, "0")}`

	let error_message = ""
	if (from > to) {
		error_message = __("To Date cannot be before From Date")
	} else if (from <= today && today <= to) {
		// Attendance for the current day isn't settled yet — allow past or future,
		// never today.
		error_message = __("You cannot raise an Attendance Request for today.")
	}

	const from_date_field = formFields.data.find((field) => field.fieldname === "from_date")
	from_date_field.error_message = error_message
}

function onFormReloaded() {
	// the reloaded to date is the saved one, so a later from date change leaves it alone
	autoFilledToDate = null
}

function validateForm() {
	// a saved one stays with whoever it is for: the approver saves it too
	if (!props.id) attendanceRequest.value.employee = employee.data.name
}
</script>
