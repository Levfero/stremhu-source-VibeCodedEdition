import {
  queryOptions,
  useMutation,
  useQueryClient,
} from '@tanstack/react-query'

import type {
  DiagnosticsStateResponse,
  DiagnosticsUpdateRequest,
  LogLevel,
} from '../lib/source/source-client'
import {
  diagnosticsGetLogs,
  diagnosticsGetState,
  diagnosticsUpdateState,
} from '../lib/source/source-client'

export const LOGS_REFRESH_MS = 5000

export function diagnosticsRefetchInterval(
  state: DiagnosticsStateResponse | undefined,
): number | false {
  // Bekapcsolt figyelőnél a számlálók és a lejárat követése; kikapcsolva nincs mit frissíteni.
  return state?.enabled ? LOGS_REFRESH_MS : false
}

export const getDiagnosticsState = queryOptions({
  queryKey: ['diagnostics', 'state'],
  refetchIntervalInBackground: false,
  refetchInterval: (query) => diagnosticsRefetchInterval(query.state.data),
  queryFn: async ({ signal }: { signal: AbortSignal }) => {
    const response = await diagnosticsGetState({ signal })
    return response
  },
})

export function getLogs(minLevel: LogLevel) {
  return queryOptions({
    queryKey: ['diagnostics', 'logs', minLevel],
    // Csak látható lapon frissül: a háttérben hagyott oldal nem kérdez folyamatosan.
    refetchIntervalInBackground: false,
    refetchInterval: LOGS_REFRESH_MS,
    queryFn: async ({ signal }: { signal: AbortSignal }) => {
      const response = await diagnosticsGetLogs(
        { min_level: minLevel },
        { signal },
      )
      return response
    },
  })
}

export function useUpdateDiagnostics() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: DiagnosticsUpdateRequest) => {
      const response = await diagnosticsUpdateState(payload)
      return response
    },
    onSuccess: (response) => {
      queryClient.setQueryData(getDiagnosticsState.queryKey, response)
    },
  })
}
