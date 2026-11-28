import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useDialogsStore } from '@/routes/-features/dialogs/dialogs-store'
import type * as SourceClient from '@/shared/lib/source/source-client'
import type {
  VpnConfigResponse,
  VpnResponse,
} from '@/shared/lib/source/source-client'
import { getVpn } from '@/shared/queries/vpn'

import { VpnRoute } from './index'

const { vpnUpdate, vpnDeleteConfig, vpnSpeedTest } = vi.hoisted(() => ({
  vpnUpdate: vi.fn(),
  vpnDeleteConfig: vi.fn(),
  vpnSpeedTest: vi.fn(),
}))

vi.mock('@/shared/lib/source/source-client', async (importOriginal) => ({
  ...(await importOriginal<typeof SourceClient>()),
  vpnGetVpn: vi.fn(),
  vpnUpdateVpn: vpnUpdate,
  vpnDeleteVpnConfig: vpnDeleteConfig,
  vpnTestVpn: vi.fn(),
  vpnSpeedTestVpn: vpnSpeedTest,
}))

function entry(id: string, name: string): VpnConfigResponse {
  return {
    id,
    name,
    metadata: {
      addresses: ['10.2.0.2/32'],
      dns: ['10.2.0.1'],
      endpoint: '192.0.2.10:51820',
      peerPublicKey: 'peer',
      clientPublicKeyFingerprint: 'fingerprint',
    },
  }
}

function vpn(overrides: Partial<VpnResponse>): VpnResponse {
  return {
    state: 'connected',
    errorCode: null,
    connectedAt: null,
    activeConfigId: 'a',
    failoverAt: null,
    enabled: true,
    hasConfig: true,
    metadata: null,
    configs: [entry('a', 'Budapest')],
    autoFailover: true,
    ...overrides,
  }
}

function renderPage(data: VpnResponse) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  })
  client.setQueryData(getVpn.queryKey, data)
  render(
    <QueryClientProvider client={client}>
      <VpnRoute />
    </QueryClientProvider>,
  )
}

async function confirmOpenDialog() {
  const dialog = useDialogsStore.getState().dialogs.at(0)
  expect(dialog?.type).toBe('CONFIRM')
  await act(async () => {
    if (dialog?.type === 'CONFIRM') {
      await dialog.handleConfirm(dialog.id)
    }
  })
}

afterEach(() => {
  cleanup()
  vpnUpdate.mockReset()
  vpnDeleteConfig.mockReset()
  vpnSpeedTest.mockReset()
  useDialogsStore.setState({ dialogs: [] })
})

describe('VPN page', () => {
  it('turns the VPN off only after an explicit confirmation', async () => {
    vpnUpdate.mockResolvedValue(vpn({ enabled: false, state: 'disabled' }))
    renderPage(vpn({}))

    await act(async () => {
      fireEvent.click(
        screen.getByRole('switch', { name: 'VPN a torrentforgalomhoz' }),
      )
      await Promise.resolve()
    })
    expect(vpnUpdate).not.toHaveBeenCalled()

    await confirmOpenDialog()
    expect(vpnUpdate).toHaveBeenCalledWith({
      enabled: false,
      confirmUnprotected: true,
    })
  })

  it('cannot be switched on before a configuration is saved', () => {
    renderPage(
      vpn({
        enabled: false,
        hasConfig: false,
        state: 'disabled',
        configs: [],
        activeConfigId: null,
      }),
    )
    expect(
      screen.getByRole('switch', { name: 'VPN a torrentforgalomhoz' }),
    ).toHaveProperty('disabled', true)
  })

  it('offers failover only with a second configuration', () => {
    renderPage(vpn({}))
    expect(
      screen.getByRole('switch', {
        name: 'Automatikus átállás a következő konfigurációra',
      }),
    ).toHaveProperty('disabled', true)
    cleanup()

    renderPage(vpn({ configs: [entry('a', 'Budapest'), entry('b', 'Bécs')] }))
    expect(
      screen.getByRole('switch', {
        name: 'Automatikus átállás a következő konfigurációra',
      }),
    ).toHaveProperty('disabled', false)
  })

  it('reorders, switches and deletes saved configurations', async () => {
    const two = vpn({ configs: [entry('a', 'Budapest'), entry('b', 'Bécs')] })
    vpnUpdate.mockResolvedValue(two)
    vpnDeleteConfig.mockResolvedValue(two)
    renderPage(two)

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Budapest lejjebb' }))
      await Promise.resolve()
    })
    expect(vpnUpdate).toHaveBeenCalledWith({ order: ['b', 'a'] })

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Használat' }))
      await Promise.resolve()
    })
    expect(vpnUpdate).toHaveBeenCalledWith({ activeConfigId: 'b' })

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Bécs törlése' }))
      await Promise.resolve()
    })
    expect(vpnDeleteConfig).not.toHaveBeenCalled()
    await confirmOpenDialog()
    expect(vpnDeleteConfig).toHaveBeenCalledWith('b')
  })

  it('keeps the last configuration while the VPN is on', () => {
    renderPage(vpn({}))
    expect(
      screen.getByRole('button', { name: 'Budapest törlése' }),
    ).toHaveProperty('disabled', true)
  })

  it('runs the speed test only on a connected VPN and shows the result', async () => {
    renderPage(vpn({ state: 'reconnecting' }))
    expect(
      screen.getByRole('button', { name: 'Sebességteszt' }),
    ).toHaveProperty('disabled', true)
    cleanup()

    vpnSpeedTest.mockResolvedValue({
      configId: 'a',
      downloadMbps: 66.4,
      downloadedBytes: 25_000_000,
      durationSeconds: 3,
      latencyMs: 35,
      exitIp: '203.0.113.7',
      exitCountry: 'HU',
      exitDiffersFromDirect: true,
    })
    renderPage(vpn({}))
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Sebességteszt' }))
      await Promise.resolve()
    })
    expect(vpnSpeedTest).toHaveBeenCalledTimes(1)
    expect(await screen.findByText(/66,4 Mbit\/s/)).toBeTruthy()
    expect(screen.getByText('203.0.113.7')).toBeTruthy()
    expect(
      screen.getByText('🟢 A kilépő IP eltér a saját IP-címedtől.'),
    ).toBeTruthy()
  })

  it('tolerates the optional fields of the generated types', async () => {
    vpnSpeedTest.mockResolvedValue({
      downloadMbps: 71,
      downloadedBytes: 25_000_000,
      durationSeconds: 2.8,
      exitIp: '2001:db8::21',
    })
    renderPage({ state: 'connected', enabled: true, hasConfig: true })
    expect(screen.getByText('Még nincs mentett konfiguráció.')).toBeTruthy()
    expect(
      screen
        .getByRole('switch', {
          name: 'Automatikus átállás a következő konfigurációra',
        })
        .getAttribute('aria-checked'),
    ).toBe('false')

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Sebességteszt' }))
      await Promise.resolve()
    })
    expect(await screen.findByText(/71 Mbit\/s/)).toBeTruthy()
    expect(screen.queryByText(/Késleltetés/)).toBeNull()
    expect(
      screen.getByText('⚪ A saját IP-címeddel nem volt összevethető.'),
    ).toBeTruthy()
  })
})
