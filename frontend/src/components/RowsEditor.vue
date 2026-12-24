<template>
	<div class="flex flex-col gap-3">
		<div
			v-for="(row, i) in modelValue"
			:key="i"
			class="border border-gray-100 rounded-lg p-3 flex flex-col gap-2 bg-gray-50"
		>
			<div v-for="c in columns" :key="c.fieldname" class="flex flex-col gap-1">
				<label v-if="c.fieldtype === 'Check'" class="flex items-center gap-2 text-sm text-gray-700">
					<input
						type="checkbox"
						:checked="!!Number(row[c.fieldname])"
						@change="set(i, c.fieldname, $event.target.checked ? 1 : 0)"
					/>
					{{ c.label }}
				</label>
				<template v-else>
					<label class="text-xs text-gray-500">{{ c.label }}{{ c.reqd ? " *" : "" }}</label>
					<select
						v-if="c.fieldtype === 'Select'"
						:value="row[c.fieldname]"
						class="w-full border border-gray-200 rounded-md px-3 py-2 text-sm bg-white"
						@change="set(i, c.fieldname, $event.target.value)"
					>
						<option value=""></option>
						<option v-for="o in options(c)" :key="o" :value="o">{{ __(o) }}</option>
					</select>
					<input
						v-else
						:type="inputType(c)"
						:value="row[c.fieldname] || ''"
						class="w-full border border-gray-200 rounded-md px-3 py-2 text-sm bg-white"
						@input="set(i, c.fieldname, $event.target.value)"
					/>
				</template>
			</div>
			<Button variant="ghost" theme="red" size="sm" @click="remove(i)">{{ __("Remove") }}</Button>
		</div>
		<Button variant="subtle" @click="add">
			<template #prefix><FeatherIcon name="plus" class="h-4 w-4" /></template>
			{{ __("Add") }}
		</Button>
	</div>
</template>

<script setup>
// The rows of a table on the employee (family, education), edited as cards on a phone.
import { inject } from "vue"
import { Button, FeatherIcon } from "frappe-ui"

const __ = inject("$translate")

const props = defineProps({
	modelValue: { type: Array, required: true },
	columns: { type: Array, required: true },
})
const emit = defineEmits(["update:modelValue"])

function set(index, fieldname, value) {
	emit(
		"update:modelValue",
		props.modelValue.map((row, i) => (i === index ? { ...row, [fieldname]: value } : row))
	)
}
function add() {
	emit("update:modelValue", [
		...props.modelValue,
		Object.fromEntries(props.columns.map((c) => [c.fieldname, c.fieldtype === "Check" ? 0 : ""])),
	])
}
function remove(index) {
	emit(
		"update:modelValue",
		props.modelValue.filter((_, i) => i !== index)
	)
}
function options(column) {
	return String(column.options || "")
		.split("\n")
		.map((o) => o.trim())
		.filter(Boolean)
}
function inputType(column) {
	if (column.fieldtype === "Date") return "date"
	if (["Int", "Float", "Currency", "Percent"].includes(column.fieldtype)) return "number"
	return "text"
}
</script>
