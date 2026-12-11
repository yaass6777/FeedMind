import { useCallback, useEffect, useRef, useState } from 'react'

import { fetchCategories } from '../services/articles'
import type { Category } from '../types/api'

export interface UseCategoriesResult {
  status: 'loading' | 'ready' | 'error'
  categories: Category[]
  error: unknown
  reload: () => void
}

/** The category catalog from `GET /categories`. */
export function useCategories(): UseCategoriesResult {
  const [status, setStatus] = useState<UseCategoriesResult['status']>('loading')
  const [categories, setCategories] = useState<Category[]>([])
  const [error, setError] = useState<unknown>(null)
  const generation = useRef(0)

  const load = useCallback(async () => {
    const current = ++generation.current
    setStatus('loading')
    setError(null)
    try {
      const result = await fetchCategories()
      if (current !== generation.current) return
      setCategories(result)
      setStatus('ready')
    } catch (caught) {
      if (current !== generation.current) return
      setError(caught)
      setStatus('error')
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  return { status, categories, error, reload: () => void load() }
}
