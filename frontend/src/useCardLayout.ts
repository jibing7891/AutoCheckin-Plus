import { useSyncExternalStore } from 'react'

// Match Tailwind lg. Build only one set of interactive rows on low-memory devices.
const desktop = window.matchMedia('(min-width: 1024px)')

function subscribe(notify: () => void) {
  desktop.addEventListener('change', notify)
  return () => desktop.removeEventListener('change', notify)
}

export function useCardLayout() {
  return useSyncExternalStore(subscribe, () => !desktop.matches)
}
