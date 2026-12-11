/** A date such as "Dec 10, 2026" in the user's locale, or null if unparseable. */
export function formatDate(isoTimestamp: string): string | null {
  const date = new Date(isoTimestamp)
  if (Number.isNaN(date.getTime())) return null
  return date.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
}

/**
 * The URL if it is an absolute http(s) URL, else null. Article URLs come from
 * third-party feeds, so anything else (e.g. `javascript:`) is never linked.
 */
export function safeExternalUrl(url: string): string | null {
  try {
    const parsed = new URL(url)
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : null
  } catch {
    return null
  }
}

/** A date and time such as "Dec 10, 2026, 8:30 AM" in the user's locale, or null if unparseable. */
export function formatDateTime(isoTimestamp: string): string | null {
  const date = new Date(isoTimestamp)
  if (Number.isNaN(date.getTime())) return null
  return date.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  })
}
