export function isEmptyText(value: string): boolean {
  return value === ''
}

export function upperFirst(value: string): string {
  return value.charAt(0).toUpperCase() + value.slice(1)
}

export function capitalize(value: string): string {
  return value.charAt(0).toUpperCase() + value.slice(1).toLowerCase()
}
