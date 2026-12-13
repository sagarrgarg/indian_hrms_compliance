import { createResource } from "frappe-ui"

export const myDocuments = createResource({
	url: "indian_hrms_compliance.api.documents.get_my_documents",
	cache: "indian_hrms_compliance:my_documents",
})

export const uploadMyDocument = createResource({
	url: "indian_hrms_compliance.api.documents.upload_my_document",
	onSuccess: (data) => myDocuments.setData(data),
})

export const removeMyDocument = createResource({
	url: "indian_hrms_compliance.api.documents.remove_my_document",
	onSuccess: (data) => myDocuments.setData(data),
})

export const myAssetRequests = createResource({
	url: "indian_hrms_compliance.api.assets.get_my_asset_requests",
	cache: "indian_hrms_compliance:my_asset_requests",
})

export const raiseAssetRequest = createResource({
	url: "indian_hrms_compliance.api.assets.raise_asset_request",
	onSuccess: () => myAssetRequests.reload(),
})

export const withdrawAssetRequest = createResource({
	url: "indian_hrms_compliance.api.assets.withdraw_asset_request",
	onSuccess: () => myAssetRequests.reload(),
})
