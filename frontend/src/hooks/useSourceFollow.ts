// Follow / unfollow, shared by the Explore, source details and Following pages.
// The displayed state changes only after the backend confirms; one request at a
// time per source (its button is disabled while pending); a short notice reports
// the outcome.

import { useCallback, useEffect, useRef, useState } from 'react'

import { ApiError } from '../services/apiClient'
import { followSource, unfollowSource } from '../services/sources'
import { describeError } from '../utils/errorMessages'

export interface Notice {
  tone: 'success' | 'error'
  text: string
}

const NOTICE_DURATION_MS = 5000

export interface UseSourceFollowResult {
  /** Ids of sources with a follow/unfollow request in progress. */
  pending: ReadonlySet<number>
  notice: Notice | null
  clearNotice: () => void
  /**
   * Follow the source if `following` is false, else unfollow it. `onChanged`
   * receives the new state once the backend has confirmed it.
   */
  toggleFollow: (
    source: { id: number; name: string },
    following: boolean,
    onChanged: (followed: boolean) => void,
  ) => void
}

function hasCode(error: unknown, code: string): boolean {
  return error instanceof ApiError && error.code === code
}

export function useSourceFollow(): UseSourceFollowResult {
  const [pending, setPending] = useState<ReadonlySet<number>>(new Set())
  const [notice, setNotice] = useState<Notice | null>(null)
  // The ref is the guard (checked synchronously, so a double click cannot send
  // two requests); the state mirrors it for rendering.
  const pendingRef = useRef(new Set<number>())

  useEffect(() => {
    if (notice === null) return
    const timer = window.setTimeout(() => setNotice(null), NOTICE_DURATION_MS)
    return () => window.clearTimeout(timer)
  }, [notice])

  const toggleFollow = useCallback<UseSourceFollowResult['toggleFollow']>(
    (source, following, onChanged) => {
      if (pendingRef.current.has(source.id)) return
      pendingRef.current.add(source.id)
      setPending(new Set(pendingRef.current))

      const request = following
        ? unfollowSource(source.id).catch((error: unknown) => {
            // Not followed on the backend any more: the outcome the user asked for.
            if (!hasCode(error, 'NOT_FOLLOWING')) throw error
          })
        : followSource(source.id).then(
            () => undefined,
            (error: unknown) => {
              // Already followed (e.g. from another tab): the outcome the user asked for.
              if (!hasCode(error, 'ALREADY_FOLLOWING')) throw error
            },
          )

      request
        .then(() => {
          onChanged(!following)
          setNotice({
            tone: 'success',
            text: following
              ? `Unfollowed ${source.name}.`
              : `Following ${source.name}. Its articles will appear in your feed.`,
          })
        })
        .catch((error: unknown) => setNotice({ tone: 'error', text: describeError(error) }))
        .finally(() => {
          pendingRef.current.delete(source.id)
          setPending(new Set(pendingRef.current))
        })
    },
    [],
  )

  return { pending, notice, clearNotice: () => setNotice(null), toggleFollow }
}
