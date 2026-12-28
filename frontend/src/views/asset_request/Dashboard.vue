<template>
	<BaseLayout :pageTitle="__('Asset Requests')" back one-employment>
		<template #body>
			<div class="flex flex-col mt-7 mb-7 px-4 py-4 gap-5 pb-24">
				<div class="flex flex-col gap-2 bg-white rounded p-5">
					<div class="text-sm text-gray-600 leading-relaxed">
						{{ __("Ask HR for an asset you need for work, or hand back one you hold.") }}
					</div>
					<div v-if="held.length" class="flex flex-col gap-1 mt-1">
						<span class="text-xs font-medium text-gray-700">{{ __("With you") }}</span>
						<span v-for="asset in held" :key="asset.name" class="text-sm text-gray-800">
							{{ asset.asset_name }} <span class="text-gray-500">({{ asset.name }})</span>
						</span>
					</div>
					<Button
						v-if="!form.open"
						variant="solid"
						class="w-full py-5 text-base mt-2"
						@click="form.open = true"
					>
						{{ __("New Request") }}
					</Button>
				</div>

				<div v-if="form.open" class="flex flex-col gap-4 bg-white rounded p-5">
					<FormControl
						type="select"
						:label="__('Request')"
						:options="requestTypes"
						v-model="form.request_type"
					/>
					<template v-if="form.request_type === 'Issue'">
						<FormControl
							type="select"
							:label="__('Asset Needed')"
							:options="categoryOptions"
							v-model="form.asset_category"
						/>
						<FormControl type="date" :label="__('Needed By')" v-model="form.required_by" />
					</template>
					<FormControl
						v-else
						type="select"
						:label="__('Asset to Return')"
						:options="heldOptions"
						v-model="form.asset"
					/>
					<FormControl type="textarea" :label="__('Reason')" v-model="form.reason" />
					<div class="flex gap-2">
						<Button variant="subtle" class="flex-1 py-5" @click="form.open = false">
							{{ __("Cancel") }}
						</Button>
						<Button
							variant="solid"
							class="flex-1 py-5"
							:loading="raiseAssetRequest.loading"
							:disabled="!canSubmit"
							@click="submit"
						>
							{{ __("Send to HR") }}
						</Button>
					</div>
				</div>

				<div class="flex flex-col gap-3">
					<div
						v-for="request in requests"
						:key="request.name"
						class="flex flex-col gap-1.5 bg-white rounded p-4"
					>
						<div class="flex items-center justify-between gap-2">
							<span class="text-base font-medium text-gray-900">
								{{
									request.request_type === "Issue"
										? __("Needs {0}", [request.asset_category])
										: __("Returns {0}", [request.asset_name || request.asset])
								}}
							</span>
							<span :class="['text-xs font-medium rounded-full px-2.5 py-0.5', badge(request.status)]">
								{{ __(request.status) }}
							</span>
						</div>
						<div class="text-xs text-gray-600">
							{{ request.name }}
							<template v-if="request.required_by">
								· {{ __("Needed by {0}", [formatDate(request.required_by)]) }}
							</template>
						</div>
						<div v-if="request.reason" class="text-sm text-gray-700">{{ request.reason }}</div>
						<div v-if="request.status === 'Rejected' && request.rejection_reason" class="text-xs text-red-700">
							{{ request.rejection_reason }}
						</div>
						<button
							v-if="request.status === 'Open' && request.docstatus === 0"
							class="text-sm text-red-600 self-start mt-1"
							@click="withdraw(request)"
						>
							{{ __("Withdraw") }}
						</button>
					</div>
					<EmptyState
						v-if="!requests.length && !myAssetRequests.loading"
						:message="__('You have not raised any asset requests yet')"
					/>
				</div>
			</div>
		</template>
	</BaseLayout>
</template>

<script setup>
import { computed, inject, reactive } from "vue"
import { Button, FormControl, toast } from "frappe-ui"

import BaseLayout from "@/components/BaseLayout.vue"
import EmptyState from "@/components/EmptyState.vue"
import { myAssetRequests, raiseAssetRequest, withdrawAssetRequest } from "@/data/documents"

const __ = inject("$translate")
const dayjs = inject("$dayjs")

myAssetRequests.reload()

const requests = computed(() => myAssetRequests.data?.requests || [])
const held = computed(() => myAssetRequests.data?.held || [])
const requestTypes = computed(() => [
	{ label: __("I need an asset"), value: "Issue" },
	...(held.value.length ? [{ label: __("I am returning an asset"), value: "Return" }] : []),
])
const categoryOptions = computed(() => [
	{ label: __("Choose"), value: "" },
	...(myAssetRequests.data?.categories || []).map((c) => ({ label: c, value: c })),
])
const heldOptions = computed(() => [
	{ label: __("Choose"), value: "" },
	...held.value.map((a) => ({ label: `${a.asset_name} (${a.name})`, value: a.name })),
])

const form = reactive({ open: false, request_type: "Issue", asset_category: "", asset: "", required_by: "", reason: "" })
const canSubmit = computed(() =>
	form.request_type === "Issue" ? !!form.asset_category : !!form.asset
)

const COLORS = {
	Open: "bg-amber-50 text-amber-700",
	Approved: "bg-green-50 text-green-700",
	Rejected: "bg-red-50 text-red-700",
	Cancelled: "bg-gray-100 text-gray-600",
}
function badge(status) {
	return COLORS[status] || "bg-gray-100 text-gray-700"
}

function formatDate(value) {
	return dayjs(value).format("D MMM YYYY")
}

function notify(text, ok = true) {
	toast({
		title: ok ? __("Success") : __("Error"),
		text,
		icon: ok ? "check-circle" : "alert-circle",
		position: "bottom-center",
		iconClasses: ok ? "text-green-500" : "text-red-500",
	})
}

function submit() {
	raiseAssetRequest.submit(
		{
			request_type: form.request_type,
			asset_category: form.asset_category || null,
			asset: form.asset || null,
			required_by: form.required_by || null,
			reason: form.reason || null,
		},
		{
			onSuccess: () => {
				Object.assign(form, { open: false, asset_category: "", asset: "", required_by: "", reason: "" })
				notify(__("Request sent to HR"))
			},
			onError: (error) => notify(error?.messages?.[0] || __("Could not send the request"), false),
		}
	)
}

function withdraw(request) {
	withdrawAssetRequest.submit(
		{ name: request.name },
		{
			onSuccess: () => notify(__("Request withdrawn")),
			onError: (error) => notify(error?.messages?.[0] || __("Could not withdraw it"), false),
		}
	)
}
</script>
