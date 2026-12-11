// Bookmarking and open tracking, used by the feed (bookmark button) and by the
// Bookmarks and History pages. A bookmark change is shown only after the backend
// confirms it; one request at a time per article; a short notice reports the
// outcome. Opening is recorded in the background so reading is never blocked.

import { useCallback, useEffect, useRef, useState } from 'react'

import { ApiError } from '../services/apiClient'
import { recordArticleOpen } from '../services/articles'
import { addBookmark, removeBookmark } from '../services/library'
import type { Article, OpenedArticle } from '../types/api'
import { describeError } from '../utils/errorMessages'
import type { Notice } from './useSourceFollow'

const NOTICE_DURATION_MS = 5000

function hasCode(error: unknown, code: string): boolean {
  return error instanceof ApiError && error.code === code
}

export interface UseLibraryActionsResult {
  /** Ids of articles with a bookmark request in progress. */
  pending: ReadonlySet<number>
  notice: Notice | null
  clearNotice: () => void
  /** Add or remove the bookmark; `onChanged` gets the new state once the backend confirms. */
  toggleBookmark: (article: Pick<Article, 'id' | 'is_bookmarked'>, onChanged: (bookmarked: boolean) => void) => void
  /** Record an open in the background; `onRecorded` gets the backend's open times. */
  recordOpen: (article: Pick<Article, 'id'>, onRecorded?: (opened: OpenedArticle) => void) => void
}

export function useLibraryActions(): UseLibraryActionsResult {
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

  const toggleBookmark = useCallback<UseLibraryActionsResult['toggleBookmark']>((article, onChanged) => {
    if (pendingRef.current.has(article.id)) return
    pendingRef.current.add(article.id)
    setPending(new Set(pendingRef.current))

    const bookmarked = article.is_bookmarked
    const request = bookmarked
      ? removeBookmark(article.id).catch((error: unknown) => {
          // Already gone on the backend: the outcome the user asked for.
          if (!hasCode(error, 'NOT_BOOKMARKED')) throw error
        })
      : addBookmark(article.id).then(
          () => undefined,
          (error: unknown) => {
            // Already bookmarked (e.g. from another tab): the outcome the user asked for.
            if (!hasCode(error, 'ALREADY_BOOKMARKED')) throw error
          },
        )

    request
      .then(() => {
        onChanged(!bookmarked)
        setNotice({ tone: 'success', text: bookmarked ? 'Bookmark removed.' : 'Bookmarked.' })
      })
      .catch((error: unknown) => setNotice({ tone: 'error', text: describeError(error) }))
      .finally(() => {
        pendingRef.current.delete(article.id)
        setPending(new Set(pendingRef.current))
      })
  }, [])

  const recordOpen = useCallback<UseLibraryActionsResult['recordOpen']>((article, onRecorded) => {
    recordArticleOpen(article.id).then(
      (opened) => onRecorded?.(opened),
      () =>
        setNotice({
          tone: 'error',
          text: 'The article opened, but it could not be added to your reading history.',
        }),
    )
  }, [])

  return { pending, notice, clearNotice: () => setNotice(null), toggleBookmark, recordOpen }
}
