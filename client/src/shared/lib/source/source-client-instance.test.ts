import { AxiosError } from 'axios'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

function loadModule() {
  return import('./source-client-instance')
}

describe('source-client-instance 401 interceptor (HH-1)', () => {
  let mod: Awaited<ReturnType<typeof loadModule>>
  let realLocation: Location
  let assign: ReturnType<typeof vi.fn>

  function setLocation(pathname: string) {
    assign = vi.fn()
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { pathname, assign },
    })
  }

  function rejectWith(status: number, url: string) {
    const config = { url, method: 'GET' } as never
    const err = new AxiosError('err', String(status), config, undefined, {
      status,
      data: {},
      headers: {},
      config,
    } as never)
    mod.AXIOS_INSTANCE.defaults.adapter = () => Promise.reject(err)
  }

  beforeEach(async () => {
    vi.resetModules()
    mod = await loadModule()
    realLocation = window.location
  })

  afterEach(() => {
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: realLocation,
    })
  })

  it('redirects to /login on a 401 from a non-auth endpoint', async () => {
    setLocation('/home')
    rejectWith(401, '/api/torrents')

    await expect(
      mod.sourceClientInstance({ url: '/api/torrents' }),
    ).rejects.toBeDefined()

    expect(assign).toHaveBeenCalledWith('/login')
  })

  it('redirects only once for concurrent 401s', async () => {
    setLocation('/home')
    rejectWith(401, '/api/torrents')

    const p1 = mod.sourceClientInstance({ url: '/api/torrents' })
    const p2 = mod.sourceClientInstance({ url: '/api/torrents' })
    await Promise.allSettled([p1, p2])

    expect(assign).toHaveBeenCalledTimes(1)
    expect(assign).toHaveBeenCalledWith('/login')
  })

  it('does not redirect on 401 from auth endpoints', async () => {
    setLocation('/home')
    rejectWith(401, '/api/auth/login')

    await expect(
      mod.sourceClientInstance({ url: '/api/auth/login' }),
    ).rejects.toBeDefined()

    rejectWith(401, '/api/auth/pair/status/abc')
    await expect(
      mod.sourceClientInstance({ url: '/api/auth/pair/status/abc' }),
    ).rejects.toBeDefined()

    expect(assign).not.toHaveBeenCalled()
  })

  it('does not redirect when already on /login', async () => {
    setLocation('/login')
    rejectWith(401, '/api/torrents')

    await expect(
      mod.sourceClientInstance({ url: '/api/torrents' }),
    ).rejects.toBeDefined()

    expect(assign).not.toHaveBeenCalled()
  })

  it('propagates non-401 and non-axios errors without redirecting', async () => {
    setLocation('/home')

    rejectWith(500, '/api/torrents')
    await expect(
      mod.sourceClientInstance({ url: '/api/torrents' }),
    ).rejects.toBeDefined()

    mod.AXIOS_INSTANCE.defaults.adapter = () =>
      Promise.reject(new Error('network down'))
    await expect(
      mod.sourceClientInstance({ url: '/api/torrents' }),
    ).rejects.toBeDefined()

    expect(assign).not.toHaveBeenCalled()
  })
})
