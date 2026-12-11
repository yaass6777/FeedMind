import { useCallback, useEffect, useRef, useState } from 'react'

import { fetchSource } from '../services/sources'
import type { CatalogSource } from '../types/api'

export interface UseSourceResult {
  status: 'loading' | 'ready' | 'error'
  source: CatalogSource | null
  error: unknown
  reload: () => void
  setFollowed: (followed: boolean) => void
}

/** One catalog source (`GET /sources/{id}`) with the user's follow state. */
export function useSource(sourceId: number): UseSourceResult {
  const [status, setStatus] = useState<UseSourceResult['status']>('loading')
  const [source, setSource] = useState<CatalogSource | null>(null)
  const [error, setError] = useState<unknown>(null)
  const generation = useRef(0)

  const load = useCallback(async () => {
    const current = ++generation.current
    setStatus('loading')
    setError(null)
    try {
      const result = await fetchSource(sourceId)
      if (current !== generation.current) return
      setSource(result)
      setStatus('ready')
    } catch (caught) {
      if (current !== generation.current) return
      setSource(null)
      setError(caught)
      setStatus('error')
    }
  }, [sourceId])

  useEffect(() => {
    void load()
  }, [load])

  const setFollowed = useCallback((followed: boolean) => {
    setSource((s) => (s ? { ...s, is_followed: followed } : s))
  }, [])

  return { status, source, error, reload: () => void load(), setFollowed }
}
