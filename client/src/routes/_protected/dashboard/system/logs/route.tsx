import { Outlet, createFileRoute } from '@tanstack/react-router'

import { getDiagnosticsState } from '@/shared/queries/diagnostics'

export const DASHBOARD_SYSTEM_LOGS_NAME = 'Napló és diagnosztika'

const RouteComponent = () => <Outlet />

export const Route = createFileRoute('/_protected/dashboard/system/logs')({
  component: RouteComponent,
  beforeLoad: async ({ context }) => {
    await context.queryClient.ensureQueryData(getDiagnosticsState)
  },
  loader: () => {
    return { breadcrumb: DASHBOARD_SYSTEM_LOGS_NAME }
  },
})
