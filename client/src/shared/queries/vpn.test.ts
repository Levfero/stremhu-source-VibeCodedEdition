import { describe, expect, it } from 'vitest'

import { vpnRefetchInterval } from './vpn'

describe('VPN status polling', () => {
  it('does not poll while the VPN is off', () => {
    expect(vpnRefetchInterval('disabled')).toBe(false)
  })

  it('polls quickly while connecting and slowly otherwise', () => {
    expect(vpnRefetchInterval('starting')).toBe(2000)
    expect(vpnRefetchInterval('reconnecting')).toBe(2000)
    expect(vpnRefetchInterval('connected')).toBe(10000)
    expect(vpnRefetchInterval('error')).toBe(10000)
    expect(vpnRefetchInterval(undefined)).toBe(10000)
  })
})
