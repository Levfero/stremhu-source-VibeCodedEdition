import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  RouterProvider,
  createMemoryHistory,
  createRouter,
} from '@tanstack/react-router'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { routeTree } from '@/routeTree.gen'
import { AXIOS_INSTANCE } from '@/shared/lib/source/source-client-instance'

const status = {
  configured: true,
  version: '0.0.0',
  appUrl: 'https://fixture.invalid',
  hostIp: '192.0.2.1',
  port: 3000,
  isReverseProxy: false,
}
const me = {
  id: 'one',
  username: 'fixture',
  role: { id: 'user', name: 'Fixture' },
  apiKey: 'synthetic-key',
}

const originalAdapter = AXIOS_INSTANCE.defaults.adapter

function openLogout(logoutFails: boolean) {
  let loggedIn = true
  AXIOS_INSTANCE.defaults.adapter = (config) => {
    const url = config.url ?? ''
    let data: unknown = []
    if (url === '/api/system/status') data = status
    if (url === '/api/auth/logout') {
      if (logoutFails) return Promise.reject(new Error('synthetic failure'))
      loggedIn = false
      data = null
    }
    if (url === '/api/me/') data = loggedIn ? me : null
    return Promise.resolve({
      data,
      status: 200,
      statusText: 'OK',
      headers: {},
      config,
    })
  }

  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  const router = createRouter({
    routeTree,
    context: { queryClient },
    history: createMemoryHistory({ initialEntries: ['/logout'] }),
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return router
}

beforeEach(() => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  AXIOS_INSTANCE.defaults.adapter = originalAdapter
})

describe('logout route', () => {
  it('sends the user to the login page after a successful logout', async () => {
    const router = openLogout(false)
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'), {
      timeout: 5000,
    })
  })

  it('reports a failed logout and leaves the spinner page', async () => {
    const router = openLogout(true)
    await waitFor(() => expect(router.state.location.pathname).toBe('/'), {
      timeout: 5000,
    })
    expect(
      await screen.findByText('Váratlan hiba történt, próbáld újra!'),
    ).toBeTruthy()
    expect(screen.queryByText('Kijelentkezés...')).toBeNull()
  })
})
