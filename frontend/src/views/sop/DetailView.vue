<template>
	<BaseLayout :pageTitle="__('SOP')" back>
		<template #body>
			<div class="flex flex-col p-4 gap-4 pb-10">
				<template v-if="sop.data">
					<router-link
						v-if="sop.data.newer"
						:to="{ name: 'SOPDetailView', params: { id: sop.data.newer } }"
						class="rounded-2xl bg-amber-50 border border-amber-200 text-amber-900 text-sm p-3"
					>
						{{ __("This is an old version. Open the one in force.") }}
					</router-link>
					<p
						v-else-if="sop.data.status !== 'Active'"
						class="rounded-2xl bg-amber-50 border border-amber-200 text-amber-900 text-sm p-3"
					>
						{{
							sop.data.status === "Draft"
								? __("This is a draft. It is not published yet.")
								: __("This SOP is not in force any more.")
						}}
					</p>

					<div class="flex flex-col gap-1">
						<h1 class="text-xl font-bold text-gray-900 break-words">{{ sop.data.title }}</h1>
						<span class="text-sm text-gray-500">
							{{ __("Version {0}", [sop.data.version]) }}
							<template v-if="sop.data.effective_date">
								· {{ __("from {0}", [dayjs(sop.data.effective_date).format("D MMM YYYY")]) }}
							</template>
							<template v-if="sop.data.kept_by">
								· {{ __("Kept up to date by {0}", [sop.data.kept_by]) }}
							</template>
						</span>
					</div>

					<div
						v-if="hasText"
						class="prose prose-sm max-w-none text-gray-800 bg-white rounded-2xl border border-gray-100 p-4 break-words"
						v-html="sop.data.content_html"
					/>

					<ol v-if="sop.data.steps.length" class="flex flex-col gap-3">
						<li
							v-for="(step, index) in sop.data.steps"
							:key="index"
							class="sop-step flex flex-row gap-3 bg-white rounded-2xl border border-gray-100 shadow-sm p-4"
						>
							<span
								class="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-gray-900 text-white text-sm font-medium"
							>
								{{ index + 1 }}
							</span>
							<div class="flex flex-col gap-2 grow min-w-0">
								<p class="text-base text-gray-900 whitespace-pre-line break-words">{{ step.step_text }}</p>
								<p v-if="step.is_control_point" class="text-sm font-medium text-red-700">
									{{ __("Do not skip this step.") }}
								</p>
								<p v-if="step.expected_evidence" class="text-sm text-gray-600">
									{{ __("Keep as proof: {0}", [step.expected_evidence]) }}
								</p>
								<a v-if="isPicture(step.file)" :href="step.file" target="_blank" rel="noopener">
									<img
										:src="step.file"
										:alt="__('Picture of step {0}', [index + 1])"
										loading="lazy"
										class="rounded-lg border border-gray-200 max-h-96"
									/>
								</a>
								<a
									v-else-if="step.file"
									:href="step.file"
									target="_blank"
									rel="noopener"
									class="flex items-center gap-2 text-blue-600 text-sm font-medium py-1"
								>
									<FeatherIcon name="paperclip" class="h-4 w-4" />{{ __("Open the file") }}
								</a>
								<a
									v-if="isLink(step.link)"
									:href="step.link"
									target="_blank"
									rel="noopener"
									class="flex items-center gap-2 text-blue-600 text-sm font-medium py-1"
								>
									<FeatherIcon name="external-link" class="h-4 w-4" />{{ __("Open this screen") }}
								</a>
							</div>
						</li>
					</ol>

					<a
						v-if="sop.data.attachment"
						:href="sop.data.attachment"
						target="_blank"
						rel="noopener"
						class="flex flex-row items-center gap-2 text-blue-600 text-sm font-medium"
					>
						<FeatherIcon name="paperclip" class="h-4 w-4" />
						{{ __("Open attached document") }}
					</a>

					<div v-if="sop.data.status === 'Active'" class="flex flex-col gap-2 border-t border-gray-200 pt-4">
						<p v-if="told" class="text-sm text-green-700" role="status">
							{{ __("Thank you. It was sent to whoever keeps this SOP.") }}
						</p>
						<button
							v-else-if="!writing"
							type="button"
							class="self-start text-sm font-medium text-gray-700 underline py-2"
							@click="writing = true"
						>
							{{ __("Something is wrong or missing") }}
						</button>
						<template v-else>
							<label for="sop-note" class="text-sm font-medium text-gray-700">
								{{ __("What is wrong or missing?") }}
							</label>
							<textarea
								id="sop-note"
								v-model="note"
								rows="3"
								maxlength="500"
								class="rounded-xl border border-gray-300 text-base"
							/>
							<ErrorMessage :message="report.error" />
							<div class="flex flex-row gap-2">
								<Button variant="solid" :loading="report.loading" :disabled="!note.trim()" @click="send">
									{{ __("Send") }}
								</Button>
								<Button @click="writing = false">{{ __("Cancel") }}</Button>
							</div>
						</template>
					</div>
				</template>
				<EmptyState
					v-else-if="sop.fetched || sop.error"
					:message="__('This SOP is not there any more, or it is not shared with you.')"
				/>
			</div>
		</template>
	</BaseLayout>
</template>

<script setup>
import { computed, inject, ref, watch } from "vue"
import { Button, ErrorMessage, FeatherIcon, createResource } from "frappe-ui"

import BaseLayout from "@/components/BaseLayout.vue"
import EmptyState from "@/components/EmptyState.vue"

const props = defineProps({
	id: { type: String, required: true },
})

const __ = inject("$translate")
const dayjs = inject("$dayjs")

const API = "indian_hrms_compliance.api.sop_library."
const sop = createResource({ url: API + "get_sop" })
const report = createResource({ url: API + "tell_what_is_wrong" })

const writing = ref(false)
const told = ref(false)
const note = ref("")

watch(
	() => props.id,
	(name) => {
		writing.value = told.value = false
		note.value = ""
		if (name) sop.submit({ name }).catch(() => {})
	},
	{ immediate: true },
)

const hasText = computed(() => /<img|[^\s]/.test((sop.data?.content_html || "").replace(/<(?!img)[^>]*>/g, "")))
const isPicture = (url) => /\.(png|jpe?g|gif|webp)$/i.test(url || "")
const isLink = (url) => /^(https?:\/\/|\/(?!\/))/.test(url || "")

function send() {
	report
		.submit({ name: props.id, note: note.value.trim() })
		.then(() => (told.value = true))
		.catch(() => {})
}
</script>
