<template>
	<BaseLayout :pageTitle="__('Notices')" back>
		<template #body>
			<div class="flex flex-col p-4 gap-3">
				<router-link
					v-for="notice in notices.data"
					:key="notice.name"
					:to="{ name: 'NoticeDetailView', params: { id: notice.name } }"
					class="flex flex-row items-start gap-3 bg-white rounded-2xl border border-gray-100 shadow-sm p-4"
				>
					<div class="flex flex-col gap-1 grow min-w-0">
						<div class="flex flex-row items-center gap-2">
							<span class="text-base font-medium text-gray-900 break-words min-w-0">
								{{ notice.title }}
							</span>
							<ion-badge v-if="notice.is_new" color="danger">{{ __("New") }}</ion-badge>
						</div>
						<p v-if="notice.excerpt" class="text-sm text-gray-600 line-clamp-2">
							{{ notice.excerpt }}
						</p>
						<div class="flex flex-row items-center gap-3 text-xs text-gray-500 mt-1">
							<span>{{ dayjs(notice.published_on).format("D MMM YYYY") }}</span>
							<span v-if="notice.pinned" class="flex items-center gap-1">
								<FeatherIcon name="bookmark" class="h-3 w-3" />{{ __("On top") }}
							</span>
							<span v-if="notice.has_attachment" class="flex items-center gap-1">
								<FeatherIcon name="paperclip" class="h-3 w-3" />{{ __("Attachment") }}
							</span>
						</div>
					</div>
					<FeatherIcon name="chevron-right" class="h-5 w-5 text-gray-400 shrink-0 mt-1" />
				</router-link>
				<EmptyState
					v-if="!notices.data?.length && !notices.loading"
					:message="__('No notices')"
				/>
			</div>
		</template>
	</BaseLayout>
</template>

<script setup>
import { inject } from "vue"
import { IonBadge } from "@ionic/vue"
import { FeatherIcon } from "frappe-ui"

import BaseLayout from "@/components/BaseLayout.vue"
import EmptyState from "@/components/EmptyState.vue"

import { notices } from "@/data/notices"

const __ = inject("$translate")
const dayjs = inject("$dayjs")
</script>
