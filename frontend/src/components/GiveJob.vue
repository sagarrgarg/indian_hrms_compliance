<template>
	<div v-if="people.data?.length" class="flex flex-col gap-2 bg-white rounded p-4">
		<span class="text-sm font-semibold text-gray-800">{{ __("Give to Someone Else") }}</span>
		<div class="flex flex-row items-end gap-2">
			<FormControl
				class="grow"
				type="autocomplete"
				:options="people.data"
				v-model="person"
				:placeholder="__('Select employee')"
			/>
			<Button variant="subtle" :loading="give.loading" :disabled="!person?.value" @click="onGive">
				{{ __("Give") }}
			</Button>
		</div>
	</div>
</template>

<script setup>
import { inject, ref, watch } from "vue"
import { Button, FormControl, createResource } from "frappe-ui"

import { showError, showSuccess } from "@/utils/toasts"

const __ = inject("$translate")

const props = defineProps({ job: { type: String, required: true } })
const emit = defineEmits(["given"])

const person = ref(null)
// empty for somebody who has nobody to give it to: then nothing is shown
const people = createResource({ url: "indian_hrms_compliance.hr.task_moves.people_to_give" })
const give = createResource({ url: "indian_hrms_compliance.api.reassign_task_instance" })
watch(
	() => props.job,
	(goal_name) => people.fetch({ goal_name }),
	{ immediate: true },
)

async function onGive() {
	try {
		await give.submit({ goal_name: props.job, to_employee: person.value.value })
		showSuccess(__("Given to {0}", [person.value.label]))
		emit("given")
	} catch (e) {
		showError(e?.messages?.[0] || __("Could not give it"))
	}
}
</script>
