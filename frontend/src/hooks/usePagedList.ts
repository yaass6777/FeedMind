// A backend-paginated list (limit/offset) with "load more", used for the source
// catalog and the followed sources. Items keep the backend's order; an item
// already shown is never shown twice.
//
// `nextOffset` counts how far into the backend's list we have read. When an item
// leaves that list (an unfollowed source leaves the followed list), everything
// after it moves up by one, so `removeItem` also moves `nextOffset` and `total`
// down by one to avoid skipping an item.

import { useCallback, useEffect, useRef, useState } from 'react'

import type { Page } from '../types/api'

interface PagedListState<T> {
  status: 'loading' | 'ready' | 'error'
  items: T[]
  total: number
  nextOffset: number
  error: unknown
  loadingMore: boolean
  loadMoreError: unknown
}

export interface UsePagedListResult<T> extends PagedListState<T> {
  hasMore: boolean
  reload: () => void
  loadMore: () => void
  updateItem: (id: number, changes: Partial<T>) => void
  /** Remove an item that has left the backend's list. */
  removeItem: (id: number) => void
}

/** `fetchPage` must be stable (e.g. a module-level function). */
export function usePagedList<T extends { id: number }>(
  fetchPage: (offset: number) => Promise<Page<T>>,
): UsePagedListResult<T> {
  const [state, setState] = useState<PagedListState<T>>(() => initialState<T>())
  // Bumped for every first-page load: older responses are then ignored.
  const generation = useRef(0)
  const loadingMore = useRef(false)
  const nextOffset = useRef(0)

  const reload = useCallback(async () => {
    const current = ++generation.current
    loadingMore.current = false
    setState(initialState<T>())
    try {
      const page = await fetchPage(0)
      if (current !== generation.current) return
      nextOffset.current = page.items.length
      setState({
        ...initialState<T>(),
        status: 'ready',
        items: page.items,
        total: page.total,
        nextOffset: page.items.length,
      })
    } catch (error) {
      if (current !== generation.current) return
      setState({ ...initialState<T>(), status: 'error', error })
    }
  }, [fetchPage])

  useEffect(() => {
    void reload()
  }, [reload])

  const loadMore = useCallback(async () => {
    if (loadingMore.current) return
    loadingMore.current = true
    const current = generation.current
    setState((s) => ({ ...s, loadingMore: true, loadMoreError: null }))
    try {
      const page = await fetchPage(nextOffset.current)
      if (current !== generation.current) return
      nextOffset.current += page.items.length
      setState((s) => {
        const shown = new Set(s.items.map((item) => item.id))
        return {
          ...s,
          items: [...s.items, ...page.items.filter((item) => !shown.has(item.id))],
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
  }, [fetchPage])

  const updateItem = useCallback((id: number, changes: Partial<T>) => {
    setState((s) => ({
      ...s,
      items: s.items.map((item) => (item.id === id ? { ...item, ...changes } : item)),
    }))
  }, [])

  const removeItem = useCallback((id: number) => {
    nextOffset.current = Math.max(nextOffset.current - 1, 0)
    setState((s) => ({
      ...s,
      items: s.items.filter((item) => item.id !== id),
      total: Math.max(s.total - 1, 0),
      nextOffset: nextOffset.current,
    }))
  }, [])

  return {
    ...state,
    hasMore: state.status === 'ready' && state.nextOffset < state.total,
    reload: () => void reload(),
    loadMore: () => void loadMore(),
    updateItem,
    removeItem,
  }
}

function initialState<T>(): PagedListState<T> {
  return {
    status: 'loading',
    items: [],
    total: 0,
    nextOffset: 0,
    error: null,
    loadingMore: false,
    loadMoreError: null,
  }
}
