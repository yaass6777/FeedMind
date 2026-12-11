import { act, renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { jsonResponse, makeFollowedSource, mockApi, storeSession } from '../test/helpers'
import { useSourceFollow } from './useSourceFollow'

describe('useSourceFollow', () => {
  it('sends one request when a follow is triggered twice before it settles', async () => {
    storeSession()
    const { requests } = mockApi({
      'POST /users/me/sources/4': () => jsonResponse(201, { data: makeFollowedSource(4) }),
    })
    const onChanged = vi.fn()
    const { result } = renderHook(() => useSourceFollow())

    act(() => {
      result.current.toggleFollow({ id: 4, name: 'Source 4' }, false, onChanged)
      result.current.toggleFollow({ id: 4, name: 'Source 4' }, false, onChanged)
    })

    await waitFor(() => expect(onChanged).toHaveBeenCalledWith(true))
    expect(onChanged).toHaveBeenCalledTimes(1)
    expect(requests.filter((r) => r.method === 'POST')).toHaveLength(1)
    expect(result.current.pending.size).toBe(0)
  })
})
