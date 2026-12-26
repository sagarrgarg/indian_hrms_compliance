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
							<h2 class="text-xl font-semibold text-gray-900">{{ __("Notifications") }} </h2>
						</div>
					</header>

					<div class="flex flex-col gap-4 mt-5 p-4">
						<div class="flex flex-row justify-between items-center">
							<div
								class="text-lg text-gray-800 font-semibold"
								v-if="unreadNotificationsCount.data"
							>
								{{ __("{0} Unread", [unreadNotificationsCount.data]) }}
							</div>
							<div class="flex ms-auto gap-1">
								<Button
									v-if="allowPushNotifications"
									variant="outline"
									@click="router.push({ name: 'Settings' })"
								>
									<template #prefix>
										<FeatherIcon name="settings" class="w-4" />
									</template>
									{{ __("Settings") }}
								</Button>
								<Button
									v-if="unreadNotificationsCount.data"
									variant="outline"
									@click="markAllAsRead.submit"
									:loading="markAllAsRead.loading"
								>
									<template #prefix>
										<FeatherIcon name="check-circle" class="w-4" />
									</template>
									{{ __("Mark all as read") }}
								</Button>
							</div>
						</div>

						<div
							class="flex flex-col bg-white rounded"
							v-if="notifications.data?.length"
						>
							<component
								:is="getItemRoute(item) ? RouterLink : 'div'"
								:class="[
									'flex flex-row items-start p-4 justify-between border-b before:mt-3',
									`before:content-[''] before:me-2 before:shrink-0 before:w-1.5 before:h-1.5 before:rounded-full`,
									item.read ? 'bg-white-500' : 'before:bg-blue-500',
								]"
								v-for="item in notifications.data"
								:key="item.name"
								:to="getItemRoute(item)"
								@click="markAsRead(item.name)"
							>
								<EmployeeAvatar :userID="item.from_user" size="lg" />
								<div class="flex flex-col gap-0.5 grow ms-3">
									<div
										class="text-sm leading-5 font-normal text-gray-800"
										v-html="item.message"
									></div>
									<div class="text-xs font-normal text-gray-500">
										{{ dayjs(item.creation).fromNow() }}
									</div>
								</div>
							</component>
							
						</div>
						<div v-if="notifications.data?.length && notifications.hasNextPage" class="flex">
							<Button
								variant="outline"
								class="ms-auto"
								@click="loadMore"
							>
								{{ __('Load more') }}
							</Button>
						</div>
						<EmptyState v-else-if="!notifications.data?.length" :message="__('You have no notifications')" />
					</div>
				</div>
			</div>
		</ion-content>
	</ion-page>
</template>

<script setup>
import { IonContent, IonPage } from "@ionic/vue"
import { RouterLink, useRouter } from "vue-router"
import { createResource, FeatherIcon } from "frappe-ui"

import { computed, inject, onMounted, ref } from "vue"
import EmployeeAvatar from "@/components/EmployeeAvatar.vue"
import EmptyState from "@/components/EmptyState.vue"
import { pendingApprovals } from "@/data/approvals"

import {
	unreadNotificationsCount,
	notifications,
	arePushNotificationsEnabled,
} from "@/data/notifications"

const dayjs = inject("$dayjs")
const router = useRouter()
const __ = inject("$translate")
const currentStart = ref(0)
const pageLength = 10


const allowPushNotifications = computed(
	() =>
		window.frappe?.boot.push_relay_server_url &&
		arePushNotificationsEnabled.data
)

const markAllAsRead = createResource({
	url: "indian_hrms_compliance.api.mark_all_notifications_as_read",
	onSuccess() {
		notifications.reload()
	},
})

const markOneAsRead = createResource({
	url: "indian_hrms_compliance.api.mark_notification_as_read",
	onSuccess() {
		unreadNotificationsCount.reload()
	},
})

function markAsRead(name) {
	markOneAsRead.submit({ name })
}

// screens that show the document, other than a form of its own name
const SCREENS = {
	"POSH Complaint": (name) => name && { name: "POSHDetailView", params: { id: name } },
	// several tasks in one message: the list
	Goal: (name) => (name ? { name: "TaskDetailView", params: { id: name } } : { name: "TasksDashboard" }),
	// one's work, its score, and what has to be filed or renewed
	"KRA Assignment": () => ({ name: "TasksDashboard" }),
	"Monthly Score": () => ({ name: "TasksDashboard" }),
	"Compliance Filing": (name) => name && { name: "DueView", params: { id: name } },
	"Exit Request": () => ({ name: "ExitDashboard" }),
	"Employee Grievance": () => ({ name: "GrievancesDashboard" }),
	"Employee Policy Acknowledgement": () => ({ name: "PoliciesDashboard" }),
	"Asset Request": () => ({ name: "AssetRequests" }),
	"HRMS Notice": (name) => name && { name: "NoticeDetailView", params: { id: name } },
	"Training Event": (name) => name && { name: "TrainingDetailView", params: { id: name } },
}

function getItemRoute(item) {
	const reference = item.reference_document_name
	if (item.reference_document_type === "Employee Profile Change Request") {
		// one that waits for this user is in the approvals; the rest are about their own record
		return { name: waitsForMe(reference) ? "ApprovalsInbox" : "MyProfileUpdates" }
	}
	if (waitsForMe(reference)) return { name: "ApprovalsInbox" }
	const screen = SCREENS[item.reference_document_type]?.(reference)
	if (screen) return screen
	const doctype = (item.reference_document_type || "").replace(/\s+/g, "")
	// No document yet (e.g. a missing attendance alert): open the form to raise one.
	if (!item.reference_document_name && router.hasRoute(`${doctype}FormView`)) {
		return { name: `${doctype}FormView` }
	}
	if (doctype && item.reference_document_name && router.hasRoute(`${doctype}DetailView`)) {
		return { name: `${doctype}DetailView`, params: { id: item.reference_document_name } }
	}
	return null // nothing in the app shows it; reading the message is all there is
}

const waitsForMe = (name) =>
	Boolean(name) && (pendingApprovals.data || []).some((item) => item.name === name)

onMounted(() => {
	notifications.start = 0,
	notifications.pageLength = 10,
	notifications.fetch()
})

function loadMore() {
	currentStart.value += pageLength
	notifications.start = currentStart.value
	notifications.pageLength = pageLength
	notifications.list.fetch()
}
</script>
