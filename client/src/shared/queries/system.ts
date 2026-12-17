import {
  queryOptions,
  useMutation,
  useQueryClient,
} from '@tanstack/react-query'

import type { SystemSettingsUpdateRequest } from '../lib/source/source-client'
import {
  systemGetRoles,
  systemGetSettings,
  systemGetStatus,
  systemIndexersCleanup,
  systemRestart,
  systemTorrentFilesCleanup,
  systemUpdateSettings,
} from '../lib/source/source-client'

export const getSystemStatus = queryOptions({
  queryKey: ['system', 'status'],
  staleTime: 60_000,
  gcTime: Infinity,
  queryFn: async ({ signal }: { signal: AbortSignal }) => {
    const response = await systemGetStatus({ signal })
    return response
  },
})

export const getSystemRoles = queryOptions({
  queryKey: ['system', 'roles'],
  queryFn: async ({ signal }: { signal: AbortSignal }) => {
    const response = await systemGetRoles({ signal })
    return response
  },
})

export const getSystemSettings = queryOptions({
  queryKey: ['system', 'settings'],

  queryFn: async ({ signal }: { signal: AbortSignal }) => {
    const response = await systemGetSettings({ signal })
    return response
  },
})

export function useSystemSettingsUpdate() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: SystemSettingsUpdateRequest) => {
      const response = await systemUpdateSettings(payload)
      return response
    },
    onSuccess: async () => {
      // No caller reads a fresh value directly after the mutation, so a plain
      // invalidation is enough: the active `['system','settings']` suspense
      // query refetches automatically (default refetchType: 'active').
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: getSystemSettings.queryKey }),
        queryClient.invalidateQueries({ queryKey: getSystemStatus.queryKey }),
      ])
    },
  })
}

export function useSystemTorrentFilesCleanup() {
  return useMutation({
    mutationFn: async () => {
      await systemTorrentFilesCleanup()
    },
  })
}

export function useSystemIndexersCleanup() {
  return useMutation({
    mutationFn: async () => {
      await systemIndexersCleanup()
    },
  })
}

export function useSystemRestart() {
  return useMutation({
    mutationFn: async () => {
      await systemRestart()
    },
  })
}
