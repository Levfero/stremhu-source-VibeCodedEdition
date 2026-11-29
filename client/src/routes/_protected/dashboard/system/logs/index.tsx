import { useQuery, useSuspenseQuery } from '@tanstack/react-query'
import { createFileRoute } from '@tanstack/react-router'
import { format } from 'date-fns'
import { DownloadIcon } from 'lucide-react'
import { useState } from 'react'
import { toast } from 'sonner'

import { Badge } from '@/shared/components/ui/badge'
import { Button } from '@/shared/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/shared/components/ui/card'
import { Label } from '@/shared/components/ui/label'
import { Switch } from '@/shared/components/ui/switch'
import type {
  DiagnosticsStateResponse,
  DiagnosticsUpdateRequest,
  LogEntryResponse,
  LogLevel,
} from '@/shared/lib/source/source-client'
import { formatDateTime, parseApiError } from '@/shared/lib/utils'
import {
  getDiagnosticsState,
  getLogs,
  useUpdateDiagnostics,
} from '@/shared/queries/diagnostics'

import { downloadText, logsToText } from './-log-text'

export const Route = createFileRoute('/_protected/dashboard/system/logs/')({
  component: LogsRoute,
})

const LEVEL_FILTERS: { value: LogLevel; label: string }[] = [
  { value: 'DEBUG', label: 'Minden' },
  { value: 'INFO', label: 'Info és fölötte' },
  { value: 'WARNING', label: 'Figyelmeztetés és fölötte' },
  { value: 'ERROR', label: 'Csak hiba' },
]

function levelVariant(level: string) {
  if (level === 'ERROR' || level === 'CRITICAL') return 'destructive'
  if (level === 'WARNING') return 'default'
  return 'secondary'
}

function maxLabel(value: number | null | undefined) {
  return value ? ` (leghosszabb: ${Math.round(value)} ms)` : ''
}

function DiagnosticsCard({ state }: { state: DiagnosticsStateResponse }) {
  const { mutateAsync, isPending } = useUpdateDiagnostics()

  const update = async (payload: DiagnosticsUpdateRequest) => {
    try {
      await mutateAsync(payload)
    } catch (error) {
      toast.error(parseApiError(error))
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Diagnosztika</CardTitle>
        <CardDescription>
          Ideiglenes akadásfigyelő: ha a szerver {state.thresholdMs} ms-nál
          tovább nem válaszol, a naplóba írja, melyik kódsor tartotta fel, és
          méri a szemétgyűjtés szüneteit. 2 óra után magától kikapcsol, és
          újraindításkor is kikapcsolva indul.
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-4">
        <div className="flex items-center space-x-2">
          <Switch
            id="diagnostics-enabled"
            checked={state.enabled}
            disabled={isPending}
            onCheckedChange={(checked) =>
              void update({
                enabled: checked,
                verboseLogging: checked ? state.verboseLogging : false,
              })
            }
          />
          <Label htmlFor="diagnostics-enabled">Akadásfigyelő</Label>
        </div>
        <div className="grid gap-1">
          <div className="flex items-center space-x-2">
            <Switch
              id="diagnostics-verbose"
              checked={state.verboseLogging}
              disabled={isPending || !state.enabled}
              onCheckedChange={(checked) =>
                void update({ enabled: true, verboseLogging: checked })
              }
            />
            <Label htmlFor="diagnostics-verbose">Részletes napló (INFO)</Label>
          </div>
          <p className="text-sm text-muted-foreground">
            A streamkérések és a háttérfolyamatok is megjelennek a naplóban, így
            könnyebb összevetni őket az akadásokkal. A konténer naplója nem
            változik.
          </p>
        </div>
        <div className="grid gap-1 text-sm">
          {state.enabled && state.expiresAt && (
            <p>Automatikusan kikapcsol: {formatDateTime(state.expiresAt)}</p>
          )}
          <p>
            {state.enabled ? 'Észlelt akadás' : 'Utolsó mérés: akadás'}:{' '}
            {state.stallsDetected}
            {maxLabel(state.maxStallMs)}
          </p>
          <p>
            Szemétgyűjtési szünet (legalább 10 ms): {state.gcPausesDetected}
            {maxLabel(state.maxGcPauseMs)}
          </p>
          {state.suppressedReports > 0 && (
            <p className="text-muted-foreground">
              A naplóba nem írt (percenként 60 fölötti) jelzés:{' '}
              {state.suppressedReports}
            </p>
          )}
        </div>
      </CardContent>
    </Card>
  )
}

function LogEntry({ entry }: { entry: LogEntryResponse }) {
  return (
    <li className="grid gap-1 border-b py-2 last:border-b-0">
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span>{format(entry.time, 'MM.dd. HH:mm:ss')}</span>
        <Badge variant={levelVariant(entry.level)}>{entry.level}</Badge>
        <span>{entry.logger}</span>
      </div>
      <p className="font-mono text-xs whitespace-pre-wrap break-words">
        {entry.message}
      </p>
      {entry.exception && (
        <details className="text-xs">
          <summary className="cursor-pointer text-muted-foreground">
            Részletek
          </summary>
          <pre className="mt-1 overflow-x-auto font-mono whitespace-pre-wrap break-words">
            {entry.exception}
          </pre>
        </details>
      )}
    </li>
  )
}

export function LogsRoute() {
  const { data: state } = useSuspenseQuery(getDiagnosticsState)
  const [minLevel, setMinLevel] = useState<LogLevel>('DEBUG')
  const { data: logs } = useQuery(getLogs(minLevel))
  const entries = logs?.entries ?? []

  const handleDownload = () => {
    downloadText(
      logsToText(entries),
      `stremhu-naplo-${format(new Date(), 'yyyyMMdd-HHmmss')}.txt`,
    )
  }

  return (
    <div className="grid gap-4">
      <DiagnosticsCard state={state} />
      <Card>
        <CardHeader>
          <CardTitle>Napló</CardTitle>
          <CardDescription>
            Az utolsó {logs?.capacity ?? 1000} bejegyzés a szerver memóriájából,
            a legújabb elöl; újraindításkor törlődik. A kulcsok, tokenek és
            hálózati címek ugyanúgy ki vannak szűrve, mint a konténer
            naplójában.
          </CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4">
          <div className="flex flex-wrap items-center gap-2">
            {LEVEL_FILTERS.map((filter) => (
              <Button
                key={filter.value}
                size="sm"
                variant={minLevel === filter.value ? 'default' : 'outline'}
                aria-pressed={minLevel === filter.value}
                onClick={() => setMinLevel(filter.value)}
              >
                {filter.label}
              </Button>
            ))}
            <Button
              size="sm"
              variant="secondary"
              disabled={entries.length === 0}
              onClick={handleDownload}
            >
              <DownloadIcon />
              Letöltés
            </Button>
          </div>
          {entries.length === 0 ? (
            <p className="text-sm text-muted-foreground">Nincs bejegyzés.</p>
          ) : (
            <ul aria-label="Naplóbejegyzések">
              {[...entries].reverse().map((entry) => (
                <LogEntry key={entry.seq} entry={entry} />
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </div>
  )
}
