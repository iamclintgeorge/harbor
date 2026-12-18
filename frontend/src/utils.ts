export function errorMessage(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error ?? '')
  // frappe-ui prefixes the error type: "Error: <message>".
  return message.replace(/^Error: /, '') || 'Something went wrong.'
}

export function appUrl(port: number): string {
  return `${window.location.protocol}//${window.location.hostname}:${port}`
}

export function formatMemory(megabytes: number): string {
  return megabytes >= 1024 ? `${(megabytes / 1024).toFixed(1).replace(/\.0$/, '')} GB` : `${megabytes} MB`
}

export function lanHostname(label: string, settings: { lan_name: string; hostname_style: string }): string {
  return settings.hostname_style === 'flat' ? `${label}-${settings.lan_name}.local` : `${label}.${settings.lan_name}.local`
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`
}

export function formatDateTime(value: string): string {
  return new Date(value).toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' })
}
