import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { OpenDialog } from './dialogs-store'
import { clearDialogs, useDialogsStore } from './dialogs-store'

const fixture: OpenDialog = {
  type: 'CONFIRM',
  resolve: () => {},
  handleConfirm: () => {},
  handleCancel: () => {},
  options: { title: 't', description: 'd' },
}

beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  clearDialogs()
  vi.useRealTimers()
})

describe('dialogs store close timers', () => {
  it('deduplicates repeated closeDialog timers for the same id', () => {
    const { openDialog, closeDialog } = useDialogsStore.getState()
    const id = openDialog(fixture)
    closeDialog(id)
    closeDialog(id)
    expect(vi.getTimerCount()).toBe(1)
    vi.advanceTimersByTime(500)
    expect(
      useDialogsStore.getState().dialogs.find((dialog) => dialog.id === id),
    ).toBeUndefined()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('clearDialogs clears pending timers and empties the store', () => {
    const { openDialog, closeDialog } = useDialogsStore.getState()
    const id = openDialog(fixture)
    closeDialog(id)
    expect(vi.getTimerCount()).toBe(1)
    clearDialogs()
    expect(vi.getTimerCount()).toBe(0)
    expect(useDialogsStore.getState().dialogs).toHaveLength(0)
  })
})
