import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useDialogsStore } from '@/routes/-features/dialogs/dialogs-store'

import { TokenRegenerate } from './token-regenerate'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

function findConfirmDialog() {
  const dialog = useDialogsStore
    .getState()
    .dialogs.find((d) => d.type === 'CONFIRM')
  if (!dialog) throw new Error('Expected an open CONFIRM dialog')
  return dialog
}

async function clickTrigger() {
  await act(async () => {
    fireEvent.click(screen.getByRole('button'))
    await Promise.resolve()
  })
}

afterEach(() => {
  cleanup()
  useDialogsStore.setState({ dialogs: [] })
  vi.clearAllMocks()
})

describe('TokenRegenerate', () => {
  it('renders the key-management card and trigger button', () => {
    render(<TokenRegenerate onSubmit={vi.fn()} />)

    expect(screen.getByText('Kulcs kezelése')).toBeTruthy()
    expect(screen.getByText('Új kulcs kérése')).toBeTruthy()
    expect(screen.getByRole('button')).toBeTruthy()
  })

  it('defers onSubmit until the confirm dialog is confirmed', async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined)
    render(<TokenRegenerate onSubmit={onSubmit} />)

    await clickTrigger()

    expect(findConfirmDialog().open).toBe(true)
    expect(onSubmit).not.toHaveBeenCalled()

    const dialog = findConfirmDialog()
    await act(async () => {
      await dialog.handleConfirm(dialog.id)
    })

    expect(onSubmit).toHaveBeenCalledTimes(1)
  })

  it('shows the success toast after a confirmed regeneration', async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined)
    render(<TokenRegenerate onSubmit={onSubmit} />)

    await clickTrigger()

    const dialog = findConfirmDialog()
    await act(async () => {
      await dialog.handleConfirm(dialog.id)
    })

    expect(toast.success).toHaveBeenCalledWith('Új kulcs generálása elkészült.')
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('shows the parsed API error and rethrows when onSubmit fails', async () => {
    const apiErr = new Error('synthetic')
    ;(apiErr as unknown as { response: unknown }).response = {
      data: { detail: 'API hibajelzés' },
    }
    const onSubmit = vi.fn().mockRejectedValue(apiErr)
    render(<TokenRegenerate onSubmit={onSubmit} />)

    await clickTrigger()

    const dialog = findConfirmDialog()
    await act(async () => {
      await expect(dialog.handleConfirm(dialog.id)).rejects.toThrow()
    })

    expect(toast.error).toHaveBeenCalledWith('API hibajelzés')
    expect(toast.success).not.toHaveBeenCalled()

    // Fallback message variant: error without a parsed API detail.
    onSubmit.mockRejectedValueOnce(new Error('plain'))
    await act(async () => {
      await expect(dialog.handleConfirm(dialog.id)).rejects.toThrow()
    })
    expect(toast.error).toHaveBeenCalledWith(
      'Váratlan hiba történt, próbáld újra!',
    )
  })

  it('disables the trigger while pending and ignores a second click (race guard)', async () => {
    let resolveSubmit!: () => void
    const onSubmit = vi.fn(
      () =>
        new Promise<void>((r) => {
          resolveSubmit = r
        }),
    )
    render(<TokenRegenerate onSubmit={onSubmit} />)

    const button = screen.getByRole('button')
    const actions = button.closest('[data-slot="item-actions"]') as HTMLElement

    await clickTrigger()

    const dialog = findConfirmDialog()
    const confirmPromise = dialog.handleConfirm(dialog.id)
    await act(async () => {
      await Promise.resolve()
    })

    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect((button as HTMLButtonElement).disabled).toBe(true)

    // Second click on the ItemActions container: swallowed by `if (pending) return`.
    fireEvent.click(actions)
    expect(onSubmit).toHaveBeenCalledTimes(1)

    await act(async () => {
      resolveSubmit()
      await confirmPromise
    })

    expect((button as HTMLButtonElement).disabled).toBe(false)
    expect(toast.success).toHaveBeenCalledWith('Új kulcs generálása elkészült.')
  })
})
