import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type * as SourceClient from '@/shared/lib/source/source-client'
import type {
  DiagnosticsStateResponse,
  LogEntryResponse,
  LogListResponse,
} from '@/shared/lib/source/source-client'
import { getDiagnosticsState, getLogs } from '@/shared/queries/diagnostics'

import { LogsRoute } from './index'

const { getLogsMock, updateStateMock } = vi.hoisted(() => ({
  getLogsMock: vi.fn(),
  updateStateMock: vi.fn(),
}))

vi.mock('@/shared/lib/source/source-client', async (importOriginal) => ({
  ...(await importOriginal<typeof SourceClient>()),
  diagnosticsGetLogs: getLogsMock,
  diagnosticsGetState: vi.fn(),
  diagnosticsUpdateState: updateStateMock,
}))

function state(
  overrides: Partial<DiagnosticsStateResponse> = {},
): DiagnosticsStateResponse {
  return {
    enabled: false,
    verboseLogging: false,
    thresholdMs: 50,
    expiresAt: null,
    stallsDetected: 0,
    maxStallMs: null,
    gcPausesDetected: 0,
    maxGcPauseMs: null,
    suppressedReports: 0,
    ...overrides,
  }
}

function entry(seq: number, level: string, message: string): LogEntryResponse {
  return {
    seq,
    time: '2026-11-29T10:00:00Z',
    level,
    logger: 'app.test',
    message,
    exception: null,
  }
}

function logs(entries: LogEntryResponse[]): LogListResponse {
  return {
    entries,
    lastSeq: entries.at(-1)?.seq ?? 0,
    capacity: 1000,
  }
}

function renderPage(diagnostics: DiagnosticsStateResponse) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  })
  client.setQueryData(getDiagnosticsState.queryKey, diagnostics)
  client.setQueryData(
    getLogs('DEBUG').queryKey,
    logs([
      entry(1, 'WARNING', 'régebbi figyelmeztetés'),
      entry(2, 'ERROR', 'újabb hiba'),
    ]),
  )
  render(
    <QueryClientProvider client={client}>
      <LogsRoute />
    </QueryClientProvider>,
  )
}

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('Napló és diagnosztika oldal', () => {
  it('shows the newest entry first', () => {
    renderPage(state())

    const items = within(screen.getByRole('list', { name: 'Naplóbejegyzések' }))
      .getAllByRole('listitem')
      .map((item) => item.textContent)
    expect(items[0]).toContain('újabb hiba')
    expect(items[1]).toContain('régebbi figyelmeztetés')
  })

  it('asks the server for the chosen minimum level', async () => {
    getLogsMock.mockResolvedValue(logs([entry(2, 'ERROR', 'újabb hiba')]))
    renderPage(state())

    fireEvent.click(screen.getByRole('button', { name: 'Csak hiba' }))

    await waitFor(() =>
      expect(getLogsMock).toHaveBeenCalledWith(
        { min_level: 'ERROR' },
        { signal: expect.anything() },
      ),
    )
    expect(
      screen
        .getByRole('button', { name: 'Csak hiba' })
        .getAttribute('aria-pressed'),
    ).toBe('true')
  })

  it('switches the stall monitor on without the verbose log', async () => {
    updateStateMock.mockResolvedValue(
      state({ enabled: true, expiresAt: '2026-11-29T12:00:00Z' }),
    )
    renderPage(state())

    expect(
      screen.getByRole('switch', { name: 'Részletes napló (INFO)' }),
    ).toHaveProperty('disabled', true)
    fireEvent.click(screen.getByRole('switch', { name: 'Akadásfigyelő' }))

    await waitFor(() =>
      expect(updateStateMock).toHaveBeenCalledWith({
        enabled: true,
        verboseLogging: false,
      }),
    )
    expect(await screen.findByText(/Automatikusan kikapcsol/)).toBeTruthy()
  })

  it('switching the monitor off also turns the verbose log off', async () => {
    updateStateMock.mockResolvedValue(
      state({ stallsDetected: 3, maxStallMs: 142 }),
    )
    renderPage(
      state({
        enabled: true,
        verboseLogging: true,
        expiresAt: '2026-11-29T12:00:00Z',
      }),
    )

    fireEvent.click(screen.getByRole('switch', { name: 'Akadásfigyelő' }))

    await waitFor(() =>
      expect(updateStateMock).toHaveBeenCalledWith({
        enabled: false,
        verboseLogging: false,
      }),
    )
    expect(
      await screen.findByText(
        /Utolsó mérés: akadás: 3 \(leghosszabb: 142 ms\)/,
      ),
    ).toBeTruthy()
  })
})
