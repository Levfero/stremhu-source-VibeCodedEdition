import type { ClassValue } from 'clsx'
import { clsx } from 'clsx'
import { format } from 'date-fns'
import { twMerge } from 'tailwind-merge'

function readDetail(error: unknown): unknown {
  if (typeof error !== 'object' || error === null) return undefined
  const response = (error as { response?: unknown }).response
  if (typeof response !== 'object' || response === null) return undefined
  const data = (response as { data?: unknown }).data
  if (typeof data !== 'object' || data === null) return undefined
  return (data as { detail?: unknown }).detail
}

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function parseApiError(error: unknown): string {
  let message = 'Váratlan hiba történt, próbáld újra!'

  const errorMessage: unknown = readDetail(error)

  if (errorMessage) {
    message = Array.isArray(errorMessage)
      ? errorMessage.join('\n')
      : (errorMessage as string)
  }

  return message
}

export const sleep = (ms: number) =>
  new Promise((resolve) => setTimeout(resolve, ms))

export function assertExists<T>(value: T): asserts value is NonNullable<T> {
  if (!value) {
    throw new Error('A store nem érhető el!')
  }
}

export function formatDateTime(dateTime: string) {
  return format(dateTime, 'yyyy.MM.dd. HH:mm')
}
