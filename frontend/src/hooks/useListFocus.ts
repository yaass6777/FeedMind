// Keeps keyboard focus in a list of cards when the focused card is removed
// (an article dismissed, a source unfollowed, a bookmark removed). Without this
// the browser moves focus to <body> and keyboard users lose their place.

import { useCallback, useEffect, useRef } from 'react'
import type { FocusEvent } from 'react'

/**
 * Attach `ref` and `onFocus` to the element containing the cards (each card an
 * <article> child) and pass the number of cards. When a card disappears while
 * focus was inside it, focus moves to the card now in its place (or the last).
 */
export function useListFocus<T extends HTMLElement>(itemCount: number) {
  const ref = useRef<T>(null)
  // Index of the card that last had focus; null when focus is not in a card.
  const focusedIndex = useRef<number | null>(null)

  const cards = useCallback(
    () => Array.from(ref.current?.querySelectorAll<HTMLElement>(':scope > article') ?? []),
    [],
  )

  const onFocus = useCallback(
    (event: FocusEvent) => {
      const card = (event.target as Element).closest('article')
      const index = card ? cards().indexOf(card as HTMLElement) : -1
      focusedIndex.current = index >= 0 ? index : null
    },
    [cards],
  )

  useEffect(() => {
    const index = focusedIndex.current
    const active = document.activeElement
    // Only when focus was lost (moved to <body>), never taking it from elsewhere.
    if (index === null || (active && active !== document.body)) return
    const remaining = cards()
    const target = remaining[Math.min(index, remaining.length - 1)]
    const focusable = target?.querySelector<HTMLElement>('a[href], button:not([disabled])')
    if (focusable) focusable.focus()
    else focusedIndex.current = null
  }, [itemCount, cards])

  return { ref, onFocus }
}
