import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, expect, it, vi } from 'vitest'

import { Dialogs } from '@/routes/-features/dialogs/dialogs'
import { useDialogsStore } from '@/routes/-features/dialogs/dialogs-store'
import { UserItem } from '@/routes/_protected/dashboard/users/-components/user-item'
import type { UserResponse } from '@/shared/lib/source/source-client'

const { deleteUser } = vi.hoisted(() => ({ deleteUser: vi.fn() }))

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/shared/queries/users', async (original) => ({
  ...(await original<object>()),
  useUserDelete: () => ({ mutateAsync: deleteUser }),
}))
vi.mock('@tanstack/react-router', async (original) => ({
  ...(await original<object>()),
  Link: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}))

afterEach(() => {
  cleanup()
  useDialogsStore.setState({ dialogs: [] })
  vi.clearAllMocks()
})

it('reports a failed user deletion and keeps the dialog open for a retry', async () => {
  const user = {
    id: 'one',
    username: 'fixture',
    role: { id: 'user', name: 'Fixture' },
  } as UserResponse
  deleteUser.mockRejectedValueOnce({
    response: { data: { detail: 'Nem törölhető.' } },
  })
  deleteUser.mockResolvedValueOnce(undefined)
  render(
    <>
      <UserItem user={user} deleteDisabled={false} />
      <Dialogs />
    </>,
  )
  const click = (name?: string) =>
    act(async () => {
      fireEvent.click(screen.getByRole('button', { name }))
      await Promise.resolve()
    })

  await click()
  await click('Megerősítés')
  expect(toast.error).toHaveBeenCalledWith('Nem törölhető.')
  expect(useDialogsStore.getState().dialogs[0].open).toBe(true)

  await click('Megerősítés')
  expect(deleteUser).toHaveBeenCalledTimes(2)
  expect(useDialogsStore.getState().dialogs.some((d) => d.open)).toBe(false)
})
