import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, renderHook } from '@testing-library/react'
import type { PropsWithChildren } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SystemSettingsResponse } from '@/shared/lib/source/source-client'
import { systemUpdateSettings } from '@/shared/lib/source/source-client'

import { useSystemSettingsUpdate } from './system'

vi.mock('@/shared/lib/source/source-client', async (original) => ({
  ...(await original<object>()),
  systemUpdateSettings: vi.fn(),
}))

function setup() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  function Wrapper({ children }: PropsWithChildren) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
  }
  return { client, wrapper: Wrapper }
}

beforeEach(() => {
  vi.mocked(systemUpdateSettings).mockResolvedValue(
    {} as SystemSettingsResponse,
  )
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('useSystemSettingsUpdate cache refresh', () => {
  it('invalidates the system settings and status queries after success', async () => {
    const { client, wrapper } = setup()
    const invalidateSpy = vi.spyOn(client, 'invalidateQueries')
    const fetchSpy = vi.spyOn(client, 'fetchQuery')
    const { result } = renderHook(() => useSystemSettingsUpdate(), { wrapper })
    await act(() =>
      result.current.mutateAsync({ keepSeedSeconds: 0, hitAndRun: false }),
    )
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ['system', 'settings'],
    })
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ['system', 'status'],
    })
    expect(fetchSpy).not.toHaveBeenCalled()
  })
})
