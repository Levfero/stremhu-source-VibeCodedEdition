import { queryOptions, useMutation } from '@tanstack/react-query'

import type {
  NetworkAutoSetupRequest,
  NetworkLocalSetupRequest,
  NetworkManualSetupRequest,
} from '../lib/source/source-client'
import {
  networkGetDdnsProviders,
  networkGetSettings,
  networkSetup,
} from '../lib/source/source-client'

export const getNetworkSettings = queryOptions({
  queryKey: ['network', 'settings'],
  queryFn: async ({ signal }: { signal: AbortSignal }) => {
    const settings = await networkGetSettings({ signal })
    return settings
  },
})

export const getNetworkProviders = queryOptions({
  queryKey: ['network', 'providers'],
  queryFn: async ({ signal }: { signal: AbortSignal }) => {
    const providers = await networkGetDdnsProviders({ signal })
    return providers
  },
})

export function useNetworkConfig() {
  return useMutation({
    mutationFn: async (
      payload:
        | NetworkLocalSetupRequest
        | NetworkAutoSetupRequest
        | NetworkManualSetupRequest,
    ) => {
      const response = await networkSetup(payload)
      return response
    },
  })
}
