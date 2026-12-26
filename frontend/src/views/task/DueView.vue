<template>
	<ion-page>
		<ion-header class="ion-no-border">
			<div class="w-full sm:max-w-3xl sm:mx-auto">
				<div class="flex flex-row bg-white shadow-sm py-4 px-3 items-center border-b">
					<Button variant="ghost" class="!px-1 mr-1 hover:bg-white" @click="router.back()">
						<FeatherIcon name="chevron-left" class="h-5 w-5" />
					</Button>
					<h2 class="text-xl font-semibold text-gray-900 truncate">
						{{ item?.document ? __("Renewal") : __("Return") }}
					</h2>
				</div>
			</div>
		</ion-header>

		<ion-content class="ion-no-padding">
			<div class="flex flex-col w-full sm:max-w-3xl sm:mx-auto">
				<div v-if="item" class="flex flex-col gap-5 p-4 pb-28">
					<div class="flex flex-col gap-1">
						<div class="text-xl font-bold text-gray-900">{{ item.title }}</div>
						<div class="text-sm text-gray-600">{{ item.company }}</div>
						<div v-if="item.period" class="text-sm text-gray-600">{{ item.period }}</div>
						<div class="text-sm font-medium" :class="item.open && item.days_left < 0 ? 'text-red-600' : 'text-gray-800'">
							{{ item.document ? __("Valid until") : __("Due") }}
							{{ dayjs(item.due_date).format("D MMM YYYY") }}
						</div>
					</div>

					<a
						v-if="item.now?.file"
						:href="item.now.file"
						target="_blank"
						rel="noopener"
						class="text-blue-600 text-sm font-medium"
					>
						{{ __("Open the present copy") }}
					</a>

					<div v-if="!item.open" class="rounded border border-green-200 bg-green-50 p-3 text-sm text-green-900">
						{{ __(item.status) }}
						<span v-if="item.filed_on">{{ dayjs(item.filed_on).format("D MMM YYYY") }}</span>
						<span v-if="item.acknowledgement_number"> · {{ item.acknowledgement_number }}</span>
					</div>

					<div v-else-if="item.may_act" class="flex flex-col gap-4 bg-white rounded p-4">
						<template v-if="item.document">
							<FormControl type="text" :label="__('New number')" v-model="form.number" />
							<FormControl type="date" :label="__('Valid from')" v-model="form.valid_from" />
							<FormControl
								v-if="!form.no_expiry"
								type="date"
								:label="__('Valid until')"
								v-model="form.valid_till"
							/>
							<FormControl type="checkbox" :label="__('No expiry')" v-model="form.no_expiry" />
						</template>
						<template v-else>
							<FormControl type="text" :label="__('Acknowledgement number')" v-model="form.number" />
							<FormControl type="date" :label="__('Filed on')" v-model="form.filed_on" />
							<FormControl type="number" :label="__('Amount paid, if any')" v-model="form.amount" />
						</template>
						<div class="flex flex-col gap-2">
							<label class="text-sm text-gray-600">
								{{ item.document ? __("Copy of the new version") : __("Copy of the acknowledgement") }}
							</label>
							<input type="file" class="text-sm" @change="onFile" />
							<span v-if="form.file" class="text-xs text-green-600">{{ __("File ready") }}</span>
						</div>
					</div>
				</div>
				<EmptyState v-else-if="!found.loading" :message="__('Not found')" />
			</div>
		</ion-content>

		<ion-footer v-if="item?.open && item.may_act" class="ion-no-border">
			<div class="w-full sm:max-w-3xl sm:mx-auto bg-white p-4 border-t">
				<Button
					variant="solid"
					class="w-full py-5 text-base"
					:loading="busy"
					:disabled="!ready"
					@click="onSave"
				>
					{{ item.document ? __("Renewed") : __("Filed") }}
				</Button>
			</div>
		</ion-footer>
	</ion-page>
</template>

<script setup>
import { computed, inject, reactive, ref } from "vue"
import { useRouter } from "vue-router"
import { IonPage, IonHeader, IonContent, IonFooter } from "@ionic/vue"
import { Button, FormControl, FeatherIcon, createResource } from "frappe-ui"

import EmptyState from "@/components/EmptyState.vue"
import { FileAttachment } from "@/composables"
import { myWork } from "@/data/tasks"
import { showError, showSuccess } from "@/utils/toasts"

const props = defineProps({ id: { type: String, required: true } })

const __ = inject("$translate")
const dayjs = inject("$dayjs")
const router = useRouter()

const busy = ref(false)
const form = reactive({
	number: "",
	filed_on: dayjs().format("YYYY-MM-DD"),
	amount: "",
	valid_from: "",
	valid_till: "",
	no_expiry: false,
	file: "",
})

const found = createResource({
	url: "indian_hrms_compliance.api.my_work.get_due_item",
	params: { name: props.id },
	auto: true,
	onSuccess(data) {
		form.number = data.now?.number || ""
	},
})
const item = computed(() => found.data)

const file = createResource({
	url: "indian_hrms_compliance.hr.doctype.compliance_filing.compliance_filing.mark_as_filed",
})
const renew = createResource({
	url: "indian_hrms_compliance.hr.doctype.company_document.company_document.renew",
})

// the server asks for the same, and says so; the button waits for it
const ready = computed(() =>
	item.value?.document
		? !!form.file && (form.no_expiry || !!form.valid_till)
		: !!(form.number.trim() || form.file),
)

async function onFile(e) {
	const picked = e.target.files?.[0]
	if (!picked) return
	busy.value = true
	try {
		// not attached to anything yet: the button puts it on the record
		const doc = await new FileAttachment(picked).upload()
		form.file = doc?.file_url || ""
	} catch {
		form.file = "" // the upload has said why
	} finally {
		busy.value = false
	}
}

async function onSave() {
	busy.value = true
	try {
		if (item.value.document) {
			await renew.submit({
				name: item.value.document,
				file: form.file,
				document_number: form.number || null,
				valid_from: form.valid_from || null,
				valid_till: form.no_expiry ? null : form.valid_till,
				no_expiry: form.no_expiry ? 1 : 0,
			})
		} else {
			await file.submit({
				name: item.value.name,
				acknowledgement_number: form.number || null,
				filed_on: form.filed_on || null,
				amount_filed: form.amount === "" ? null : form.amount,
				proof: form.file || null,
			})
		}
		myWork.reload()
		showSuccess(__("Saved"))
		router.back()
	} catch (e) {
		showError(e?.messages?.[0] || __("Could not save"))
	} finally {
		busy.value = false
	}
}
</script>
