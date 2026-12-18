import { act, cleanup, render, screen } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, expect, it, vi } from 'vitest'

import type { PreferenceResponse } from '@/shared/lib/source/source-client'

import { PreferencesSection } from './preferences-section'

type DragEnd = (event: unknown) => Promise<void>
const dnd = vi.hoisted((): { end: unknown } => ({ end: undefined }))

vi.mock('sonner', () => ({ toast: { error: vi.fn() } }))
vi.mock('@dnd-kit/core', async (original) => ({
  ...(await original<object>()),
  DndContext: (props: { children: React.ReactNode; onDragEnd: DragEnd }) => {
    dnd.end = props.onDragEnd
    return <div>{props.children}</div>
  },
}))

afterEach(cleanup)

it('restores the saved order when the server rejects the new one', async () => {
  const items = ['a', 'b'].map((id) => ({ id }) as PreferenceResponse)
  const onReorder = vi.fn().mockRejectedValue(new Error('synthetic'))
  render(
    <PreferencesSection
      preferences={items}
      currentPreferences={items}
      toCreateLink={{}}
      renderPreference={(item) => <p data-testid="item">{item.id}</p>}
      onReorder={onReorder}
    />,
  )

  await act(() =>
    (dnd.end as DragEnd)({ active: { id: 'a' }, over: { id: 'b' } }),
  )

  expect(onReorder).toHaveBeenCalledWith(['b', 'a'])
  expect(screen.getAllByTestId('item').map((e) => e.textContent)).toEqual([
    'a',
    'b',
  ])
  expect(toast.error).toHaveBeenCalledOnce()
})
