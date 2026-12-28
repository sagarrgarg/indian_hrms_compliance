<template>
	<BaseLayout :pageTitle="__('My Team')" back>
		<template #body>
			<div class="flex flex-col gap-5 px-4 pt-4 pb-24">
				<!-- their place in each company, a virtual one as well -->
				<select
					v-if="places.length > 1"
					:value="placeShown"
					:aria-label="__('Company')"
					class="company-filter w-full truncate rounded-lg border border-gray-200 bg-white py-2.5 text-sm text-gray-900"
					@change="router.push({ name: 'MyTeam', query: { employee: $event.target.value } })"
				>
					<option v-for="place in places" :key="place.id" :value="place.id">{{ place.company }}</option>
				</select>
				<div v-if="loading && !data" class="flex flex-col gap-3" aria-busy="true">
					<div class="h-24 animate-pulse rounded-2xl bg-gray-100"></div>
					<div class="h-16 animate-pulse rounded-xl bg-gray-100"></div>
					<div class="h-16 animate-pulse rounded-xl bg-gray-100"></div>
				</div>
				<div
					v-else-if="error"
					class="rounded-xl border border-red-100 bg-red-50 p-4 text-sm text-red-800"
				>
					{{ errorText }}
				</div>

				<template v-if="data">
					<!-- the managers above, the top first -->
					<section v-if="data.chain.length" :aria-label="__('Reports to')">
						<h3 class="mb-1 text-xs font-semibold uppercase tracking-wide text-gray-500">
							{{ __("Reports to") }}
						</h3>
						<ol class="flex flex-col">
							<li v-for="p in data.chain" :key="p.id" class="relative">
								<span
									class="absolute bottom-0 left-4 top-10 w-px bg-gray-200"
									aria-hidden="true"
								></span>
								<button
									class="flex w-full items-center gap-3 rounded-lg py-2 text-left active:bg-gray-50"
									@click="show(p)"
								>
									<PersonFace :person="p" size="sm" :tone="ringOf(p)" />
									<span class="min-w-0 flex-1">
										<span class="block truncate text-sm font-medium text-gray-900">{{
											p.name
										}}</span>
										<span class="block truncate text-xs text-gray-500">
											{{ p.designation || __("No designation") }}
										</span>
									</span>
								</button>
							</li>
						</ol>
					</section>

					<!-- the person in view -->
					<button
						class="flex items-center gap-4 rounded-2xl border border-gray-100 bg-white p-4 text-left shadow-sm"
						@click="show(data.center)"
					>
						<PersonFace :person="data.center" size="xl" :tone="ringOf(data.center)" />
						<span class="min-w-0 flex-1">
							<span class="block truncate text-lg font-semibold text-gray-900">{{
								data.center.name
							}}</span>
							<span class="block truncate text-sm text-gray-600">
								{{ data.center.designation || __("No designation") }}
							</span>
							<span class="mt-2 flex flex-wrap gap-1.5">
								<span
									v-if="data.center.department"
									:class="CHIP + ' bg-indigo-50 text-indigo-700'"
								>
									{{ data.center.department }}
								</span>
								<span
									v-for="c in chips(data.center)"
									:key="c[0]"
									:class="CHIP + ' ' + TONE_CHIP[c[1]]"
								>
									{{ c[0] }}
								</span>
							</span>
						</span>
					</button>

					<button
						v-if="!isMe"
						class="-mt-2 flex items-center gap-1.5 self-start rounded-full bg-gray-100 px-3 py-1.5 text-xs font-medium text-gray-700 active:bg-gray-200"
						@click="goTo(null)"
					>
						<FeatherIcon name="corner-up-left" class="h-3.5 w-3.5" />
						{{ __("Back to my place") }}
					</button>

					<!-- the people who report to them -->
					<section>
						<div class="mb-2 flex items-baseline justify-between gap-2">
							<h3 class="text-base font-semibold text-gray-900">
								{{ isMe ? __("Your team") : __("Their team") }}
							</h3>
							<span v-if="data.center.team" class="text-xs text-gray-500">
								{{ __("{0} direct, {1} in all", [data.center.direct, data.center.team]) }}
							</span>
						</div>
						<div
							v-if="!data.reports.length"
							class="rounded-xl border border-dashed border-gray-200 p-4 text-center text-sm text-gray-500"
						>
							{{
								isMe
									? __("Nobody reports to you.")
									: __("Nobody reports to {0}.", [data.center.name])
							}}
						</div>
						<div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
							<button
								v-for="p in data.reports"
								:key="p.id"
								class="flex items-center gap-3 rounded-xl border border-gray-100 bg-white p-3 text-left shadow-sm transition active:scale-[0.98]"
								@click="show(p)"
							>
								<PersonFace :person="p" size="md" :tone="ringOf(p)" />
								<span class="min-w-0 flex-1">
									<span class="block truncate text-sm font-medium text-gray-900">{{
										p.name
									}}</span>
									<span class="block truncate text-xs text-gray-500">
										{{ p.designation || __("No designation") }}
									</span>
									<span v-if="chips(p).length" class="mt-1 flex flex-wrap gap-1">
										<span v-for="c in chips(p)" :key="c[0]" :class="CHIP + ' ' + TONE_CHIP[c[1]]">
											{{ c[0] }}
										</span>
									</span>
								</span>
								<span
									v-if="p.team"
									class="flex shrink-0 items-center gap-1 text-xs font-medium text-gray-500"
									:title="__('{0} in their team', [p.team])"
								>
									<FeatherIcon name="users" class="h-3.5 w-3.5" />{{ p.team }}
									<FeatherIcon v-if="p.open" name="chevron-right" class="h-4 w-4 text-gray-400" />
								</span>
							</button>
						</div>
					</section>

					<!-- the people who share the manager -->
					<section v-if="data.peers.length">
						<h3 class="mb-2 text-base font-semibold text-gray-900">
							{{ managerName ? __("Also under {0}", [managerName]) : __("Same manager") }}
						</h3>
						<div class="-mx-4 flex gap-3 overflow-x-auto px-4 pb-1">
							<button
								v-for="p in data.peers"
								:key="p.id"
								class="flex w-16 shrink-0 flex-col items-center gap-1.5"
								@click="show(p)"
							>
								<PersonFace :person="p" size="lg" :tone="ringOf(p)" />
								<span class="line-clamp-2 text-center text-[11px] leading-tight text-gray-700">{{
									p.name
								}}</span>
							</button>
						</div>
					</section>
				</template>
			</div>

			<!-- one person, from any card -->
			<ion-modal
				:is-open="!!selected"
				:initial-breakpoint="1"
				:breakpoints="[0, 1]"
				@didDismiss="selected = null"
			>
				<div v-if="selected" class="flex flex-col gap-4 bg-white p-5 pb-8">
					<div class="flex items-center gap-4">
						<PersonFace :person="selected" size="xl" :tone="ringOf(selected)" />
						<div class="min-w-0 flex-1">
							<div class="text-lg font-semibold leading-tight text-gray-900">
								{{ selected.name }}
							</div>
							<div class="text-sm text-gray-600">
								{{ selected.designation || __("No designation") }}
							</div>
							<div class="mt-2 flex flex-wrap gap-1.5">
								<span v-if="selected.department" :class="CHIP + ' bg-indigo-50 text-indigo-700'">
									{{ selected.department }}
								</span>
								<span
									v-for="c in chips(selected)"
									:key="c[0]"
									:class="CHIP + ' ' + TONE_CHIP[c[1]]"
								>
									{{ c[0] }}
								</span>
							</div>
						</div>
					</div>

					<dl class="grid grid-cols-[6.5rem_1fr] gap-x-3 gap-y-2 text-sm">
						<template v-if="selected.branch">
							<dt class="text-gray-500">{{ __("Location") }}</dt>
							<dd class="text-gray-900">{{ selected.branch }}</dd>
						</template>
						<template v-if="selected.team">
							<dt class="text-gray-500">{{ __("Team") }}</dt>
							<dd class="text-gray-900">
								{{ __("{0} direct, {1} in all", [selected.direct, selected.team]) }}
							</dd>
						</template>
						<template v-if="selected.contact?.joined">
							<dt class="text-gray-500">{{ __("Joined") }}</dt>
							<dd class="text-gray-900">
								{{ dayjs(selected.contact.joined).format("D MMM YYYY") }}
								<span class="text-gray-500">({{ tenure(selected.contact.joined) }})</span>
							</dd>
						</template>
					</dl>

					<div
						v-if="selected.contact?.mobile || selected.contact?.email"
						class="grid grid-cols-3 gap-2"
					>
						<a
							v-if="selected.contact.mobile"
							:href="`tel:${digits(selected.contact.mobile)}`"
							:class="ACTION"
						>
							<FeatherIcon name="phone" class="h-5 w-5" />{{ __("Call") }}
						</a>
						<a
							v-if="selected.contact.mobile"
							:href="whatsapp(selected.contact.mobile)"
							target="_blank"
							rel="noopener"
							:class="ACTION"
						>
							<FeatherIcon name="message-circle" class="h-5 w-5" />WhatsApp
						</a>
						<a
							v-if="selected.contact.email"
							:href="`mailto:${selected.contact.email}`"
							:class="ACTION"
						>
							<FeatherIcon name="mail" class="h-5 w-5" />{{ __("Email") }}
						</a>
					</div>

					<Button
						v-if="selected.open"
						variant="solid"
						size="md"
						class="w-full"
						@click="goTo(selected.id)"
					>
						{{ selected.id === data?.me ? __("Open your team") : __("Open their team") }}
					</Button>
				</div>
			</ion-modal>
		</template>
	</BaseLayout>
</template>

<script setup>
// My Team: the managers above a person, the people who share their manager and the people who
// report to them, with photos. Anyone opens their own place and anyone's below them (the server
// checks: organizational_chart.get_my_team).
import { computed, inject, ref, watch } from "vue"
import { useRoute, useRouter } from "vue-router"
import { IonModal } from "@ionic/vue"
import { Button, FeatherIcon, frappeRequest } from "frappe-ui"

import BaseLayout from "@/components/BaseLayout.vue"
import PersonFace from "@/components/PersonFace.vue"
import { dayLabel, TONE_CHIP } from "@/utils/dayLabel"

const __ = inject("$translate")
const dayjs = inject("$dayjs")
const route = useRoute()
const router = useRouter()

const CHIP = "inline-flex items-center rounded-md px-1.5 py-0.5 text-[11px] font-medium"
const ACTION =
	"flex flex-col items-center gap-1 rounded-xl bg-gray-50 py-3 text-xs font-medium text-gray-800 active:bg-gray-100"

const data = ref(null)
const places = ref([])
const placeShown = computed(
	() => places.value.find((place) => place.company === data.value?.center.company)?.id || ""
)
const loading = ref(false)
const error = ref(null)
let ticket = 0

// One place at a time: the page empties while the next loads, so it never shows one person
// under another's address, and only the answer to the latest request is kept.
async function load() {
	const mine = ++ticket
	data.value = null
	error.value = null
	loading.value = true
	try {
		const result = await frappeRequest({
			url: "indian_hrms_compliance.hr.page.organizational_chart.organizational_chart.get_my_team",
			method: "GET",
			params: route.query.employee ? { employee: route.query.employee } : {},
		})
		if (mine === ticket) {
			data.value = result
			places.value = result.places || []
		}
	} catch (e) {
		if (mine === ticket) error.value = e
	} finally {
		if (mine === ticket) loading.value = false
	}
}
load()
watch(
	() => route.query.employee,
	() => route.name === "MyTeam" && load()
)

const isMe = computed(() => data.value && data.value.center.id === data.value.me)
const managerName = computed(() => {
	const chain = data.value?.chain || []
	return chain.length ? chain[chain.length - 1].name : ""
})
const errorText = computed(() => error.value?.messages?.[0] || __("Could not load your team."))

const selected = ref(null)
const show = (person) => (selected.value = person)

function goTo(employee) {
	selected.value = null
	router.push({
		name: "MyTeam",
		query: employee && employee !== data.value?.me ? { employee } : {},
	})
}

function ringOf(person) {
	const day = dayLabel(person.day, __)
	return day ? day[1] : ""
}

// the day, and how many of the person's team came in: [text, tone]
function chips(person) {
	const out = []
	const day = dayLabel(person.day, __)
	if (day) out.push(day)
	if (person.here) {
		const [here, expected] = person.here
		out.push([__("{0}/{1} in", [here, expected]), here === expected ? "green" : "orange"])
	}
	return out
}

function tenure(date) {
	const months = Math.max(dayjs().diff(dayjs(date), "month"), 0)
	const years = Math.floor(months / 12)
	const rest = months % 12
	if (!years) return rest === 1 ? __("1 month") : __("{0} months", [rest])
	if (!rest) return years === 1 ? __("1 year") : __("{0} years", [years])
	return __("{0} yr {1} mo", [years, rest])
}

const digits = (mobile) => String(mobile).replace(/[^\d+]/g, "")

function whatsapp(mobile) {
	// a ten-digit number is an Indian mobile: WhatsApp wants the country code
	let n = String(mobile).replace(/\D/g, "")
	if (n.length === 10) n = "91" + n
	return `https://wa.me/${n}`
}
</script>
