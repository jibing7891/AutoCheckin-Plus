import type { Account } from './api'

type Target = Pick<Account, 'id' | 'enabled'>

// The header checkbox only represents the current results. Explicit selections
// survive searches and may include disabled accounts for manual check-in.
export function selectionSummary(visible: Target[], selected: ReadonlySet<string>) {
  const count = visible.filter(({ id }) => selected.has(String(id))).length
  return {
    all: visible.length > 0 && count === visible.length,
    partial: count > 0 && count < visible.length,
    hidden: selected.size - count,
    targets: selected.size
      ? Array.from(selected, Number)
      : visible.filter(({ enabled }) => enabled).map(({ id }) => id),
  }
}

export function selectVisible(visible: Target[], on: boolean): Set<string> {
  return new Set(on ? visible.map(({ id }) => String(id)) : [])
}
