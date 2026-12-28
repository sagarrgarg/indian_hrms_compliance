<template>
	<ion-page>
		<ion-header class="ion-no-border">
			<div class="w-full sm:max-w-3xl sm:mx-auto">
				<div
					class="flex flex-row bg-white shadow-sm py-4 px-3 items-center border-b"
				>
					<Button variant="ghost" class="!px-1 mr-1 hover:bg-white" @click="router.back()">
						<FeatherIcon name="chevron-left" class="h-5 w-5" />
					</Button>
					<h2 class="text-xl font-semibold text-gray-900 truncate">
						{{ __("Task") }}
					</h2>
				</div>
			</div>
		</ion-header>

		<ion-content class="ion-no-padding">
			<div class="flex flex-col h-full w-full sm:max-w-3xl sm:mx-auto">
				<div v-if="task" class="flex flex-col gap-5 p-4 pb-28">
					<div class="flex flex-col gap-2">
						<div class="text-xl font-bold text-gray-900">
							{{ task.goal_name }}
						</div>
						<div class="flex flex-row items-center gap-2 flex-wrap">
							<ion-badge v-if="task.kra" color="medium">{{ task.kra }}</ion-badge>
							<ion-badge :color="statusBadge.color">{{ statusBadge.label }}</ion-badge>
							<ion-badge v-if="task.risk_tier === 'Critical'" color="danger">
								{{ __("Critical") }}
							</ion-badge>
							<CompanyTag :company="task.company" />
						</div>
					</div>

					<!-- Sent back by the approver: show WHY, prominently, so the
					     employee knows what to fix before resubmitting. -->
					<div
						v-if="task.was_sent_back && task.approval_notes"
						class="flex flex-col gap-1 rounded border border-amber-200 bg-amber-50 p-3"
					>
						<div class="flex flex-row items-center gap-2 text-sm font-semibold text-amber-800">
							<FeatherIcon name="corner-up-left" class="h-4 w-4" />
							{{ __("Sent back for changes") }}
						</div>
						<div class="text-sm text-amber-900">{{ task.approval_notes }}</div>
					</div>

					<!-- Submitted and waiting on someone else — read-only. -->
					<div
						v-else-if="task.awaiting_approval"
						class="flex flex-row items-center gap-2 rounded border border-blue-200 bg-blue-50 p-3 text-sm text-blue-900"
					>
						<FeatherIcon name="clock" class="h-4 w-4 shrink-0" />
						<span>{{ __("Submitted — awaiting approval.") }}</span>
					</div>

					<!-- Approved: who signed off, and when. The audit trail, shown. -->
					<div
						v-else-if="task.approved_by"
						class="flex flex-col gap-1 rounded border border-green-200 bg-green-50 p-3"
					>
						<div class="flex flex-row items-center gap-2 text-sm font-semibold text-green-800">
							<FeatherIcon name="check-circle" class="h-4 w-4" />
							{{ __("Approved by {0}", [task.approved_by_name]) }}
						</div>
						<div v-if="task.approved_at" class="text-xs text-green-700">
							{{ dayjs(task.approved_at).format("D MMM YYYY, h:mm a") }}
						</div>
						<div v-if="task.approval_notes" class="text-sm text-green-900">
							{{ task.approval_notes }}
						</div>
					</div>

					<div class="flex flex-col gap-3 bg-white rounded p-4">
						<div v-if="task.period_label" class="flex flex-row justify-between">
							<span class="text-sm text-gray-500">{{ __("Period") }}</span>
							<span class="text-sm font-medium text-gray-800">
								{{ task.period_label }}
							</span>
						</div>
						<div v-if="task.due_date" class="flex flex-row justify-between">
							<span class="text-sm text-gray-500">{{ __("Due Date") }}</span>
							<span class="text-sm font-medium text-gray-800">
								{{ dayjs(task.due_date).format("D MMM YYYY") }}
							</span>
						</div>
						<div class="flex flex-row justify-between">
							<span class="text-sm text-gray-500">{{ __("Completion") }}</span>
							<span class="text-sm font-medium text-gray-800">
								{{ task.completion_type || __("Checkbox") }}
							</span>
						</div>
					</div>

					<!-- The SOP: how the job is done, step by step. The ticks are for the
					     doer's own use; what proves the job is asked for below. -->
					<div v-if="sop" class="flex flex-col gap-2 bg-white rounded p-4">
						<div class="flex flex-row items-center justify-between">
							<span class="text-sm font-semibold text-gray-800">
								{{ __("SOP") }}: {{ sop.title }}
							</span>
							<span v-if="sop.version" class="text-xs text-gray-400">
								{{ __("v{0}", [sop.version]) }}
							</span>
						</div>
						<div
							v-if="!sop.steps.length && sop.content_html"
							class="prose prose-sm max-w-none text-gray-800"
							v-html="sop.content_html"
						/>
						<a
							v-if="sop.attachment"
							:href="sop.attachment"
							target="_blank"
							rel="noopener"
							class="text-blue-600 text-sm font-medium"
						>
							{{ __("Open attached document") }}
						</a>
						<ul class="flex flex-col gap-1.5">
							<li
								v-for="(s, i) in sop.steps"
								:key="i"
								class="flex flex-row items-start gap-2 text-sm"
							>
								<input
									type="checkbox"
									class="mt-1 shrink-0"
									:checked="!!checked[i]"
									@change="checked[i] = !checked[i]"
								/>
								<div class="flex flex-col">
									<span :class="checked[i] ? 'text-gray-400 line-through' : 'text-gray-800'">
										{{ s.step_text }}
										<span
											v-if="s.is_control_point"
											class="ml-1 px-1.5 py-0.5 rounded-full text-[10px] bg-red-50 text-red-600"
										>{{ __("Control") }}</span>
									</span>
									<span v-if="s.expected_evidence" class="text-xs text-gray-400">
										{{ __("Evidence") }}: {{ s.expected_evidence }}
									</span>
									<span v-if="s.file || s.link" class="flex flex-row gap-4 text-sm font-medium text-blue-600">
										<a v-if="s.file" :href="s.file" target="_blank" rel="noopener" class="py-1">{{ __("Open the file") }}</a>
										<a v-if="s.link" :href="s.link" target="_blank" rel="noopener" class="py-1">{{ __("Open this screen") }}</a>
									</span>
								</div>
							</li>
						</ul>
					</div>

					<div
						v-if="task.cannot_do_reason"
						class="flex flex-col gap-1 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900"
					>
						<span class="font-semibold">{{ __("Cannot be done. Your manager decides.") }}</span>
						<span>{{ task.cannot_do_reason }}</span>
					</div>

					<!-- Parts of it went to other people before: it is done when theirs are -->
					<div
						v-if="task.has_distributed_children"
						class="flex flex-row items-center gap-2 rounded border border-blue-200 bg-blue-50 p-3 text-sm text-blue-900"
					>
						<FeatherIcon name="users" class="h-4 w-4 shrink-0" />
						<span>{{ __("Parts of it are with your people. It is done when theirs are.") }}</span>
					</div>

					<div v-if="!isLocked" class="flex flex-col gap-4">
						<FormControl
							v-if="task.completion_type === 'Numeric Entry'"
							type="number"
							:label="__('Value')"
							v-model="numericValue"
							:placeholder="__('Enter measured value')"
						/>

						<div v-if="task.needs_file" class="flex flex-col gap-2">
							<label class="text-sm text-gray-600">{{ __("Attachment") }}</label>
							<input
								type="file"
								class="text-sm"
								@change="onFileSelect"
							/>
							<span v-if="uploadedFileUrl || task.task_attachment" class="text-xs text-green-600">
								{{ __("File ready") }}
							</span>
						</div>

						<div v-if="task.delegated_from" class="flex flex-col gap-2">
							<div class="text-xs text-amber-700 bg-amber-50 border border-amber-100 rounded p-2">
								{{ __("Leave cover — delegated from {0}. Record who actually performed it.", [task.delegated_from_name]) }}
							</div>
							<FormControl
								type="autocomplete"
								:label="__('Performed by')"
								:options="employeeOptions"
								v-model="performedBy"
								:placeholder="__('Select employee')"
							/>
						</div>

						<FormControl
							type="textarea"
							:label="__('Notes')"
							v-model="notes"
							:placeholder="__('Optional notes')"
						/>
					</div>

					<GiveJob v-if="!isLocked" :job="task.name" @given="onGiven" />

					<div v-if="isLocked" class="flex flex-col gap-3 bg-gray-50 rounded p-4 border">
						<div
							v-if="task.numeric_value || (task.completion_type === 'Numeric Entry' && (isClosed || isAwaiting))"
							class="flex flex-row justify-between"
						>
							<span class="text-sm text-gray-500">{{ __("Value") }}</span>
							<span class="text-sm font-medium text-gray-800">
								{{ task.numeric_value }}
							</span>
						</div>
						<div v-if="task.task_notes" class="text-sm text-gray-700">
							{{ task.task_notes }}
						</div>
						<a
							v-if="task.task_attachment"
							:href="task.task_attachment"
							target="_blank"
							rel="noopener"
							class="flex flex-row items-center gap-2 text-blue-600 text-sm font-medium"
						>
							<FeatherIcon name="paperclip" class="h-4 w-4" />
							{{ __("View attachment") }}
						</a>
					</div>
				</div>

				<div v-else-if="found.error" class="flex flex-col items-center gap-2 pt-4">
					<EmptyState :message="__('This could not be loaded.')" />
					<Button :loading="found.loading" @click="found.reload().catch(() => {})">{{ __("Try Again") }}</Button>
				</div>
				<EmptyState v-else-if="!found.loading" :message="__('Task not found')" />
			</div>
		</ion-content>

		<ion-footer v-if="task && !isLocked" class="ion-no-border">
			<div class="w-full sm:max-w-3xl sm:mx-auto bg-white p-4 border-t flex flex-row gap-3">
				<Button
					variant="subtle"
					class="w-1/3 py-5 text-base"
					:loading="cannotDo.loading"
					@click="onCannotDo"
				>
					{{ __("Can't Do") }}
				</Button>
				<Button
					variant="solid"
					class="w-full py-5 text-base"
					:loading="completeTask.loading || isUploading"
					:disabled="isSubmitDisabled"
					@click="onComplete"
				>
					{{ requiresApproval ? __("Done, for Approval") : __("Done") }}
				</Button>
			</div>
		</ion-footer>

		<!-- Re-opening an APPROVED task would erase the approver's sign-off, so the
		     API refuses it for the doer. Don't offer a button that always fails. -->
		<ion-footer
			v-else-if="task && task.status === 'Completed' && !task.approved_by"
			class="ion-no-border"
		>
			<div class="w-full sm:max-w-3xl sm:mx-auto bg-white p-4 border-t">
				<Button
					variant="subtle"
					class="w-full py-5 text-base"
					:loading="reopenTask.loading"
					@click="onReopen"
				>
					{{ __("Mark as not completed") }}
				</Button>
			</div>
		</ion-footer>

		<!-- Submitted but not yet decided: let the employee pull it back to fix a
		     mistake instead of waiting for the approver to reject it. -->
		<ion-footer
			v-else-if="task && task.awaiting_approval && !task.approved_by"
			class="ion-no-border"
		>
			<div class="w-full sm:max-w-3xl sm:mx-auto bg-white p-4 border-t">
				<Button
					variant="subtle"
					class="w-full py-5 text-base"
					:loading="reopenTask.loading"
					@click="onReopen"
				>
					{{ __("Withdraw submission") }}
				</Button>
			</div>
		</ion-footer>
	</ion-page>
</template>

<script setup>
import { inject, computed, ref, watch, reactive } from "vue"
import { useRouter } from "vue-router"
import { IonPage, IonHeader, IonContent, IonFooter, IonBadge, alertController } from "@ionic/vue"
import { Button, FormControl, FeatherIcon, toast, createResource } from "frappe-ui"

import CompanyTag from "@/components/CompanyTag.vue"
import EmptyState from "@/components/EmptyState.vue"
import GiveJob from "@/components/GiveJob.vue"
import { FileAttachment } from "@/composables"

import {
	myTasks as tasks,
	myTeam,
	completeTask,
	reopenTask,
	cannotDo,
} from "@/data/tasks"
import { showError, showSuccess } from "@/utils/toasts"

const props = defineProps({
	id: {
		type: String,
		required: true,
	},
})

const __ = inject("$translate")
const dayjs = inject("$dayjs")
const router = useRouter()

const numericValue = ref(null)
const notes = ref("")
const uploadedFileUrl = ref("")
const isUploading = ref(false)
const performedBy = ref(null)

// who can have done a job of leave cover: the team, or the manager who stands in
const employeeOptions = computed(() =>
	(myTeam.data || []).map((e) => ({
		label: e.is_self ? e.employee_name : `${e.employee_name} (${e.name})`,
		value: e.name,
	})),
)

const found = createResource({
	url: "indian_hrms_compliance.api.get_my_task_instance",
	makeParams: () => ({ name: props.id }),
})
watch(() => props.id, () => found.fetch().catch(() => {}), { immediate: true })
const task = computed(() => (found.data?.name === props.id ? found.data : null))
watch(
	() => task.value?.delegated_from,
	(from) => from && !myTeam.data && myTeam.fetch(),
	{ immediate: true },
)
const requiresApproval = computed(() => !!task.value?.requires_approval)

function onGiven() {
	tasks.reload()
	router.back()
}

async function onCannotDo() {
	const alert = await alertController.create({
		header: __("Why can't you do it?"),
		message: __("Your manager gives it to somebody else, or decides that it is not needed."),
		inputs: [{ name: "reason", type: "textarea" }],
		buttons: [
			{ text: __("Cancel"), role: "cancel" },
			{ text: __("Send"), role: "confirm" },
		],
	})
	await alert.present()
	const { role, data } = await alert.onDidDismiss()
	const reason = (data?.values?.reason || "").trim()
	if (role !== "confirm" || !reason) return
	try {
		await cannotDo.submit({ goal_name: task.value.name, reason })
		found.reload()
		tasks.reload()
		showSuccess(__("Sent to your manager"))
	} catch (e) {
		showError(e?.messages?.[0] || __("Could not send"))
	}
}

// The steps of the SOP — a reference the doer follows; local tick state only
// (the task's own completion_type still captures the real evidence).
const sop = ref(null)
const checked = reactive({})
const sopResource = createResource({
	url: "indian_hrms_compliance.hr.doctype.hrms_policy.hrms_policy.get_sop_steps",
	onSuccess(data) {
		// Discard a stale response: if the user has already navigated to a task
		// with a different SOP, this reply is for the wrong one.
		if (data && data.name && data.name !== task.value?.playbook) return
		sop.value = data && data.title ? { ...data, steps: data.steps || [] } : null
	},
})
// Reset the local tick state whenever the task changes — keyed on the task ID,
// not the name of the SOP, so navigating between two tasks that share one SOP
// still clears A's ticks off B.
watch(() => props.id, () => {
	for (const k in checked) delete checked[k]
})
// Fetch (or clear) the checklist when the resolved SOP changes. Keyed on
// the value so it also fires when `tasks.data` loads async after mount and the
// task — and its SOP — first become available.
watch(
	() => task.value?.playbook,
	(name) => {
		sop.value = null
		if (name) sopResource.fetch({ sop: name })
	},
	{ immediate: true },
)
const isClosed = computed(() =>
	["Completed", "Archived", "Closed"].includes(task.value?.status)
)
// Submitted and waiting on an approver: the employee must not be able to
// re-submit or edit their evidence while it's under review.
const isAwaiting = computed(() => !!task.value?.awaiting_approval)
// A distributed parent auto-completes from its children; the head can't tick it
// directly, so lock its completion controls too.
const isLocked = computed(
	() => isClosed.value || isAwaiting.value || !!task.value?.has_distributed_children,
)

const statusBadge = computed(() => {
	const t = task.value
	if (!t) return { label: "", color: "medium" }
	if (t.status === "Completed") return { label: __("Completed"), color: "success" }
	if (isAwaiting.value) return { label: __("Awaiting approval"), color: "primary" }
	if (t.was_sent_back) return { label: __("Sent back"), color: "warning" }
	if (["Archived", "Closed"].includes(t.status))
		return { label: __(t.status), color: "medium" }
	return { label: __(t.status), color: "warning" }
})

const isSubmitDisabled = computed(() => {
	if (task.value?.delegated_from && !performedBy.value?.value) {
		return true
	}
	if (task.value?.completion_type === "Numeric Entry") {
		if (numericValue.value === null || numericValue.value === "") return true
	}
	return Boolean(task.value?.needs_file && !uploadedFileUrl.value && !task.value.task_attachment)
})

async function onFileSelect(e) {
	const file = e.target.files?.[0]
	if (!file) return
	isUploading.value = true
	try {
		const fileAttachment = new FileAttachment(file)
		const fileDoc = await fileAttachment.upload("Goal", props.id, "task_attachment")
		uploadedFileUrl.value = fileDoc?.file_url || ""
	} catch (error) {
		toast({
			title: __("Error"),
			text: __("File upload failed"),
			icon: "alert-circle",
			position: "bottom-center",
			iconClasses: "text-red-500",
		})
	} finally {
		isUploading.value = false
	}
}

function onComplete() {
	const params = { goal_name: props.id }
	if (task.value?.completion_type === "Numeric Entry") {
		params.numeric_value = numericValue.value
	}
	if (notes.value) params.notes = notes.value
	if (uploadedFileUrl.value) params.attachment = uploadedFileUrl.value
	if (task.value?.delegated_from) params.performed_by = performedBy.value?.value

	completeTask.submit(params, {
		onSuccess() {
			toast({
				title: __("Success"),
				text: requiresApproval.value
					? __("Submitted for approval")
					: __("Task completed"),
				icon: "check-circle",
				position: "bottom-center",
				iconClasses: "text-green-500",
			})
			tasks.reload()
			router.back()
		},
		onError(error) {
			toast({
				title: __("Error"),
				text: __(error?.messages?.[0] || error.message),
				icon: "alert-circle",
				position: "bottom-center",
				iconClasses: "text-red-500",
			})
		},
	})
}

function onReopen() {
	reopenTask.submit(
		{ goal_name: props.id },
		{
			onSuccess() {
				toast({
					title: __("Reopened"),
					text: __("Task marked as not completed"),
					icon: "rotate-ccw",
					position: "bottom-center",
					iconClasses: "text-amber-500",
				})
				tasks.reload()
				router.back()
			},
			onError(error) {
				toast({
					title: __("Error"),
					text: __(error?.messages?.[0] || error.message),
					icon: "alert-circle",
					position: "bottom-center",
					iconClasses: "text-red-500",
				})
			},
		}
	)
}
</script>
