<template>
	<BaseLayout :pageTitle="__('My Work')" back>
		<template #body>
			<div class="flex flex-col mt-5 mb-7 px-4 py-2 gap-5">
				<!-- everything together; whoever works for several companies may look at one -->
				<select
					v-if="companies.length > 1"
					v-model="company"
					:aria-label="__('Company')"
					class="company-filter w-full truncate rounded-lg border border-gray-200 bg-white py-2.5 text-sm text-gray-900"
				>
					<option value="">{{ __("All companies") }} ({{ openCount("") }})</option>
					<option v-for="one in companies" :key="one.name" :value="one.name">
						{{ one.name }} ({{ one.open }})
					</option>
				</select>

				<!-- Summary tiles -->
				<div class="grid grid-cols-4 gap-2">
					<SummaryTile
						:value="summary.due_today"
						:label="__('Due Today')"
						color="text-gray-900"
					/>
					<SummaryTile
						:value="summary.adhoc_open"
						:label="__('Ad-hoc')"
						color="text-indigo-600"
					/>
					<SummaryTile
						:value="summary.overdue"
						:label="__('Overdue')"
						color="text-red-600"
					/>
					<SummaryTile
						:value="summary.completed_this_week"
						:label="__('Done')"
						color="text-green-600"
					/>
				</div>

				<WorkToAccept
					v-for="sheet in work.to_accept"
					:key="sheet.name"
					:sheet="sheet"
					@done="myWork.reload()"
				/>

				<!-- Always-visible primary action: self-assign or assign to team -->
				<button
					class="flex items-center justify-center gap-2 w-full py-3 rounded-xl bg-indigo-600 text-white text-sm font-medium active:scale-[0.99]"
					@click="$router.push({ name: 'AssignTeamTask' })"
				>
					<FeatherIcon name="plus" class="h-4 w-4" />
					{{ __("Add Task") }}
				</button>

				<EmptyState
					v-if="myTasksDashboard.loading && !myTasksDashboard.data"
					:message="__('Loading your tasks...')"
				/>

				<!-- What has to be filed or renewed: it hangs on the KRA, or on the person -->
				<div v-if="work.due?.length" class="flex flex-col gap-2">
					<h3 class="text-base font-semibold text-gray-900">
						{{ __("Returns and Documents") }}
						<span class="text-sm font-normal text-gray-500">({{ work.due.length }})</span>
					</h3>
					<router-link
						v-for="row in work.due"
						:key="row.name"
						:to="{ name: 'DueView', params: { id: row.name } }"
						class="flex items-center justify-between bg-white rounded p-4"
					>
						<span class="flex flex-col gap-0.5">
							<span class="text-base font-medium text-gray-800">
								{{ row.title }}{{ row.period ? ` · ${row.period}` : "" }}
							</span>
							<span class="text-xs text-gray-500">{{ row.company }}</span>
						</span>
						<span
							class="shrink-0 text-sm font-medium"
							:class="row.days_left < 0 ? 'text-red-600' : row.days_left <= 7 ? 'text-amber-600' : 'text-gray-600'"
						>
							{{ whenDue(row) }}
						</span>
					</router-link>
				</div>

				<!-- Stacked sections — partitioned so a task appears in exactly one bucket -->
				<TaskSection
					:title="__('Overdue')"
					:tasks="overdue"
					indicator="red"
					empty-hint=""
				/>
				<TaskSection
					:title="__('Today')"
					:tasks="today"
					indicator="amber"
					empty-hint=""
				/>
				<TaskSection
					:title="__('Ad-hoc')"
					:subtitle="__('One-off tasks you or your manager added')"
					:tasks="adhoc"
					indicator="indigo"
					empty-hint=""
				/>
				<TaskSection
					:title="__('Upcoming')"
					:tasks="upcoming"
					indicator="gray"
					empty-hint=""
					:collapsible="true"
				/>
				<TaskSection
					:title="__('Done This Week')"
					:tasks="completedWeek"
					indicator="green"
					empty-hint=""
					:collapsible="true"
				/>

				<WorkToAccept
					v-for="sheet in work.assigned"
					:key="sheet.name"
					:sheet="sheet"
					assigned
				/>

				<!-- What the month scores so far, and the months before -->
				<MonthScore
					v-for="row in work.scores"
					:key="row.company"
					:company="row.company"
					:month="row.month"
					:fixed="row.fixed"
				/>

				<!-- A manager writes one line on each month of their people -->
				<div v-if="work.notes?.length" class="flex flex-col gap-2">
					<h3 class="text-base font-semibold text-gray-900">{{ __("Write a Note") }}</h3>
					<button
						v-for="row in work.notes"
						:key="row.name"
						class="flex items-center justify-between bg-white rounded p-4 text-left"
						@click="writeNote(row)"
					>
						<span class="flex flex-col gap-0.5">
							<span class="text-base font-medium text-gray-800">{{ row.employee_name }}</span>
							<span class="text-xs text-gray-500">{{ row.label }}</span>
							<CompanyTag :company="row.company" />
						</span>
						<span class="text-sm font-semibold text-gray-700">{{ Math.round(row.score) }}%</span>
					</button>
				</div>

				<EmptyState
					v-if="
						!myTasksDashboard.loading &&
						!work.due?.length &&
						!work.to_accept?.length &&
						!overdue.length &&
						!today.length &&
						!adhoc.length &&
						!upcoming.length &&
						!completedWeek.length
					"
					:message="__('No tasks here. Tap “Add Task” to capture one for yourself or your team.')"
				/>
			</div>
		</template>
	</BaseLayout>
</template>

<script setup>
import { computed, h, inject, onMounted, ref } from "vue"
import { alertController } from "@ionic/vue"
import { FeatherIcon, createResource } from "frappe-ui"

const __ = inject("$translate")
const socket = inject("$socket")
const dayjs = inject("$dayjs")

import BaseLayout from "@/components/BaseLayout.vue"
import CompanyTag from "@/components/CompanyTag.vue"
import EmptyState from "@/components/EmptyState.vue"
import MonthScore from "@/components/MonthScore.vue"
import TaskCard from "@/components/TaskCard.vue"
import WorkToAccept from "@/components/WorkToAccept.vue"

import { useListUpdate } from "@/composables/realtime"
import { myTasksDashboard, myWork } from "@/data/tasks"
import { showError, showSuccess } from "@/utils/toasts"

// --- Small inline components -------------------------------------------------

const SummaryTile = (props) =>
	h("div", { class: "flex flex-col gap-1 bg-white rounded p-3 items-center" }, [
		h("span", { class: `text-2xl font-bold ${props.color}` }, props.value ?? 0),
		h("span", { class: "text-xs text-gray-500 text-center" }, props.label),
	])
SummaryTile.props = ["value", "label", "color"]

const INDICATOR_DOT = {
	red: "bg-red-500",
	amber: "bg-amber-500",
	indigo: "bg-indigo-500",
	gray: "bg-gray-400",
	green: "bg-green-500",
}

function TaskSection(props) {
	if (!props.tasks?.length) return null
	const dot = INDICATOR_DOT[props.indicator] || "bg-gray-400"
	const header = h(
		"div",
		{ class: "flex items-center gap-2 mt-2 mb-1" },
		[
			h("span", { class: `inline-block h-2 w-2 rounded-full ${dot}` }),
			h("h3", { class: "text-base font-semibold text-gray-900" }, props.title),
			h("span", { class: "text-sm text-gray-500" }, `(${props.tasks.length})`),
		]
	)
	const subtitle = props.subtitle
		? h("p", { class: "text-xs text-gray-500 -mt-1 mb-1" }, props.subtitle)
		: null
	const list = h(
		"div",
		{ class: "flex flex-col gap-2" },
		props.tasks.map((t) => h(TaskCard, { task: t, key: t.name }))
	)
	if (!props.collapsible) {
		return h("div", { class: "flex flex-col gap-1" }, [header, subtitle, list])
	}
	// <details> gives a free a11y-friendly expander.
	return h(
		"details",
		{ class: "flex flex-col gap-1" },
		[
			h("summary", { class: "cursor-pointer list-none" }, [header, subtitle]),
			list,
		]
	)
}
TaskSection.props = ["title", "subtitle", "tasks", "indicator", "emptyHint", "collapsible"]

// --- State -----------------------------------------------------------------

const data = computed(() => myTasksDashboard.data || {})
const company = ref("")
const of = (rows, name) => (rows || []).filter((row) => !name || row.company === name)

const work = computed(() => {
	const all = myWork.data || {}
	const parts = ["to_accept", "assigned", "scores", "notes", "due"]
	return Object.fromEntries(parts.map((part) => [part, of(all[part], company.value)]))
})
const today = computed(() => of(data.value.today, company.value))
const adhoc = computed(() => of(data.value.adhoc, company.value))
const upcoming = computed(() => of(data.value.upcoming, company.value))
const overdue = computed(() => of(data.value.overdue, company.value))
const completedWeek = computed(() => of(data.value.completed_week, company.value))
const summary = computed(() => {
	if (!company.value) return data.value.summary || {}
	const now = dayjs().format("YYYY-MM-DD")
	return {
		due_today: today.value.length + adhoc.value.filter((t) => t.due_date === now).length,
		adhoc_open: adhoc.value.length,
		overdue: overdue.value.filter((t) => !t.awaiting_approval).length,
		completed_this_week: completedWeek.value.length,
	}
})

// what waits in each company
const waiting = computed(() => {
	const { today, adhoc, upcoming, overdue } = data.value
	const { to_accept, notes, due } = myWork.data || {}
	return [today, adhoc, upcoming, overdue, to_accept, notes, due].flatMap((rows) => rows || [])
})
const openCount = (name) => of(waiting.value, name).length
const companies = computed(() => {
	const { completed_week } = data.value
	const { assigned, scores } = myWork.data || {}
	const rows = [...waiting.value, ...(completed_week || []), ...(assigned || []), ...(scores || [])]
	return [...new Set(rows.map((row) => row.company).filter(Boolean))]
		.sort((a, b) => a.localeCompare(b))
		.map((name) => ({ name, open: openCount(name) }))
})

function whenDue(row) {
	if (row.days_left < 0) return __("{0} days late", [-row.days_left])
	return row.days_left === 0 ? __("Today") : __("in {0} days", [row.days_left])
}

const noteResource = createResource({
	url: "indian_hrms_compliance.hr.doctype.monthly_score.monthly_score.write_note",
})
async function writeNote(row) {
	const alert = await alertController.create({
		header: `${row.employee_name}, ${row.label}`,
		message: __("What went well, and what to do better next month."),
		inputs: [{ name: "note", type: "textarea" }],
		buttons: [
			{ text: __("Cancel"), role: "cancel" },
			{ text: __("Save"), role: "confirm" },
		],
	})
	await alert.present()
	const { role, data: given } = await alert.onDidDismiss()
	const note = (given?.values?.note || "").trim()
	if (role !== "confirm" || !note) return
	try {
		await noteResource.submit({ name: row.name, note })
		showSuccess(__("Saved"))
		myWork.reload()
	} catch (e) {
		showError(e?.messages?.[0] || __("Could not save"))
	}
}

// Goal is the only doctype that lands new tasks here (Task Instance = Goal).
// Subscribing makes externally-created tasks (scheduler, manager, etc.) show
// up live; the backend's refetch_resource push covers PWA-initiated changes.
useListUpdate(socket, "Goal", () => myTasksDashboard.reload())
onMounted(() => {
	myWork.reload()
	myTasksDashboard.reload()
})
</script>
