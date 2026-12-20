import type { AnnouncementSource } from './api'

const statusPriority: Record<AnnouncementSource['status'], number> = {
  success: 2,
  unsupported: 1,
  error: 0,
}

export function siteLabel(baseUrl: string): string {
  try {
    const url = new URL(baseUrl)
    return url.host + url.pathname.replace(/\/+$/, '')
  } catch {
    return baseUrl
  }
}

/** Stable trigger for reloading announcement state after the set of accounts changes sites. */
export function siteSignature(baseUrls: string[]): string {
  return Array.from(new Set(baseUrls.map((url) => url.trim().replace(/\/+$/, '')).filter(Boolean)))
    .sort()
    .join('\n')
}

export function siteStatuses(sources: AnnouncementSource[]) {
  const bySite = new Map<string, AnnouncementSource>()
  for (const source of sources) {
    const site = siteLabel(source.base_url)
    const previous = bySite.get(site)
    if (previous) {
      const priority = statusPriority[source.status] - statusPriority[previous.status]
      const checkedAt = Date.parse(source.last_checked_at) || 0
      const previousCheck = Date.parse(previous.last_checked_at) || 0
      if (priority < 0 || (priority === 0 && checkedAt <= previousCheck)) continue
    }
    bySite.set(site, source)
  }
  return bySite
}
