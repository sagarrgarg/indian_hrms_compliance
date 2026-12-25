<template>
	<div
		v-if="document?.doc"
		class="bg-white w-full flex flex-col items-center justify-center pb-5 max-h-[calc(100vh-5rem)]"
	>
		<!-- Header -->
		<div
			class="w-full flex flex-row gap-2 pt-8 pb-5 border-b justify-center items-center sticky top-0 z-[100]"
		>
			<span class="text-gray-900 font-bold text-lg text-center">
				{{ __(document?.doctype) }}
			</span>
			<FeatherIcon
				v-if="props.showOpenForm"
				name="external-link"
				class="h-4 w-4 text-gray-500 cursor-pointer"
				@click="openFormView"
			/>
		</div>

		<!-- Request Summary -->
		<div class="w-full p-4 overflow-auto">
			<div class="flex flex-col items-center justify-center gap-5">
				<div
					v-for="field in fieldsWithValues"
					:key="field.fieldname"
					:class="[
						['Small Text', 'Text', 'Long Text', 'Table', 'geolocation'].includes(
							field.fieldtype
						)
							? 'flex-col'
							: 'flex-row items-center justify-between',
						'flex w-full',
					]"
				>
					<div class="text-gray-600 text-base">{{ __(field.label, null, props.modelValue?.doctype) }}</div>
					<component
						v-if="field.fieldtype === 'Table'"
						:is="field.component"
						:doc="document?.doc"
					/>
					<FormattedField
						v-else
						:value="field.value"
						:fieldtype="field.fieldtype"
						:fieldname="field.fieldname"
					/>
				</div>

				<!-- Attachments -->
				<div
					class="flex flex-col gap-2 w-full"
					v-if="attachedFiles?.data?.length"
				>
					<div class="text-gray-600 text-base">{{ __('Attachments') }}</div>
					<ul class="w-full flex flex-col items-center gap-2">
						<li
							class="bg-gray-100 rounded p-2 w-full"
							v-for="(file, index) in attachedFiles.data"
							:key="index"
						>
							<div
								class="flex flex-row items-center justify-between text-gray-700 text-sm"
							>
								<span class="grow" @click="showFilePreview(file)">
									{{ file.file_name || file.name }}
								</span>
							</div>
						</li>
					</ul>
				</div>
			</div>
		</div>

		<!-- Actions -->
		<WorkflowActionSheet
			v-if="workflow?.hasWorkflow"
			:doc="document.doc"
			:workflow="workflow"
			view="actionSheet"
		/>

		<!-- Employee resubmits a request that was sent back for clarification -->
		<div
			v-else-if="canResubmit"
			class="flex w-full flex-col gap-2 sticky bottom-0 border-t z-[100] p-4"
		>
			<div v-if="document?.doc?.rejection_reason" class="text-sm text-gray-600 w-full">
				{{ __("Approver asked:") }} {{ document?.doc?.rejection_reason }}
			</div>
			<Button
				@click="onResubmit"
				class="w-full py-5"
				variant="solid"
				:loading="resubmitting"
			>
				<template #prefix>
					<FeatherIcon name="rotate-cw" class="w-4" />
				</template>
				{{ __("Resubmit") }}
			</Button>
		</div>

		<div
			v-else-if="['Open', 'Draft'].includes(document?.doc?.[approvalField]) && hasPermission('approval')"
			class="flex w-full flex-row items-center justify-between gap-3 sticky bottom-0 border-t z-[100] p-4"
		>
			<Button
				@click="updateDocumentStatus({ status: 'Rejected' })"
				class="w-full py-5"
				variant="subtle"
				theme="red"
			>
				<template #prefix>
					<FeatherIcon name="x" class="w-4" />
				</template>
				{{ __("Reject") }}
			</Button>

			<Button
				@click="updateDocumentStatus({ status: 'Approved' })"
				class="w-full py-5"
				variant="solid"
				theme="green"
			>
				<template #prefix>
					<FeatherIcon name="check" class="w-4" />
				</template>
				{{ __("Approve") }}
			</Button>
		</div>

		<!--
			Attendance Request is deliberately NOT listed here. Submitting one IS
			approving it (it creates the Attendance records), and hasPermission
			('approval') is only implemented for Leave Application — so for an
			Attendance Request this branch used to be reached by the *requesting
			employee*, handing them a Submit button that self-approved their own
			request and bypassed the approval flow entirely. Attendance Requests
			are actioned from the Approvals inbox (or the Desk form).
		-->
		<div
			v-else-if="
				document?.doc?.docstatus === 0 &&
				['Approved', 'Rejected'].includes(document?.doc?.[approvalField]) &&
				hasPermission('submit')
			"
			class="flex w-full flex-row items-center justify-between gap-3 sticky bottom-0 border-t z-[100] p-4"
		>
			<Button
				@click="updateDocumentStatus({ docstatus: 1 })"
				class="w-full py-5"
				variant="solid"
			>
				{{ __("Submit") }}
			</Button>
		</div>

		<div
			v-else-if="document?.doc?.docstatus === 1 && hasPermission('cancel')"
			class="flex w-full flex-row items-center justify-between gap-3 sticky bottom-0 border-t z-[100] p-4"
		>
			<Button
				@click="showCancelDialog = true"
				class="w-full py-5"
				variant="subtle"
				theme="red"
			>
				<template #prefix>
					<FeatherIcon name="x" class="w-4" />
				</template>
				{{ __("Cancel") }}
			</Button>
		</div>

		<!-- File Preview Modal -->
		<ion-modal
			ref="modal"
			:is-open="showPreviewModal"
			@didDismiss="showPreviewModal = false"
		>
			<FilePreviewModal :file="selectedFile" />
		</ion-modal>

		<Dialog v-model="showCancelDialog">
			<template #body-title>
				<h2 class="text-xl font-bold">{{ __("Confirm") }}</h2>
			</template>
			<template #body-content>
				<p>
					{{ __("Permanently cancel {0}", [__(document.doc.doctype)]) }}
					<span class="font-bold">{{ document.doc.name }}</span
					>?
				</p>
			</template>
			<template #actions>
				<div class="flex flex-row gap-4">
					<Button
						variant="outline"
						class="py-5 w-full"
						@click="showCancelDialog = false"
					>
						{{ __("No") }}
					</Button>
					<Button
						variant="solid"
						class="py-5 w-full"
						@click="cancelDocument"
					>
						{{ __("Yes") }}
					</Button>
				</div>
			</template>
		</Dialog>
	</div>
</template>

<script setup>
import { computed, inject, ref, defineAsyncComponent, onMounted } from "vue"
import { IonModal, modalController } from "@ionic/vue"
import { useRouter } from "vue-router"
import {
	toast,
	createDocumentResource,
	createResource,
	Dialog,
	FeatherIcon,
} from "frappe-ui"

import FormattedField from "@/components/FormattedField.vue"
import FilePreviewModal from "@/components/FilePreviewModal.vue"
import WorkflowActionSheet from "@/components/WorkflowActionSheet.vue"

import { getCompanyCurrency } from "@/data/currencies"
import { getLeaveStatus } from "@/data/leaves"
import { settings } from "@/data/settings"
import { resubmitAttendanceRequest } from "@/data/attendance"
import { formatCurrency } from "@/utils/formatters"

import useWorkflow from "@/composables/workflow"

const __ = inject("$translate")

const props = defineProps({
	fields: {
		type: Array,
		required: true,
	},
	showOpenForm: {
		type: Boolean,
		default: true,
	},
	modelValue: {
		type: Object,
		required: true,
	},
})
const router = useRouter()

let showPreviewModal = ref(false)
let showCancelDialog = ref(false)
let selectedFile = ref({})
let workflow = ref(null)
let resubmitting = ref(false)

function showFilePreview(fileObj) {
	selectedFile.value = fileObj
	showPreviewModal.value = true
}

const document = createDocumentResource({
	doctype: props.modelValue.doctype,
	name: props.modelValue.name,
	auto: true,
	onSuccess(doc) {
		attachedFiles.reload()
	},
})

const attachedFiles = createResource({
	url: "indian_hrms_compliance.api.get_attachments",
	params: {
		dt: props.modelValue.doctype,
		dn: props.modelValue.name,
	},
})

const docPermissions = createResource({
	url: "frappe.client.get_doc_permissions",
	params: { doctype: props.modelValue.doctype, docname: props.modelValue.name },
	auto: true,
})

const permittedWriteFields = createResource({
	url: "indian_hrms_compliance.api.get_permitted_fields_for_write",
	params: { doctype: props.modelValue.doctype },
	auto: true,
})

const sessionEmployee = inject("$employee")

function hasPermission(action) {
	const isOwn = document?.doc?.employee === sessionEmployee?.data?.name
	// the server lets nobody decide their own request (hr/request_approvers.py): no buttons for it
	if (action === "submit" && isOwn && ["Leave Application", "Shift Request", "Expense Claim"].includes(props.modelValue.doctype)) {
		if (barredFromOwn()) return false
	}
	if (action === "approval" && props.modelValue.doctype === "Leave Application"){
		if (isOwn && barredFromOwn()) return false
		return permittedWriteFields.data?.includes(approvalField.value)
	}
	return docPermissions.data?.permissions[action]
}

function barredFromOwn() {
	if (props.modelValue.doctype === "Leave Application") return settings.data?.prevent_self_leave_approval
	if (props.modelValue.doctype === "Expense Claim") return settings.data?.prevent_self_expense_approval
	return true
}

const currency = computed(() => {
	let docCurrency = document?.doc?.currency

	if (!docCurrency && document?.doc?.company) {
		docCurrency = getCompanyCurrency(document?.doc?.company)
	}
	return docCurrency
})

const fieldsWithValues = computed(() => {
	return props.fields.filter((field) => {
		if (field.fieldtype === "Currency") {
			field.value = formatCurrency(
				document.doc?.[field.fieldname],
				currency.value
			)
		} else {
			if (field.fieldtype === "Table") {
				// dynamically loading child table component as per config
				// does not work with @ alias due to vite's import analysis
				field.component = defineAsyncComponent(() =>
					import(`../components/${field.componentName}.vue`)
				)
			}
			field.value =
				document?.doc?.[field.fieldname] || props.modelValue[field.fieldname]

			if (props.modelValue.doctype === "Leave Application" && field.fieldname === "status")
				field.value = getLeaveStatus(document.doc || props.modelValue)
		}

		return field.value
	})
})

const approvalField = computed(() => {
	return props.modelValue.doctype === "Expense Claim"
		? "approval_status"
		: "status"
})

// Only the requesting employee sees "Resubmit", and only while the request is
// pending clarification.
const canResubmit = computed(() => {
	const doc = document?.doc
	if (!doc || doc.doctype !== "Attendance Request") return false
	if (doc.status !== "Needs Clarification" || doc.docstatus !== 0) return false
	return doc.employee === sessionEmployee?.data?.name
})

const onResubmit = () => {
	resubmitting.value = true
	resubmitAttendanceRequest.submit(
		{ name: props.modelValue.name },
		{
			onSuccess() {
				resubmitting.value = false
				modalController.dismiss()
				toast({
					title: __("Success"),
					text: __("Resubmitted successfully!"),
					icon: "check-circle",
					position: "bottom-center",
					iconClasses: "text-green-500",
				})
			},
			onError(err) {
				resubmitting.value = false
				toast({
					title: __("Error"),
					text: err?.messages?.[0] || __("Resubmit failed!"),
					icon: "alert-circle",
					position: "bottom-center",
					iconClasses: "text-red-500",
				})
			},
		}
	)
}

const getSuccessMessage = ({ status = "", docstatus = 0 }) => {
	if (status) {
		return __("{0} successfully!", [__(status)])
	} else if (docstatus) {
		return __("Document {0} successfully!", [
			docstatus === 1 ? __("submitted") : __("cancelled")]
		)
	}
}

const getFailureMessage = ({ status = "", docstatus = 0 }) => {
	if (status) {
		return __("{0} failed!", [status === __("Approved") ? __("Approval") : __("Rejection")])
	} else if (docstatus) {
		return __('Document {0} failed!', [docstatus === 1 ? __("submission") : __("cancellation")])
	}
}

const plainText = (html) =>
	new DOMParser().parseFromString(html || "", "text/html").body.textContent.trim()

const updateDocumentStatus = ({ status = "", docstatus = 0 }) => {
	let updateValues = {}

	if (status) updateValues[approvalField.value] = status
	if (docstatus) updateValues.docstatus = docstatus

	document.setValue.submit(
		{ ...updateValues },
		{
			onSuccess() {
				if (docstatus !== 0) modalController.dismiss()

				toast({
					title: __("Success"),
					text: getSuccessMessage({ status, docstatus }),
					icon: "check-circle",
					position: "bottom-center",
					iconClasses: "text-green-500",
				})
			},
			onError(error) {
				toast({
					title: __("Error"),
					// the reason, such as a missing medical certificate, tells what to do next
					text: plainText(error?.messages?.[0]) || getFailureMessage({ status, docstatus }),
					icon: "alert-circle",
					position: "bottom-center",
					iconClasses: "text-red-500",
				})
			},
		}
	)
}

const cancelDocument = () => {
	showCancelDialog.value = false
	updateDocumentStatus({ docstatus: 2 })
}

const openFormView = () => {
	modalController.dismiss()
	router.push({
		name: `${props.modelValue.doctype.replace(/\s+/g, "")}DetailView`,
		params: { id: props.modelValue.name },
	})
}

onMounted(() => {
	workflow.value = useWorkflow(props.modelValue.doctype)
})

</script>

<style scoped>
ion-modal {
	--height: 100%;
}
</style>
