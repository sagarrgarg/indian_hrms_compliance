<template>
	<BaseLayout :pageTitle="__('Approvals')" back>
		<template #body>
			<div class="flex flex-col mt-7 mb-7 px-4 py-4 gap-5">
				<div class="flex flex-col gap-1 bg-white rounded p-4 items-center">
					<span class="text-3xl font-bold text-gray-900">
						{{ items.length }}
					</span>
					<span class="text-xs text-gray-500 text-center">
						{{ __("Pending Approvals") }}
					</span>
				</div>

				<div v-if="missing.length" class="bg-amber-50 border border-amber-200 rounded p-4 text-sm text-amber-800">
					{{ __("Could not load: {0}. Pull down to try again, or tell HR.", [missing.join(", ")]) }}
				</div>

				<Button variant="subtle" @click="router.push({ name: 'GrantRequestForm' })">
					<template #prefix><FeatherIcon name="plus" class="h-4 w-4" /></template>
					{{ __("Request a Grant (Incentive / Bonus)") }}
				</Button>

				<ion-segment v-model="activeTab" mode="md" scrollable>
					<ion-segment-button value="All">
						<ion-label>{{ __("All") }}</ion-label>
					</ion-segment-button>
					<ion-segment-button
						v-for="cat in categories"
						:key="cat"
						:value="cat"
					>
						<ion-label>{{ __(cat) }}</ion-label>
					</ion-segment-button>
				</ion-segment>

				<div class="flex flex-col gap-3">
					<ApprovalCard
						v-for="item in filteredItems"
						:key="`${item.doctype}:${item.name}`"
						:item="item"
						@actioned="reload"
					/>
					<EmptyState
						v-if="!pendingApprovals.loading && !filteredItems.length"
						:message="__('You\'re all caught up')"
					/>
				</div>
			</div>
		</template>
	</BaseLayout>
</template>

<script setup>
import { ref, computed, inject, onMounted } from "vue"
import { IonSegment, IonSegmentButton, IonLabel } from "@ionic/vue"
import { Button, FeatherIcon } from "frappe-ui"
import { useRouter } from "vue-router"

import BaseLayout from "@/components/BaseLayout.vue"
import EmptyState from "@/components/EmptyState.vue"
import ApprovalCard from "@/components/ApprovalCard.vue"
import { useListUpdate } from "@/composables/realtime"

import { pendingApprovals } from "@/data/approvals"

const socket = inject("$socket")

const router = useRouter()
const activeTab = ref("All")

const categories = [
	"Leave",
	"Expense",
	"Advance",
	"Shift",
	"Attendance",
	"Task",
	"Exit",
	"Profile Update",
	"Onboarding",
	"Grievance",
	"Compensation",
]

// The 9 doctypes that can drop a row into the inbox. We subscribe to all so
// changes initiated outside the PWA (e.g., HR cancelling a Leave on the Desk)
// still trigger a refresh here — the backend's refetch_resource event covers
// PWA-initiated mutations, this list_update covers everything else.
const INBOX_DOCTYPES = [
	"Leave Application",
	"Expense Claim",
	"Employee Advance",
	"Shift Request",
	"Attendance Request",
	"Exit Request",
	"Goal",
	"Employee Profile Change Request",
	"Employee Onboarding Application",
	"Employee Grievance",
	"Additional Salary",
	"Salary Structure",
	"Salary Structure Assignment",
	"KRA Assignment",
]

// a part of the list that failed on the server comes as a row with `failed`, its name
const items = computed(() => (pendingApprovals.data || []).filter((i) => !i.failed))
const missing = computed(() =>
	(pendingApprovals.data || []).filter((i) => i.failed).map((i) => __(i.failed))
)

const filteredItems = computed(() => {
	if (activeTab.value === "All") return items.value
	return items.value.filter((i) => i.category === activeTab.value)
})

const reload = () => pendingApprovals.reload()
useListUpdate(socket, INBOX_DOCTYPES, reload)
onMounted(reload)
</script>
