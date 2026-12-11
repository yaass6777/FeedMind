// Article interactions on the feed: open tracking, read/unread and feedback.
// Each change is applied to the list only after the backend confirms it, so a
// failed request leaves the previous state in place. One action at a time per
// article: its controls are disabled while a request is pending.

import { useCallback, useEffect, useRef, useState } from 'react'

import { ApiError } from '../services/apiClient'
import {
  markArticleRead,
  markArticleUnread,
  recordArticleOpen,
  removeArticleFeedback,
  setArticleFeedback,
} from '../services/articles'
import type { Article, FeedSort, FeedbackType } from '../types/api'
import { describeError } from '../utils/errorMessages'
import type { UseFeedResult } from './useFeed'

export interface Notice {
  tone: 'success' | 'error'
  text: string
}

const NOTICE_DURATION_MS = 5000

type FeedUpdates = Pick<UseFeedResult, 'updateArticle' | 'removeArticle' | 'shiftBackendList'>

export function useArticleActions(sort: FeedSort, feed: FeedUpdates) {
  const { updateArticle, removeArticle, shiftBackendList } = feed
  const [pending, setPending] = useState<ReadonlySet<number>>(new Set())
  const [notice, setNotice] = useState<Notice | null>(null)

  useEffect(() => {
    if (notice === null) return
    const timer = window.setTimeout(() => setNotice(null), NOTICE_DURATION_MS)
    return () => window.clearTimeout(timer)
  }, [notice])

  // The ref is the guard (checked synchronously, so a double click cannot send
  // two requests); the state mirrors it for rendering.
  const pendingRef = useRef(new Set<number>())

  const run = useCallback(async (articleId: number, action: () => Promise<string>) => {
    if (pendingRef.current.has(articleId)) return
    pendingRef.current.add(articleId)
    setPending(new Set(pendingRef.current))
    try {
      setNotice({ tone: 'success', text: await action() })
    } catch (error) {
      setNotice({ tone: 'error', text: describeError(error) })
    } finally {
      pendingRef.current.delete(articleId)
      setPending(new Set(pendingRef.current))
    }
  }, [])

  const toggleRead = useCallback(
    (article: Article) =>
      run(article.id, async () => {
        if (article.is_read) {
          await markArticleUnread(article.id)
          updateArticle(article.id, { is_read: false })
          return 'Marked as unread.'
        }
        await markArticleRead(article.id)
        updateArticle(article.id, { is_read: true })
        return 'Marked as read.'
      }),
    [run, updateArticle],
  )

  // In the recommended feed the backend leaves disliked articles out, so a
  // dislike (or undoing one) moves the article out of (or back into) its list.
  const recommendedListDelta = useCallback(
    (before: FeedbackType | null, after: FeedbackType | null): number => {
      if (sort !== 'recommended' || (before === 'DISLIKE') === (after === 'DISLIKE')) return 0
      return after === 'DISLIKE' ? -1 : 1
    },
    [sort],
  )

  /** LIKE or DISLIKE; choosing the current one again removes it. */
  const toggleFeedback = useCallback(
    (article: Article, type: 'LIKE' | 'DISLIKE') =>
      run(article.id, async () => {
        const before = article.feedback
        let after: FeedbackType | null
        if (before === type) {
          try {
            await removeArticleFeedback(article.id)
          } catch (error) {
            // Already gone on the backend: the outcome the user asked for.
            if (!(error instanceof ApiError && error.code === 'FEEDBACK_NOT_FOUND')) throw error
          }
          after = null
        } else {
          await setArticleFeedback(article.id, type)
          after = type
        }
        updateArticle(article.id, { feedback: after })
        const delta = recommendedListDelta(before, after)
        if (delta !== 0) shiftBackendList(delta)
        if (after === null) return type === 'LIKE' ? 'Like removed.' : 'Dislike removed.'
        return type === 'LIKE' ? 'Liked.' : 'Disliked.'
      }),
    [run, updateArticle, shiftBackendList, recommendedListDelta],
  )

  const dismiss = useCallback(
    (article: Article) =>
      run(article.id, async () => {
        await setArticleFeedback(article.id, 'DISMISS')
        // A disliked article in the recommended feed already left the backend's list.
        const alreadyOut = sort === 'recommended' && article.feedback === 'DISLIKE'
        removeArticle(article.id, !alreadyOut)
        return 'Article dismissed. It will no longer appear in your feed.'
      }),
    [run, removeArticle, sort],
  )

  /**
   * Record an open in the background. The link itself opens the publisher's page
   * immediately, so a tracking failure never blocks reading.
   */
  const recordOpen = useCallback((article: Article) => {
    recordArticleOpen(article.id).catch(() => {
      setNotice({
        tone: 'error',
        text: 'The article opened, but it could not be added to your reading history.',
      })
    })
  }, [])

  return {
    pending,
    notice,
    clearNotice: () => setNotice(null),
    toggleRead,
    toggleFeedback,
    dismiss,
    recordOpen,
  }
}
