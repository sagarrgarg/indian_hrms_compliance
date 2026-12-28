<template>
	<BaseLayout :pageTitle="__('SOP Library')" back>
		<template #body>
			<div class="flex flex-col p-4 gap-4 pb-10">
				<div class="flex flex-row items-center gap-2 bg-white rounded-2xl border border-gray-200 px-3 focus-within:border-gray-500">
					<FeatherIcon name="search" class="h-4 w-4 text-gray-500 shrink-0" />
					<input
						v-model="search"
						type="search"
						class="sop-search grow min-w-0 border-0 bg-transparent py-3 text-base focus:ring-0"
						:placeholder="__('What do you want to do?')"
						:aria-label="__('Search the SOPs')"
					/>
				</div>

				<div v-if="topics.length > 1" class="flex flex-row gap-2 overflow-x-auto -mx-4 px-4">
					<button
						v-for="name in ['', ...topics]"
						:key="name"
						type="button"
						class="shrink-0 rounded-full border px-3 py-2 text-sm"
						:class="
							topic === name
								? 'bg-gray-900 border-gray-900 text-white'
								: 'bg-white border-gray-200 text-gray-700'
						"
						:aria-pressed="topic === name"
						@click="topic = name"
					>
						{{ name || __("All") }}
					</button>
				</div>

				<section v-for="group in groups" :key="group.topic" class="flex flex-col gap-2">
					<h2 class="text-sm font-medium text-gray-500">{{ group.topic }}</h2>
					<router-link
						v-for="sop in group.sops"
						:key="sop.name"
						:to="{ name: 'SOPDetailView', params: { id: sop.name } }"
						class="sop-row flex flex-row items-center gap-3 bg-white rounded-2xl border border-gray-100 shadow-sm p-4"
					>
						<div class="flex flex-col gap-1 grow min-w-0">
							<span class="text-base font-medium text-gray-900 break-words">{{ sop.title }}</span>
							<span class="text-xs text-gray-500">
								{{ __("Version {0}, from {1}", [sop.version, dayjs(sop.effective_date).format("D MMM YYYY")])
								}}<template v-if="companies > 1"> · {{ sop.company }}</template>
							</span>
						</div>
						<FeatherIcon name="chevron-right" class="h-5 w-5 text-gray-400 shrink-0" />
					</router-link>
				</section>

				<EmptyState
					v-if="sops.fetched && !sops.loading && !groups.length"
					:message="
						search.trim()
							? __('No SOP has these words. Try fewer or other words.')
							: __('No SOPs are shared with you yet.')
					"
				/>
				<EmptyState v-else-if="sops.error" :message="__('The SOPs could not be loaded.')" />
			</div>
		</template>
	</BaseLayout>
</template>

<script setup>
import { computed, inject, onBeforeUnmount, ref, watch } from "vue"
import { FeatherIcon, createResource } from "frappe-ui"

import BaseLayout from "@/components/BaseLayout.vue"
import EmptyState from "@/components/EmptyState.vue"

const __ = inject("$translate")
const dayjs = inject("$dayjs")

const search = ref("")
const topic = ref("")

const found = ref([])
const sops = createResource({ url: "indian_hrms_compliance.api.sop_library.get_sops" })

function look(words) {
	sops
		.submit({ search: words })
		// a slow answer to earlier words does not replace that to the present ones
		.then((rows) => {
			if (words === search.value.trim()) found.value = rows || []
		})
		.catch(() => {})
}
look("")

let timer
watch(search, (words) => {
	clearTimeout(timer)
	timer = setTimeout(() => {
		topic.value = ""
		look(words.trim())
	}, 300)
})
onBeforeUnmount(() => clearTimeout(timer))

const topicOf = (sop) => sop.topic || __("Other")
const topics = computed(() => [...new Set(found.value.map(topicOf))].sort((a, b) => a.localeCompare(b)))
const companies = computed(() => new Set(found.value.map((sop) => sop.company)).size)

const groups = computed(() => {
	const shown = found.value.filter((sop) => !topic.value || topicOf(sop) === topic.value)
	// found by words: the best first, as the server has put them
	if (search.value.trim()) return shown.length ? [{ topic: __("Found"), sops: shown }] : []
	return topics.value
		.map((name) => ({ topic: name, sops: shown.filter((sop) => topicOf(sop) === name) }))
		.filter((group) => group.sops.length)
})
</script>
