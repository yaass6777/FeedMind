import { act, renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { errorResponse, jsonResponse, mockApi, storeSession } from '../test/helpers'
import { useLibraryActions } from './useLibraryActions'

describe('useLibraryActions', () => {
  it('sends one bookmark request when triggered twice before it settles', async () => {
    storeSession()
    const { requests } = mockApi({
      'POST /articles/4/bookmark': () =>
        jsonResponse(201, { data: { article_id: 4, bookmarked_at: '2026-12-11T09:00:00Z' } }),
    })
    const onChanged = vi.fn()
    const { result } = renderHook(() => useLibraryActions())

    act(() => {
      result.current.toggleBookmark({ id: 4, is_bookmarked: false }, onChanged)
      result.current.toggleBookmark({ id: 4, is_bookmarked: false }, onChanged)
    })

    await waitFor(() => expect(onChanged).toHaveBeenCalledWith(true))
    expect(onChanged).toHaveBeenCalledTimes(1)
    expect(requests).toHaveLength(1)
    expect(result.current.notice).toEqual({ tone: 'success', text: 'Bookmarked.' })
  })

  it('does not report a change when the request fails', async () => {
    storeSession()
    mockApi({ 'DELETE /articles/4/bookmark': () => errorResponse(500, 'INTERNAL_SERVER_ERROR') })
    const onChanged = vi.fn()
    const { result } = renderHook(() => useLibraryActions())

    act(() => result.current.toggleBookmark({ id: 4, is_bookmarked: true }, onChanged))

    await waitFor(() => expect(result.current.notice?.tone).toBe('error'))
    expect(onChanged).not.toHaveBeenCalled()
    expect(result.current.pending.size).toBe(0)
  })

  it('passes the recorded open times on', async () => {
    storeSession()
    const opened = {
      article_id: 4,
      original_url: 'https://publisher.example/articles/4',
      first_opened_at: '2026-12-09T10:00:00Z',
      last_opened_at: '2026-12-11T12:00:00Z',
    }
    mockApi({ 'POST /articles/4/open': () => jsonResponse(200, { data: opened }) })
    const onRecorded = vi.fn()
    const { result } = renderHook(() => useLibraryActions())

    act(() => result.current.recordOpen({ id: 4 }, onRecorded))

    await waitFor(() => expect(onRecorded).toHaveBeenCalledWith(opened))
  })
})
