import { describe, expect, it, vi } from 'vitest'

import { getLogs } from './diagnostics'
import { getMe, getMePreference } from './me'

const calls = vi.hoisted(() => ({
  diagnosticsGetLogs: vi.fn(),
  meGet: vi.fn(),
  meGetPreference: vi.fn(),
}))

vi.mock('@/shared/lib/source/source-client', () => ({
  diagnosticsGetLogs: calls.diagnosticsGetLogs,
  meGet: calls.meGet,
  meGetPreference: calls.meGetPreference,
}))

describe('queryFn abort signal forwarding', () => {
  it('forwards the signal to shape-a calls (no args)', async () => {
    const signal = new AbortController().signal
    await getMe().queryFn!({ signal } as never)
    expect(calls.meGet).toHaveBeenCalledWith({ signal })
  })

  it('forwards the signal to shape-b calls (path params)', async () => {
    const signal = new AbortController().signal
    await getMePreference('p1').queryFn!({ signal } as never)
    expect(calls.meGetPreference).toHaveBeenCalledWith('p1', { signal })
  })

  it('forwards the signal to shape-c calls (params object)', async () => {
    const signal = new AbortController().signal
    await getLogs('INFO').queryFn!({ signal } as never)
    expect(calls.diagnosticsGetLogs).toHaveBeenCalledWith(
      { min_level: 'INFO' },
      { signal },
    )
  })
})
