<template>
	<BaseLayout :pageTitle="__('Notice')" back>
		<template #body>
			<div class="flex flex-col p-4 gap-4 pb-10">
				<template v-if="notice.data">
					<div class="flex flex-col gap-1">
						<h1 class="text-xl font-bold text-gray-900 break-words">{{ notice.data.title }}</h1>
						<span class="text-sm text-gray-500">
							{{ dayjs(notice.data.published_on).format("ddd, D MMM YYYY, h:mm A") }}
						</span>
					</div>
					<div
						v-if="notice.data.message"
						class="prose prose-sm max-w-none text-gray-800 bg-white rounded-2xl border border-gray-100 p-4 break-words"
						v-html="notice.data.message"
					/>
					<a
						v-if="notice.data.attachment"
						:href="notice.data.attachment"
						target="_blank"
						rel="noopener"
						class="flex flex-row items-center gap-2 text-blue-600 text-sm font-medium"
					>
						<FeatherIcon name="paperclip" class="h-4 w-4" />
						{{ __("Open attached document") }}
					</a>
				</template>
				<EmptyState
					v-else-if="notice.fetched || notice.error"
					:message="__('This notice is no longer on the notice board.')"
				/>
			</div>
		</template>
	</BaseLayout>
</template>

<script setup>
import { inject, watch } from "vue"
import { FeatherIcon, createResource } from "frappe-ui"

import BaseLayout from "@/components/BaseLayout.vue"
import EmptyState from "@/components/EmptyState.vue"

import { notices } from "@/data/notices"

const props = defineProps({
	id: { type: String, required: true },
})

const __ = inject("$translate")
const dayjs = inject("$dayjs")

const notice = createResource({
	url: "indian_hrms_compliance.api.notices.open_notice",
	onSuccess: () => notices.reload(), // it is read now
})

watch(
	() => props.id,
	(name) => name && notice.submit({ name }).catch(() => {}),
	{ immediate: true },
)
</script>
