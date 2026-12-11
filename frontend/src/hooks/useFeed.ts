// Feed list state: the first page for the current mode and category, "load more"
// pages, and local updates after interactions. The backend decides which
// articles appear and in what order; this hook only keeps what it returned.
//
// Pagination uses the backend's limit/offset. `nextOffset` counts how far into
// the backend's list we have read. When an article leaves that list because of
// an interaction (dismissed, or disliked in the recommended feed), everything
// after it moves up by one, so `nextOffset` and `total` move down by one to
// avoid skipping an article. Articles already shown are never shown twice.

import { useCallback, useEffect, useRef, useState } from 'react'

import { fetchFeed } from '../services/articles'
import type { Article, FeedSort } from '../types/api'

export interface FeedState {
  status: 'loading' | 'ready' | 'error'
  items: Article[]
  /** Matching articles on the backend, from the latest page response. */
  total: number
  /** Offset of the next page in the backend's list. */
  nextOffset: number
  error: unknown
  loadingMore: boolean
  loadMoreError: unknown
}

const LOADING: FeedState = {
  status: 'loading',
  items: [],
  total: 0,
  nextOffset: 0,
  error: null,
  loadingMore: false,
  loadMoreError: null,
}

export interface UseFeedResult extends FeedState {
  hasMore: boolean
  reload: () => void
  loadMore: () => void
  updateArticle: (id: number, changes: Partial<Article>) => void
  /** Remove an article from the list; `leftBackendList` adjusts pagination. */
  removeArticle: (id: number, leftBackendList: boolean) => void
  /** An article left (-1) or re-entered (+1) the backend's list but stays displayed. */
  shiftBackendList: (delta: number) => void
}

export function useFeed(sort: FeedSort, categoryId: number | null): UseFeedResult {
  const [state, setState] = useState<FeedState>(LOADING)
  // Bumped for every new first-page load: older responses are then ignored.
  const generation = useRef(0)
  const loadingMore = useRef(false)
  const nextOffset = useRef(0)

  const reload = useCallback(async () => {
    const current = ++generation.current
    loadingMore.current = false
    setState(LOADING)
    try {
      const page = await fetchFeed({ sort, categoryId, offset: 0 })
      if (current !== generation.current) return
      nextOffset.current = page.items.length
      setState({
        ...LOADING,
        status: 'ready',
        items: page.items,
        total: page.total,
        nextOffset: page.items.length,
      })
    } catch (error) {
      if (current !== generation.current) return
      setState({ ...LOADING, status: 'error', error })
    }
  }, [sort, categoryId])

  useEffect(() => {
    void reload()
  }, [reload])

  const loadMore = useCallback(async () => {
    if (loadingMore.current) return
    loadingMore.current = true
    const current = generation.current
    const offset = nextOffset.current
    setState((s) => ({ ...s, loadingMore: true, loadMoreError: null }))
    try {
      const page = await fetchFeed({ sort, categoryId, offset })
      if (current !== generation.current) return
      nextOffset.current += page.items.length
      setState((s) => {
        const shown = new Set(s.items.map((article) => article.id))
        return {
          ...s,
          items: [...s.items, ...page.items.filter((article) => !shown.has(article.id))],
          total: page.total,
          nextOffset: nextOffset.current,
          loadingMore: false,
        }
      })
    } catch (error) {
      if (current !== generation.current) return
      setState((s) => ({ ...s, loadingMore: false, loadMoreError: error }))
    } finally {
      if (current === generation.current) loadingMore.current = false
    }
  }, [sort, categoryId])

  const shiftBackendList = useCallback((delta: number) => {
    nextOffset.current = Math.max(nextOffset.current + delta, 0)
    setState((s) => ({
      ...s,
      total: Math.max(s.total + delta, 0),
      nextOffset: nextOffset.current,
    }))
  }, [])

  const updateArticle = useCallback((id: number, changes: Partial<Article>) => {
    setState((s) => ({
      ...s,
      items: s.items.map((article) => (article.id === id ? { ...article, ...changes } : article)),
    }))
  }, [])

  const removeArticle = useCallback(
    (id: number, leftBackendList: boolean) => {
      setState((s) => ({ ...s, items: s.items.filter((article) => article.id !== id) }))
      if (leftBackendList) shiftBackendList(-1)
    },
    [shiftBackendList],
  )

  return {
    ...state,
    hasMore: state.status === 'ready' && state.nextOffset < state.total,
    reload: () => void reload(),
    loadMore: () => void loadMore(),
    updateArticle,
    removeArticle,
    shiftBackendList,
  }
}
