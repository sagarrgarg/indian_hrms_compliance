<template>
	<BaseLayout>
		<template #body>
			<div class="min-h-full bg-gray-50">
				<div class="flex flex-col my-5 p-4 gap-4">
					<CheckInPanel />

					<PolicyAckBanner
						:count="pendingPolicyCount"
						:overdue-count="overduePolicyCount"
					/>

					<PreviewList
						v-if="noticeItems.length"
						:title="__('Notices')"
						:items="noticeItems"
						:more-to="{ name: 'NoticesDashboard' }"
						:max="3"
					/>

					<div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
						<TaskCalendar :tasks="tasks" />
						<PreviewList
							:title="__('My Work')"
							:items="taskItems"
							:empty="__('No pending tasks 🎉')"
							:more-to="{ name: 'TasksDashboard' }"
						/>
					</div>

					<QuickLinks :items="quickLinks" :title="__('Quick Links')" />
					<RequestPanel />
				</div>
			</div>
		</template>
	</BaseLayout>
</template>

<script setup>
import { computed, inject, markRaw, onMounted } from "vue"

import { useRouter } from "vue-router"

import { maybePromptForPush } from "@/composables/usePushPrompt"
import { setupNativePush } from "@/composables/useNativePush"
import { maybeShowPolicyAckGate, getOverduePolicies } from "@/composables/usePolicyAckGate"
import CheckInPanel from "@/components/CheckInPanel.vue"
import QuickLinks from "@/components/QuickLinks.vue"
import PolicyAckBanner from "@/components/PolicyAckBanner.vue"
import BaseLayout from "@/components/BaseLayout.vue"
import RequestPanel from "@/components/RequestPanel.vue"
import TaskCalendar from "@/components/home/TaskCalendar.vue"
import PreviewList from "@/components/home/PreviewList.vue"
import { myTasks } from "@/data/tasks"
import { pendingPolicies } from "@/data/policies"
import { notices } from "@/data/notices"
import { myTraining } from "@/data/training"
import AttendanceIcon from "@/components/icons/AttendanceIcon.vue"
import ShiftIcon from "@/components/icons/ShiftIcon.vue"
import ExpenseIcon from "@/components/icons/ExpenseIcon.vue"
import SalaryIcon from "@/components/icons/SalaryIcon.vue"
import PolicyIcon from "@/components/icons/PolicyIcon.vue"
import DocumentIcon from "@/components/icons/DocumentIcon.vue"
import TaskIcon from "@/components/icons/TaskIcon.vue"
import TrainingIcon from "@/components/icons/TrainingIcon.vue"
import GrievanceIcon from "@/components/icons/GrievanceIcon.vue"
import POSHIcon from "@/components/icons/POSHIcon.vue"
import ApprovalsIcon from "@/components/icons/ApprovalsIcon.vue"
import CockpitIcon from "@/components/icons/CockpitIcon.vue"
import TeamIcon from "@/components/icons/TeamIcon.vue"
import { canViewCockpit } from "@/data/cockpit"
import { todayISO } from "@/utils/today"

const __ = inject("$translate")
const router = useRouter()
const employee = inject("$employee")

// Right after login the user lands here.
//   • Native (Kaam shell): register for native push + subscribe this device to
//     the site. The OS permission prompt is shown by the native plugin.
//   • Web (browser PWA): show the soft web-push prompt. Where HR Settings makes
//     notifications compulsory, components/PushGate.vue has asked before.
onMounted(() => {
	myTasks.reload()
	setupNativePush(router)
	// A beat later, so they don't fight the first paint.
	setTimeout(async () => {
		// Hard-stop tier of the policy nudge: if any acknowledgement is overdue,
		// show the blocking gate. Only fall back to the soft push-permission
		// prompt when the gate didn't fire, so the two never stack.
		const gated = await maybeShowPolicyAckGate(__, router)
		if (!gated) maybePromptForPush(__)
	}, 1200)
})

// Day-to-day actions only. Privacy/Consent, Resignation & Exit, Leave and
// Advance live under Profile (deliberate — not daily, and not nudges).
const allLinks = [
	{
		icon: markRaw(CockpitIcon),
		title: __("HR Cockpit"),
		route: "Cockpit",
		color: "indigo",
		hrOnly: true,
	},
	{
		icon: markRaw(ApprovalsIcon),
		title: __("Approvals"),
		route: "ApprovalsInbox",
		color: "amber",
	},
	{
		icon: markRaw(TeamIcon),
		title: __("My Team"),
		route: "MyTeam",
		color: "emerald",
	},
	{
		icon: markRaw(AttendanceIcon),
		title: __("Org Attendance"),
		route: "OrgAttendance",
		color: "teal",
		hrOnly: true,
	},
	{
		icon: markRaw(AttendanceIcon),
		title: __("Request Attendance"),
		route: "AttendanceRequestFormView",
		color: "sky",
	},
	{
		icon: markRaw(ShiftIcon),
		title: __("Request a Shift"),
		route: "ShiftRequestFormView",
		color: "violet",
	},
	{
		icon: markRaw(ExpenseIcon),
		title: __("Claim an Expense"),
		route: "ExpenseClaimFormView",
		color: "orange",
	},
	{
		icon: markRaw(SalaryIcon),
		title: __("View Salary Slips"),
		route: "SalarySlipsDashboard",
		color: "blue",
	},
	{
		icon: markRaw(TaskIcon),
		title: __("My Work"),
		route: "TasksDashboard",
		color: "fuchsia",
	},
	{
		icon: markRaw(TrainingIcon),
		title: __("Training"),
		route: "TrainingDashboard",
		color: "rose",
	},
	{
		icon: markRaw(PolicyIcon),
		title: __("Policies and SOPs"),
		route: "PoliciesDashboard",
		color: "cyan",
	},
	{
		icon: markRaw(DocumentIcon),
		title: __("SOP Library"),
		route: "SOPLibrary",
		color: "teal",
	},
	{
		icon: markRaw(GrievanceIcon),
		title: __("Grievances"),
		route: "GrievancesDashboard",
		color: "purple",
	},
	{
		icon: markRaw(POSHIcon),
		title: __("POSH Complaint"),
		route: "POSHDashboard",
		color: "pink",
	},
]

// Pending / overdue policy acknowledgements drive the escalating nudge:
// a count badge on the Policies and SOPs tile, a dismissible Home banner, and (when
// overdue) the blocking gate fired from onMounted.
const pendingPolicyCount = computed(() => (pendingPolicies.data || []).length)
const overduePolicyCount = computed(() => getOverduePolicies().length)

const comingTrainingCount = computed(
	() => (myTraining.data?.coming || []).filter((t) => t.event_status === "Scheduled").length,
)

const quickLinks = computed(() => {
	const badges = {
		PoliciesDashboard: pendingPolicyCount.value,
		TrainingDashboard: comingTrainingCount.value,
	}
	return allLinks
		.filter((l) => !l.hrOnly || canViewCockpit.data)
		.map((l) => (badges[l.route] ? { ...l, badge: badges[l.route] } : l))
})

// --- Dashboard previews ---
const noticeItems = computed(() =>
	(notices.data || []).map((n) => ({
		title: n.title,
		subtitle: n.excerpt || (n.has_attachment ? __("Attachment") : ""),
		tone: n.is_new ? "red" : "grey",
		badge: n.is_new ? __("New") : "",
		to: { name: "NoticeDetailView", params: { id: n.name } },
	})),
)

const todayStr = todayISO()
const tasks = computed(() => myTasks.data || [])

const taskItems = computed(() =>
	tasks.value
		.filter((t) => ["Pending", "In Progress"].includes(t.status))
		.sort((a, b) => String(a.due_date || "").localeCompare(String(b.due_date || "")))
		.map((t) => {
			const overdue = t.due_date && String(t.due_date).slice(0, 10) < todayStr
			return {
				title: t.goal_name || t.name,
				subtitle: [
					t.due_date ? __("Due {0}", [t.due_date]) : "",
					employee.data?.company_count > 1 ? t.company : "",
				]
					.filter(Boolean)
					.join(" · "),
				tone: overdue ? "red" : "indigo",
				badge: overdue ? __("Overdue") : t.status,
				to: { name: "TaskDetailView", params: { id: t.name } },
			}
		}),
)
</script>
