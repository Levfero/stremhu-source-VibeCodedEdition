import type { LogEntryResponse } from '@/shared/lib/source/source-client'

/** A naplóbejegyzések letölthető, soronkénti szöveges alakja (időrendben). */
export function logsToText(entries: LogEntryResponse[]): string {
  const lines = entries.map((entry) => {
    const head = `${entry.time} ${entry.level} ${entry.logger}: ${entry.message}`
    return entry.exception ? `${head}\n${entry.exception}` : head
  })
  return lines.length ? `${lines.join('\n')}\n` : ''
}

export function downloadText(text: string, fileName: string) {
  const blob = new Blob([text], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = fileName
  link.click()
  URL.revokeObjectURL(url)
}
