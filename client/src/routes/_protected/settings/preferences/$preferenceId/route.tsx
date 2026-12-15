import { Outlet, createFileRoute } from '@tanstack/react-router'
import * as z from 'zod'

import { upperFirst } from '@/shared/lib/text'
import { getMePreference } from '@/shared/queries/me'

const preferenceParamsSchema = z.object({
  preferenceId: z.string(),
})

const RouteComponent = () => <Outlet />

export const Route = createFileRoute(
  '/_protected/settings/preferences/$preferenceId',
)({
  component: RouteComponent,
  params: {
    parse: (rawParams) => preferenceParamsSchema.parse(rawParams),
  },
  beforeLoad: async ({ context, params }) => {
    const { preferenceId } = params

    const mePreference = await context.queryClient.ensureQueryData(
      getMePreference(preferenceId),
    )

    return {
      mePreference,
    }
  },
  loader: ({ context }) => {
    const { mePreference } = context

    return {
      breadcrumb: `${upperFirst(mePreference.name)} konfigurációja`,
    }
  },
})
