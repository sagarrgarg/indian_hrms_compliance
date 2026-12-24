import { toast } from "frappe-ui"

import { __ } from "@/plugins/translationsPlugin"

// frappe-ui 0.1's toast is one function that takes everything; it has no toast.success or
// toast.error, and calling those throws after the work is done
export function showSuccess(text, title = __("Success")) {
	toast({
		title,
		text,
		icon: "check-circle",
		position: "bottom-center",
		iconClasses: "text-green-500",
	})
}

export function showError(text, title = __("Error")) {
	toast({
		title,
		text,
		icon: "alert-circle",
		position: "bottom-center",
		iconClasses: "text-red-500",
	})
}
