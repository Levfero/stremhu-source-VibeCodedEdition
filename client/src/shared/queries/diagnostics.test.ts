import { describe, expect, it } from 'vitest'

import { logsToText } from '@/routes/_protected/dashboard/system/logs/-log-text'
import type { DiagnosticsStateResponse } from '@/shared/lib/source/source-client'

import { LOGS_REFRESH_MS, diagnosticsRefetchInterval } from './diagnostics'

const base: DiagnosticsStateResponse = {
  enabled: false,
  verboseLogging: false,
  thresholdMs: 50,
  stallsDetected: 0,
  gcPausesDetected: 0,
  suppressedReports: 0,
}

describe('diagnostics polling', () => {
  it('polls only while the monitor is on', () => {
    expect(diagnosticsRefetchInterval(undefined)).toBe(false)
    expect(diagnosticsRefetchInterval(base)).toBe(false)
    expect(diagnosticsRefetchInterval({ ...base, enabled: true })).toBe(
      LOGS_REFRESH_MS,
    )
  })
})

describe('log download text', () => {
  it('writes one line per entry and keeps the traceback under its line', () => {
    const text = logsToText([
      {
        seq: 1,
        time: '2026-11-29T10:00:00Z',
        level: 'WARNING',
        logger: 'app.diagnostics',
        message: '[loop-stall] 142 ms; app/x.py:1 f',
      },
      {
        seq: 2,
        time: '2026-11-29T10:00:01Z',
        level: 'ERROR',
        logger: 'app.test',
        message: 'hiba',
        exception: 'Traceback\nValueError: x',
      },
    ])

    expect(text).toBe(
      '2026-11-29T10:00:00Z WARNING app.diagnostics: [loop-stall] 142 ms; app/x.py:1 f\n' +
        '2026-11-29T10:00:01Z ERROR app.test: hiba\nTraceback\nValueError: x\n',
    )
    expect(logsToText([])).toBe('')
  })
})
