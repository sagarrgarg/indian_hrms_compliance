<template>
	<BaseLayout :pageTitle="__('My Documents')" back one-employment>
		<template #body>
			<div class="flex flex-col mt-7 mb-7 px-4 py-4 gap-5 pb-24">
				<div class="flex flex-col gap-2 bg-white rounded p-5">
					<div class="text-sm text-gray-600 leading-relaxed">
						{{
							__(
								"Your identity and statutory documents. Upload what HR asks for; HR verifies each one."
							)
						}}
					</div>
					<div v-if="missing.length" class="flex flex-wrap gap-2 mt-1">
						<button
							v-for="type in missing"
							:key="type"
							class="text-xs font-medium rounded-full px-3 py-1 bg-red-50 text-red-700 border border-red-200"
							@click="startUpload(type)"
						>
							{{ __("{0} needed", [__(type)]) }}
						</button>
					</div>
					<Button
						v-if="!form.open"
						variant="solid"
						class="w-full py-5 text-base mt-2"
						@click="startUpload('')"
					>
						{{ __("Upload a Document") }}
					</Button>
				</div>

				<div v-if="form.open" class="flex flex-col gap-4 bg-white rounded p-5">
					<FormControl
						type="select"
						:label="__('Document')"
						:options="typeOptions"
						v-model="form.document_type"
					/>
					<FormControl
						v-if="selectedType?.has_number"
						type="text"
						:label="__('Number')"
						v-model="form.document_number"
					/>
					<FormControl
						v-if="selectedType?.has_expiry"
						type="date"
						:label="__('Valid Till')"
						v-model="form.expiry_date"
					/>
					<div class="flex flex-col gap-1.5">
						<span class="text-xs text-gray-600">{{ __("File") }}</span>
						<input
							type="file"
							accept="image/*,application/pdf"
							class="text-sm"
							@change="(e) => (form.file = e.target.files[0] || null)"
						/>
					</div>
					<div class="flex gap-2">
						<Button variant="subtle" class="flex-1 py-5" @click="form.open = false">
							{{ __("Cancel") }}
						</Button>
						<Button
							variant="solid"
							class="flex-1 py-5"
							:loading="busy"
							:disabled="!canUpload"
							@click="upload"
						>
							{{ __("Send to HR") }}
						</Button>
					</div>
				</div>

				<div class="flex flex-col gap-3">
					<div
						v-for="doc in documents"
						:key="doc.name"
						class="flex flex-col gap-1.5 bg-white rounded p-4"
					>
						<div class="flex items-center justify-between gap-2">
							<span class="text-base font-medium text-gray-900">{{ __(doc.document_type) }}</span>
							<span :class="['text-xs font-medium rounded-full px-2.5 py-0.5', badge(doc.status).class]">
								{{ badge(doc.status).label }}
							</span>
						</div>
						<div class="flex flex-wrap gap-x-4 gap-y-1 text-xs text-gray-600">
							<span v-if="doc.document_number">{{ __("No.") }} {{ doc.document_number }}</span>
							<span v-if="doc.expiry_date">{{ __("Valid till {0}", [formatDate(doc.expiry_date)]) }}</span>
							<span v-if="doc.status === 'Pending' && doc.due_date">
								{{ __("Due {0}", [formatDate(doc.due_date)]) }}
							</span>
							<span v-if="doc.verified_on && doc.status === 'Verified'">
								{{ __("Verified {0}", [formatDate(doc.verified_on)]) }}
							</span>
						</div>
						<div v-if="doc.remarks && doc.status === 'Rejected'" class="text-xs text-red-700">
							{{ doc.remarks }}
						</div>
						<div class="flex gap-3 mt-1">
							<a
								v-if="doc.attachment"
								:href="doc.attachment"
								target="_blank"
								class="text-sm text-blue-600"
							>
								{{ __("View") }}
							</a>
							<button
								v-if="['Pending', 'Rejected'].includes(doc.status)"
								class="text-sm text-blue-600"
								@click="startUpload(doc.document_type)"
							>
								{{ __("Upload") }}
							</button>
							<button
								v-if="doc.can_remove"
								class="text-sm text-red-600"
								@click="remove(doc)"
							>
								{{ __("Take Back") }}
							</button>
						</div>
					</div>
					<EmptyState
						v-if="!documents.length && !myDocuments.loading"
						:message="__('No documents on your record yet')"
					/>
				</div>
			</div>
		</template>
	</BaseLayout>
</template>

<script setup>
import { computed, inject, reactive, ref } from "vue"
import { Button, FormControl, toast } from "frappe-ui"

import BaseLayout from "@/components/BaseLayout.vue"
import EmptyState from "@/components/EmptyState.vue"
import { FileAttachment } from "@/composables"
import { myDocuments, removeMyDocument, uploadMyDocument } from "@/data/documents"

const __ = inject("$translate")
const dayjs = inject("$dayjs")

myDocuments.reload()

const documents = computed(() => myDocuments.data?.documents || [])
const missing = computed(() => myDocuments.data?.missing || [])
const types = computed(() => myDocuments.data?.types || [])
const typeOptions = computed(() => [
	{ label: __("Choose a document"), value: "" },
	...types.value.map((t) => ({ label: __(t.name), value: t.name })),
])

const form = reactive({ open: false, document_type: "", document_number: "", expiry_date: "", file: null })
const busy = ref(false)
const selectedType = computed(() => types.value.find((t) => t.name === form.document_type))
const canUpload = computed(
	() =>
		!!form.document_type &&
		!!form.file &&
		(!selectedType.value?.has_number || !!form.document_number)
)

const BADGES = {
	Pending: { label: __("Asked by HR"), class: "bg-amber-50 text-amber-700" },
	Submitted: { label: __("With HR"), class: "bg-blue-50 text-blue-700" },
	Verified: { label: __("Verified"), class: "bg-green-50 text-green-700" },
	Rejected: { label: __("Sent Back"), class: "bg-red-50 text-red-700" },
}
function badge(status) {
	return BADGES[status] || { label: __(status), class: "bg-gray-100 text-gray-700" }
}

function formatDate(value) {
	return dayjs(value).format("D MMM YYYY")
}

function startUpload(type) {
	Object.assign(form, { open: true, document_type: type, document_number: "", expiry_date: "", file: null })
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

async function upload() {
	busy.value = true
	try {
		const file = await new FileAttachment(form.file).upload()
		await uploadMyDocument.submit({
			document_type: form.document_type,
			file_url: file.file_url,
			document_number: form.document_number || null,
			expiry_date: form.expiry_date || null,
		})
		form.open = false
		notify(__("Sent to HR for verification"))
	} catch (error) {
		notify(error?.messages?.[0] || __("Upload failed"), false)
	} finally {
		busy.value = false
	}
}

function remove(doc) {
	removeMyDocument.submit(
		{ row: doc.name },
		{
			onSuccess: () => notify(__("{0} taken back", [__(doc.document_type)])),
			onError: (error) => notify(error?.messages?.[0] || __("Could not take it back"), false),
		}
	)
}
</script>
