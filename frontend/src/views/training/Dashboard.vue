<template>
	<BaseLayout :pageTitle="__('Training')" back>
		<template #body>
			<div class="flex flex-col p-4 gap-6">
				<section v-for="group in groups" :key="group.title" class="flex flex-col gap-3">
					<h3 class="text-base font-semibold text-gray-900">{{ group.title }}</h3>
					<router-link
						v-for="training in group.rows"
						:key="training.name"
						:to="{ name: 'TrainingDetailView', params: { id: training.name } }"
						class="flex flex-row items-start gap-3 bg-white rounded-2xl border border-gray-100 shadow-sm p-4"
					>
						<div class="flex flex-col gap-1 grow min-w-0">
							<span class="text-base font-medium text-gray-900 break-words">
								{{ training.event_name }}
							</span>
							<span class="text-sm text-gray-600">{{ trainingTime(training, __) }}</span>
							<span class="text-sm text-gray-500 break-words">{{ training.location }}</span>
							<ion-badge class="self-start mt-1" :color="trainingBadge(training, __).color">
								{{ trainingBadge(training, __).label }}
							</ion-badge>
						</div>
						<FeatherIcon name="chevron-right" class="h-5 w-5 text-gray-400 shrink-0 mt-1" />
					</router-link>
					<EmptyState v-if="!group.rows.length" :message="group.empty" />
				</section>
			</div>
		</template>
	</BaseLayout>
</template>

<script setup>
import { computed, inject } from "vue"
import { IonBadge } from "@ionic/vue"
import { FeatherIcon } from "frappe-ui"

import BaseLayout from "@/components/BaseLayout.vue"
import EmptyState from "@/components/EmptyState.vue"

import { myTraining, trainingBadge, trainingTime } from "@/data/training"

const __ = inject("$translate")

const groups = computed(() => [
	{
		title: __("Coming"),
		rows: myTraining.data?.coming || [],
		empty: __("No training planned for you"),
	},
	{ title: __("Over"), rows: myTraining.data?.over || [], empty: __("No training yet") },
])
</script>
