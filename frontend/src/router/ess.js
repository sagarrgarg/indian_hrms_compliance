const routes = [
	{
		name: "PoliciesDashboard",
		path: "/policies",
		component: () => import("@/views/policy/Dashboard.vue"),
	},
	{
		name: "PolicyAcknowledgeView",
		path: "/policies/:id",
		props: true,
		component: () => import("@/views/policy/AcknowledgeView.vue"),
	},
	{
		name: "SOPLibrary",
		path: "/sops",
		component: () => import("@/views/sop/Library.vue"),
	},
	{
		name: "SOPDetailView",
		path: "/sops/:id",
		props: true,
		component: () => import("@/views/sop/DetailView.vue"),
	},
	{
		name: "NoticesDashboard",
		path: "/notices",
		component: () => import("@/views/notice/Dashboard.vue"),
	},
	{
		name: "NoticeDetailView",
		path: "/notices/:id",
		props: true,
		component: () => import("@/views/notice/DetailView.vue"),
	},
	{
		name: "TrainingDashboard",
		path: "/training",
		component: () => import("@/views/training/Dashboard.vue"),
	},
	{
		name: "TrainingDetailView",
		path: "/training/:id",
		props: true,
		component: () => import("@/views/training/DetailView.vue"),
	},
	{
		name: "TasksDashboard",
		path: "/tasks",
		component: () => import("@/views/task/Dashboard.vue"),
	},
	{
		name: "AssignTeamTask",
		path: "/tasks/assign",
		component: () => import("@/views/task/AssignTeamTask.vue"),
	},
	{
		name: "TaskDetailView",
		path: "/tasks/:id",
		props: true,
		component: () => import("@/views/task/TaskDetailView.vue"),
	},
	{
		name: "DueView",
		path: "/due/:id",
		props: true,
		component: () => import("@/views/task/DueView.vue"),
	},
	{
		name: "ExitDashboard",
		path: "/exit",
		component: () => import("@/views/exit/Dashboard.vue"),
	},
	{
		name: "MyDepartment",
		path: "/my-department",
		component: () => import("@/views/MyDepartment.vue"),
	},
	{
		name: "MyTeam",
		path: "/my-team",
		component: () => import("@/views/MyTeam.vue"),
	},
	{
		name: "ResignationForm",
		path: "/exit/resign",
		component: () => import("@/views/exit/ResignationForm.vue"),
	},
	{
		name: "GrievancesDashboard",
		path: "/grievances",
		component: () => import("@/views/grievance/Dashboard.vue"),
	},
	{
		name: "GrievanceForm",
		path: "/grievances/new",
		component: () => import("@/views/grievance/GrievanceForm.vue"),
	},
	{
		name: "POSHDashboard",
		path: "/posh",
		component: () => import("@/views/posh/Dashboard.vue"),
	},
	{
		name: "POSHForm",
		path: "/posh/new",
		component: () => import("@/views/posh/POSHForm.vue"),
	},
	{
		name: "POSHDetailView",
		path: "/posh/:id",
		props: true,
		component: () => import("@/views/posh/POSHDetailView.vue"),
	},
	{
		name: "PrivacyDashboard",
		path: "/privacy",
		component: () => import("@/views/privacy/Dashboard.vue"),
	},
	{
		name: "ConsentNoticeView",
		path: "/privacy/consent/:purposeCode",
		props: true,
		component: () => import("@/views/privacy/ConsentNoticeView.vue"),
	},
	{
		name: "ErasureRequestForm",
		path: "/privacy/erasure",
		component: () => import("@/views/privacy/ErasureRequestForm.vue"),
	},
	{
		name: "ApprovalsInbox",
		path: "/approvals",
		component: () => import("@/views/approvals/Inbox.vue"),
	},
	{
		name: "Cockpit",
		path: "/cockpit",
		component: () => import("@/views/Cockpit.vue"),
		beforeEnter: async (to, from, next) => {
			const { canViewCockpit } = await import("@/data/cockpit")
			try {
				await (canViewCockpit.promise || canViewCockpit.reload())
			} catch (e) {
				// fall through — backend get_hr_cockpit still enforces access
			}
			next(canViewCockpit.data === false ? { name: "Home" } : true)
		},
	},
	{
		name: "OrgChart3D",
		path: "/org-chart-3d",
		component: () => import("@/views/OrgChart3D.vue"),
		beforeEnter: async (to, from, next) => {
			const { canViewCockpit } = await import("@/data/cockpit")
			try {
				await (canViewCockpit.promise || canViewCockpit.reload())
			} catch (e) {
				/* backend get_org_graph still enforces access */
			}
			next(canViewCockpit.data === false ? { name: "Home" } : true)
		},
	},
	{
		name: "MyDocuments",
		path: "/my-documents",
		component: () => import("@/views/documents/Dashboard.vue"),
	},
	{
		name: "AssetRequests",
		path: "/asset-requests",
		component: () => import("@/views/asset_request/Dashboard.vue"),
	},
	{
		name: "TaxDeclaration",
		path: "/tax-declaration",
		component: () => import("@/views/tax/Declaration.vue"),
	},
	{
		name: "ManageKraTasks",
		path: "/manage-kra-tasks",
		component: () => import("@/views/ManageKraTasks.vue"),
		beforeEnter: async (to, from, next) => {
			const { canViewCockpit } = await import("@/data/cockpit")
			try {
				await (canViewCockpit.promise || canViewCockpit.reload())
			} catch (e) {
				/* backend kra_tasks endpoints still enforce access */
			}
			next(canViewCockpit.data === false ? { name: "Home" } : true)
		},
	},
	{
		name: "EditProfile",
		path: "/profile/edit",
		component: () => import("@/views/EditProfile.vue"),
	},
	{
		name: "MyProfileUpdates",
		path: "/profile/updates",
		component: () => import("@/views/MyProfileUpdates.vue"),
	},
	{
		name: "OrgAttendance",
		path: "/attendance/org",
		component: () => import("@/views/OrgAttendance.vue"),
	},
]

export default routes
