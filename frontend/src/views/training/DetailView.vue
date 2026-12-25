<template>
	<BaseLayout :pageTitle="__('Training')" back>
		<template #body>
			<div class="flex flex-col p-4 gap-4 pb-10">
				<template v-if="doc">
					<div class="flex flex-col gap-2">
						<h1 class="text-xl font-bold text-gray-900 break-words">{{ doc.event_name }}</h1>
						<ion-badge class="self-start" :color="trainingBadge(doc, __).color">
							{{ trainingBadge(doc, __).label }}
						</ion-badge>
					</div>

					<dl class="flex flex-col bg-white rounded-2xl border border-gray-100 divide-y divide-gray-50">
						<div v-for="fact in facts" :key="fact.label" class="flex flex-row gap-3 px-4 py-3 text-sm">
							<dt class="w-24 shrink-0 text-gray-500">{{ fact.label }}</dt>
							<dd class="text-gray-900 break-words min-w-0">{{ fact.value }}</dd>
						</div>
					</dl>

					<div
						v-if="doc.introduction"
						class="prose prose-sm max-w-none text-gray-800 bg-white rounded-2xl border border-gray-100 p-4 break-words"
						v-html="doc.introduction"
					/>

					<div v-if="doc.feedback" class="flex flex-col gap-1 bg-white rounded-2xl border border-gray-100 p-4">
						<h3 class="text-sm font-semibold text-gray-800">{{ __("Your Feedback") }}</h3>
						<p class="text-sm text-gray-700 whitespace-pre-line break-words">{{ doc.feedback }}</p>
					</div>

					<div v-else-if="doc.can_give_feedback" class="flex flex-col gap-3">
						<FormControl
							type="textarea"
							:label="__('Your Feedback')"
							:placeholder="__('What was useful, and what should change?')"
							v-model="feedback"
						/>
						<Button
							variant="solid"
							class="w-full py-5 text-base"
							:loading="sendFeedback.loading"
							:disabled="!feedback.trim()"
							@click="onSend"
						>
							{{ __("Send Feedback") }}
						</Button>
					</div>
				</template>
				<EmptyState
					v-else-if="training.fetched || training.error"
					:message="__('This training is not on your list.')"
				/>
			</div>
		</template>
	</BaseLayout>
</template>

<script setup>
import { computed, inject, ref, watch } from "vue"
import { IonBadge } from "@ionic/vue"
import { Button, FormControl, createResource, toast } from "frappe-ui"

import BaseLayout from "@/components/BaseLayout.vue"
import EmptyState from "@/components/EmptyState.vue"

import { myTraining, trainingBadge, trainingTime } from "@/data/training"

const props = defineProps({
	id: { type: String, required: true },
})

const __ = inject("$translate")

const feedback = ref("")

const training = createResource({ url: "indian_hrms_compliance.api.training.get_training" })
const sendFeedback = createResource({ url: "indian_hrms_compliance.api.training.give_feedback" })

const doc = computed(() => training.data)

const facts = computed(() => {
	const { type, level, course, trainer_name, location, has_certificate, is_mandatory, result } = doc.value
	return [
		{ label: __("When"), value: trainingTime(doc.value, __) },
		{ label: __("Where"), value: location },
		{ label: __("Trainer"), value: trainer_name },
		{ label: __("Kind"), value: [__(type), level && __(level), course].filter(Boolean).join(", ") },
		{ label: __("Attendance"), value: is_mandatory ? __("Compulsory") : __("Optional") },
		{ label: __("Certificate"), value: has_certificate && __("Given at the end") },
		{ label: __("Grade"), value: result?.grade },
		{ label: __("Hours"), value: result?.hours },
		{ label: __("Remarks"), value: result?.comments },
	].filter((fact) => fact.value)
})

watch(
	() => props.id,
	(name) => {
		feedback.value = ""
		if (name) training.submit({ name }).catch(() => {})
	},
	{ immediate: true },
)

function onSend() {
	sendFeedback
		.submit({ name: props.id, feedback: feedback.value })
		.then((data) => {
			training.setData(data)
			myTraining.reload()
			toast({
				title: __("Thank you"),
				text: __("Your feedback was sent."),
				icon: "check-circle",
				position: "bottom-center",
				iconClasses: "text-green-500",
			})
		})
		.catch((error) => {
			toast({
				title: __("Error"),
				text: error?.messages?.[0] || error.message,
				icon: "alert-circle",
				position: "bottom-center",
				iconClasses: "text-red-500",
			})
		})
}
</script>
