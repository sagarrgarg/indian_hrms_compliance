<template>
	<div class="flex flex-col gap-3 bg-white rounded p-4">
		<div class="flex flex-row items-start justify-between gap-2">
			<div class="flex flex-col gap-1 grow">
				<div class="text-base font-medium text-gray-800">
					{{ item.title }}
				</div>
				<div v-if="item.subtitle" class="text-sm text-gray-600">
					{{ item.subtitle }}
				</div>
				<div v-if="item.date" class="text-xs text-gray-500">
					{{ dayjs(item.date).format("D MMM YYYY") }}
				</div>
			</div>
			<ion-badge class="shrink-0" color="medium">{{ __(item.category) }}</ion-badge>
		</div>

		<div class="flex flex-row items-center gap-2">
			<EmployeeAvatar :employeeID="item.employee" />
			<div class="text-sm text-gray-600 grow">
				{{ item.employee_name || item.employee }}
			</div>
		</div>

		<ChangeDetails v-if="item.changes" :item="item" />

		<div v-if="item.note" class="text-sm text-amber-700">{{ item.note }}</div>
		<button
			v-for="file in item.files || []"
			:key="file.name"
			type="button"
			class="flex items-center gap-2 rounded bg-gray-100 p-2 text-left text-sm text-gray-700"
			@click="openFile = file"
		>
			<FeatherIcon name="paperclip" class="h-4 w-4 shrink-0" />
			<span class="truncate">{{ file.file_name || file.name }}</span>
		</button>
		<ion-modal :is-open="Boolean(openFile)" @didDismiss="openFile = null">
			<FilePreviewModal v-if="openFile" :file="openFile" />
		</ion-modal>

		<div class="flex flex-row items-center justify-between gap-3 pt-1">
			<Button
				class="w-full py-4"
				variant="subtle"
				theme="red"
				:loading="busy"
				@click="onReject"
			>
				<template #prefix>
					<FeatherIcon name="x" class="w-4" />
				</template>
				{{ item.reject_label || __("Reject") }}
			</Button>
			<Button
				class="w-full py-4"
				variant="solid"
				theme="green"
				:loading="busy"
				@click="onApprove"
			>
				<template #prefix>
					<FeatherIcon name="check" class="w-4" />
				</template>
				{{ item.approve_label || __("Approve") }}
			</Button>
		</div>

		<!-- a job somebody cannot do: the third way out -->
		<GiveJob v-if="item.give" :job="item.name" @given="emit('actioned')" />

		<Button
			v-if="item.doctype === 'Attendance Request'"
			class="w-full !text-gray-600"
			variant="ghost"
			:loading="busy"
			@click="onClarify"
		>
			<template #prefix>
				<FeatherIcon name="help-circle" class="w-4" />
			</template>
			{{ __("Ask for Clarification") }}
		</Button>
	</div>
</template>

<script setup>
import { inject, ref } from "vue"
import { IonBadge, IonModal, alertController } from "@ionic/vue"
import { toast, FeatherIcon, Button } from "frappe-ui"

import ChangeDetails from "@/components/ChangeDetails.vue"
import EmployeeAvatar from "@/components/EmployeeAvatar.vue"
import FilePreviewModal from "@/components/FilePreviewModal.vue"
import GiveJob from "@/components/GiveJob.vue"
import { approveRequest, rejectRequest, requestClarification } from "@/data/approvals"

const __ = inject("$translate")
const dayjs = inject("$dayjs")

const props = defineProps({
	item: {
		type: Object,
		required: true,
	},
})

const emit = defineEmits(["actioned"])
const busy = ref(false)
const openFile = ref(null)

async function promptComment({ required }) {
	// an item with its own labels (an onboarding task: Done / Hand to HR) asks plainly
	const own = props.item.reject_label
	const alert = await alertController.create({
		header: required ? (own ? __("Why?") : __("Reason for rejection")) : __("Add a comment"),
		message: required
			? own
				? __("Say why, for the record.")
				: __("A comment is required when rejecting.")
			: __("Optional — visible on the document timeline."),
		inputs: [
			{
				name: "comment",
				type: "textarea",
				placeholder: __("Comment"),
			},
		],
		buttons: [
			{ text: __("Cancel"), role: "cancel" },
			{ text: __("Confirm"), role: "confirm" },
		],
	})
	await alert.present()
	const { role, data } = await alert.onDidDismiss()
	if (role !== "confirm") return undefined
	return (data?.values?.comment || "").trim()
}

function showToast(text, ok = true) {
	toast({
		title: ok ? __("Success") : __("Error"),
		text,
		icon: ok ? "check-circle" : "alert-circle",
		position: "bottom-center",
		iconClasses: ok ? "text-green-500" : "text-red-500",
	})
}

async function onApprove() {
	const comment = await promptComment({ required: false })
	if (comment === undefined) return // cancelled
	busy.value = true
	approveRequest.submit(
		{ doctype: props.item.doctype, name: props.item.name, comment: comment || null },
		{
			onSuccess() {
				busy.value = false
				showToast(props.item.approve_label ? __("Saved") : __("Approved successfully!"))
				emit("actioned")
			},
			onError(err) {
				busy.value = false
				showToast(err?.messages?.[0] || __("Approval failed!"), false)
			},
		}
	)
}

async function onReject() {
	const comment = await promptComment({ required: true })
	if (comment === undefined) return // cancelled
	if (!comment) {
		showToast(__("A comment is required when rejecting."), false)
		return
	}
	busy.value = true
	rejectRequest.submit(
		{ doctype: props.item.doctype, name: props.item.name, comment },
		{
			onSuccess() {
				busy.value = false
				showToast(props.item.reject_label ? __("Saved") : __("Rejected successfully!"))
				emit("actioned")
			},
			onError(err) {
				busy.value = false
				showToast(err?.messages?.[0] || __("Rejection failed!"), false)
			},
		}
	)
}

async function onClarify() {
	const comment = await promptComment({ required: true })
	if (comment === undefined) return // cancelled
	if (!comment) {
		showToast(__("A comment is required when asking for clarification."), false)
		return
	}
	busy.value = true
	// request_attendance_clarification(name, comment) — no doctype arg.
	requestClarification.submit(
		{ name: props.item.name, comment },
		{
			onSuccess() {
				busy.value = false
				showToast(__("Sent back for clarification."))
				emit("actioned")
			},
			onError(err) {
				busy.value = false
				showToast(err?.messages?.[0] || __("Could not send for clarification."), false)
			},
		}
	)
}
</script>

<style scoped>
ion-modal {
	--height: 100%;
}
</style>
