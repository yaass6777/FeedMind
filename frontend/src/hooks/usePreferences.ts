import { useCallback, useEffect, useRef, useState } from 'react'

import { fetchPreferences, replacePreferences } from '../services/preferences'

export type SaveResult = { ok: true } | { ok: false; error: unknown }

export interface UsePreferencesResult {
  status: 'loading' | 'ready' | 'error'
  /** Ids of the categories saved on the backend. Changes only after a confirmed save. */
  savedIds: ReadonlySet<number>
  error: unknown
  saving: boolean
  reload: () => void
  /** Replace the whole selection. Resolves to null if a save is already in progress. */
  save: (categoryIds: number[]) => Promise<SaveResult | null>
}

/** The user's selected categories (`GET`/`PUT /users/me/preferences`). */
export function usePreferences(): UsePreferencesResult {
  const [status, setStatus] = useState<UsePreferencesResult['status']>('loading')
  const [savedIds, setSavedIds] = useState<ReadonlySet<number>>(new Set())
  const [error, setError] = useState<unknown>(null)
  const [saving, setSaving] = useState(false)
  const generation = useRef(0)
  // Checked synchronously, so a double click cannot send two saves.
  const savingRef = useRef(false)

  const load = useCallback(async () => {
    const current = ++generation.current
    setStatus('loading')
    setError(null)
    try {
      const categories = await fetchPreferences()
      if (current !== generation.current) return
      setSavedIds(new Set(categories.map((category) => category.id)))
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

  const save = useCallback(async (categoryIds: number[]): Promise<SaveResult | null> => {
    if (savingRef.current) return null
    savingRef.current = true
    setSaving(true)
    try {
      const categories = await replacePreferences(categoryIds)
      setSavedIds(new Set(categories.map((category) => category.id)))
      return { ok: true }
    } catch (caught) {
      return { ok: false, error: caught }
    } finally {
      savingRef.current = false
      setSaving(false)
    }
  }, [])

  return { status, savedIds, error, saving, reload: () => void load(), save }
}
