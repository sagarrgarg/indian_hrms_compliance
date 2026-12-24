<template>
	<ion-page>
		<ion-content class="ion-padding">
			<div class="flex flex-col h-screen w-screen">
				<div class="w-full sm:max-w-3xl sm:mx-auto">
					<header
						class="flex flex-row bg-white shadow-sm py-4 px-3 items-center justify-between border-b sticky top-0 z-10"
					>
						<div class="flex flex-row items-center">
							<Button
								variant="ghost"
								class="!ps-0 hover:bg-white"
								@click="router.back()"
							>
								<FeatherIcon name="chevron-left" class="h-5 w-5" />
							</Button>
							<h2 class="text-xl font-semibold text-gray-900">{{ __("Profile") }}</h2>
						</div>
					</header>

					<div class="flex flex-col items-center mt-5 p-4">
						<!-- Profile Image -->
						<img
							v-if="user.data.user_image"
							class="h-24 w-24 rounded-full object-cover"
							:src="user.data.user_image"
							:alt="user.data.first_name"
						/>
						<div
							v-else
							class="flex items-center justify-center bg-gray-200 uppercase text-gray-600 h-24 w-24 rounded-full object-cover"
						>
							{{ user.data.first_name[0] }}
						</div>

						<div class="flex flex-col gap-1.5 items-center mt-2 mb-5">
							<span v-if="employee" class="text-lg font-bold text-gray-900">{{
								employee?.data?.employee_name
							}}</span>
							<span v-if="employee" class="font-normal text-sm text-gray-500">{{
								employee?.data?.designation
							}}</span>
							<span v-if="employee" class="font-normal text-xs text-gray-400">{{
								employee?.data?.company
							}}</span>
						</div>

						<!-- Actions kept out of the daily Home view -->
						<QuickLinks :items="actionLinks" :title="__('Requests & Privacy')" />

						<!-- Profile Links -->
						<div class="flex flex-col gap-5 my-4 w-full">
							<div class="flex flex-col bg-white rounded">
								<div
									class="flex flex-row cursor-pointer flex-start p-4 items-center justify-between border-b"
									v-for="link in profileLinks"
									:key="link.title"
									@click="openInfoModal(link)"
								>
									<div class="flex flex-row items-center gap-3 grow">
										<FeatherIcon
											:name="link.icon"
											class="h-5 w-5 text-gray-500"
										/>
										<div class="text-base font-normal text-gray-800">
											{{ link.title }}
										</div>
									</div>
									<FeatherIcon
										name="chevron-right"
										class="h-5 w-5 text-gray-500"
									/>
								</div>
							</div>
						</div>

						<!-- Settings -->
						<div
							class="flex flex-col gap-5 my-4 w-full"
						>
							<div class="flex flex-col bg-white rounded">
								<router-link
									:to="{ name: 'Settings' }"
									class="flex flex-row cursor-pointer flex-start p-4 items-center justify-between border-b"
								>
									<div class="flex flex-row items-center gap-3 grow">
										<FeatherIcon
											name="settings"
											class="h-5 w-5 text-gray-500"
										/>
										<div class="text-base font-normal text-gray-800">
											{{ __("Settings") }}
										</div>
									</div>
									<FeatherIcon
										name="chevron-right"
										class="h-5 w-5 text-gray-500"
									/>
								</router-link>
							</div>
						</div>

						<Button
							@click="logout"
							variant="outline"
							theme="red"
							class="w-full shadow py-4 mt-5"
						>
							<template #prefix>
								<FeatherIcon name="log-out" class="w-4" />
							</template>
							{{ __("Log Out") }}
						</Button>
					</div>
				</div>
			</div>

			<ion-modal
				ref="modal"
				:is-open="isInfoModalOpen"
				@didDismiss="closeInfoModal"
				:initial-breakpoint="1"
				:breakpoints="[0, 1]"
			>
				<ProfileInfoModal
					v-if="selectedItem"
					:title="selectedItem.title"
					:data="
						selectedItem.fields.map((field) => {
							const [label, fieldtype] = getFieldInfo(field)
							return {
								fieldname: field,
								value: getFieldValue(field),
								label: label,
								fieldtype: fieldtype,
							}
						})
					"
				/>
			</ion-modal>

	</ion-content>
</ion-page>
</template>

<script setup>
import { computed, inject, markRaw, ref, watch, onMounted, onBeforeUnmount } from "vue"
import { useRouter } from "vue-router"
import { IonContent, IonModal, IonPage } from "@ionic/vue"
import { FeatherIcon, createResource, toast } from "frappe-ui"

import { showErrorAlert } from "@/utils/dialogs"
import { formatCurrency } from "@/utils/formatters"

import ProfileInfoModal from "@/components/ProfileInfoModal.vue"
import QuickLinks from "@/components/QuickLinks.vue"
import LeaveIcon from "@/components/icons/LeaveIcon.vue"
import EmployeeAdvanceIcon from "@/components/icons/EmployeeAdvanceIcon.vue"
import PrivacyIcon from "@/components/icons/PrivacyIcon.vue"
import ExitIcon from "@/components/icons/ExitIcon.vue"
import SalaryIcon from "@/components/icons/SalaryIcon.vue"
import PolicyIcon from "@/components/icons/PolicyIcon.vue"
import DocumentIcon from "@/components/icons/DocumentIcon.vue"
import AssetIcon from "@/components/icons/AssetIcon.vue"

import { arePushNotificationsEnabled } from "@/data/notifications"

const DOCTYPE = "Employee"

const socket = inject("$socket")
const session = inject("$session")
const user = inject("$user")
const employee = inject("$employee")
const __ = inject("$translate")

const router = useRouter()

// Moved off the daily Home: one-time / non-daily / sensitive actions.
const actionLinks = [
	{ icon: markRaw(PolicyIcon), title: __("Request Profile Update"), route: "EditProfile", color: "indigo" },
	{ icon: markRaw(PolicyIcon), title: __("My Update Requests"), route: "MyProfileUpdates", color: "sky" },
	{ icon: markRaw(LeaveIcon), title: __("Request Leave"), route: "LeaveApplicationFormView", color: "emerald" },
	{ icon: markRaw(EmployeeAdvanceIcon), title: __("Request an Advance"), route: "EmployeeAdvanceFormView", color: "teal" },
	{ icon: markRaw(SalaryIcon), title: __("Tax Declaration"), route: "TaxDeclaration", color: "amber" },
	{ icon: markRaw(DocumentIcon), title: __("My Documents"), route: "MyDocuments", color: "cyan" },
	{ icon: markRaw(AssetIcon), title: __("Asset Requests"), route: "AssetRequests", color: "violet" },
	{ icon: markRaw(PrivacyIcon), title: __("Privacy & Consent"), route: "PrivacyDashboard", color: "lime" },
	{ icon: markRaw(ExitIcon), title: __("Resignation & Exit"), route: "ExitDashboard", color: "rose" },
]

const profileLinks = [
	{
		icon: "user",
		title: __("Employee Details"),
		fields: [
			"employee_name",
			"employee_number",
			"gender",
			"date_of_birth",
			"date_of_joining",
			"blood_group",
		],
	},
	{
		icon: "file",
		title: __("Company Information"),
		fields: [
			"company",
			"department",
			"designation",
			"branch",
			"grade",
			"reports_to",
			"employment_type",
		],
	},
	{
		icon: "book",
		title: __("Contact Information"),
		fields: [
			"cell_number",
			"personal_email",
			"company_email",
			"preferred_email",
		],
	},
	{
		icon: "dollar-sign",
		title: __("Salary Information"),
		fields: [
			"ctc",
			"payroll_cost_center",
			"pan_number",
			"provident_fund_account",
			"salary_mode",
			"bank_name",
			"bank_ac_no",
			"ifsc_code",
			"micr_code",
			"iban",
		],
	},
]

const isInfoModalOpen = ref(false)
const selectedItem = ref(null)

const allowPushNotifications = computed(
	() =>
		window.frappe?.boot.push_relay_server_url &&
		arePushNotificationsEnabled.data
)

const openInfoModal = async (request) => {
	selectedItem.value = request
	isInfoModalOpen.value = true
}

const closeInfoModal = async (_request) => {
	isInfoModalOpen.value = false
	selectedItem.value = null
}

// the person's own bank account, PAN and pay are closed on the Employee record itself, where
// others could read them; this returns them for oneself only
const employeeDoc = createResource({
	url: "indian_hrms_compliance.api.get_my_profile_details",
	auto: true,
	transform: (data) => {
		data.ctc = formatCurrency(data.ctc, data.salary_currency)
		return data
	},
})

const reportsToName = createResource({
	url: "indian_hrms_compliance.api.get_reports_to_employee_name",
})

watch(
	() => employeeDoc.data?.reports_to,
	(reports_to) => {
		if (reports_to) {
			reportsToName.submit({ employee: reports_to })
		}
	}
)

const employeeDocType = createResource({
	url: "indian_hrms_compliance.api.get_doctype_fields",
	params: { doctype: DOCTYPE },
	auto: true,
})

const getFieldInfo = (fieldname) => {
	const field = employeeDocType.data?.find(
		(field) => field.fieldname === fieldname
	)
	return [__(field?.label, null, "Employee"), field?.fieldtype]
}

const getFieldValue = (fieldname) => {
	const details = employeeDoc.data || {}
	if (fieldname === "employee_number" && !details[fieldname]) {
		return details.name
	}
	if (fieldname === "reports_to") {
		return reportsToName.data || details[fieldname]
	}
	return details[fieldname]
}

const logout = async () => {
	try {
		await session.logout.submit()
	} catch (e) {
		const msg = __("An error occurred while attempting to log out!")
		console.error(msg, e)
		showErrorAlert(msg)
	}
}



function onListUpdate(data) {
	if (data.doctype === DOCTYPE && data.name === employee.data.name) employeeDoc.reload()
}

onMounted(() => {
	socket.emit("doctype_subscribe", DOCTYPE)
	socket.on("list_update", onListUpdate)
})

onBeforeUnmount(() => {
	socket.emit("doctype_unsubscribe", DOCTYPE)
	socket.off("list_update", onListUpdate) // only ours: other screens listen too
})
</script>
