import { createResource } from "frappe-ui"
import { employeeResource } from "./employee"
import { reactive } from "vue"

// loaded by the card that shows it, not on every page
export const expenseClaimSummary = createResource({
	url: "indian_hrms_compliance.api.get_expense_claim_summary",
	cache: "indian_hrms_compliance:expense_claim_summary",
})

const transformClaimData = (data) => {
	return data.map((claim) => {
		claim.doctype = "Expense Claim"
		return claim
	})
}

let claimsShown = false

export const myClaims = createResource({
	url: "indian_hrms_compliance.api.get_expense_claims",
	params: {
		employee: employeeResource.data.name,
		limit: 10,
	},
	auto: true,
	cache: "indian_hrms_compliance:my_claims",
	transform(data) {
		return transformClaimData(data)
	},
	onSuccess() {
		if (claimsShown && expenseClaimSummary.fetched) expenseClaimSummary.reload()
		claimsShown = true
	},
})

export const teamClaims = createResource({
	url: "indian_hrms_compliance.api.get_expense_claims",
	params: {
		employee: employeeResource.data.name,
		approver_id: employeeResource.data.user_id,
		for_approval: 1,
		limit: 10,
	},
	auto: true,
	cache: "indian_hrms_compliance:team_claims",
	transform(data) {
		return transformClaimData(data)
	},
})

export let claimTypesByID = reactive({})

export const claimTypesResource = createResource({
	url: "indian_hrms_compliance.api.get_expense_claim_types",
	auto: true,
	transform(data) {
		return data.map((row) => {
			claimTypesByID[row.name] = row
			return row
		})
	},
})
