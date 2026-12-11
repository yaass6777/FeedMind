import { useState } from 'react'
import type { FormEvent } from 'react'

import { ErrorState, LoadingState, primaryButton, secondaryButton } from '../components/PageStates'
import { useCategories } from '../hooks/useCategories'
import { useDocumentTitle } from '../hooks/useDocumentTitle'
import { usePreferences } from '../hooks/usePreferences'
import type { Notice } from '../hooks/useSourceFollow'
import { describeError } from '../utils/errorMessages'

function sameSelection(a: ReadonlySet<number>, b: ReadonlySet<number>): boolean {
  return a.size === b.size && [...a].every((id) => b.has(id))
}

/**
 * Category preferences: each category is either selected or not. Saving sends
 * the complete selection (`PUT /users/me/preferences`); the recommendation
 * backend decides how it affects ranking.
 */
export default function PreferencesPage() {
  const categoriesState = useCategories()
  const preferences = usePreferences()
  useDocumentTitle('Category preferences')
  // The user's unsaved edits; null when the selection shown is the saved one.
  const [draft, setDraft] = useState<ReadonlySet<number> | null>(null)
  const [message, setMessage] = useState<Notice | null>(null)

  const selected = draft ?? preferences.savedIds
  const changed = !sameSelection(selected, preferences.savedIds)

  function update(next: ReadonlySet<number>) {
    setDraft(next)
    setMessage(null)
  }

  function toggle(categoryId: number) {
    const next = new Set(selected)
    if (next.has(categoryId)) next.delete(categoryId)
    else next.add(categoryId)
    update(next)
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault()
    if (!changed) return
    const result = await preferences.save([...selected].sort((a, b) => a - b))
    if (result === null) return // a save is already in progress
    if (result.ok) {
      setDraft(null) // show the selection the backend saved
      setMessage({ tone: 'success', text: 'Preferences saved.' })
    } else {
      // The saved selection is unchanged; the edits stay so the user can retry.
      setMessage({ tone: 'error', text: `Your changes were not saved. ${describeError(result.error)}` })
    }
  }

  const loading = categoriesState.status === 'loading' || preferences.status === 'loading'
  const failed = categoriesState.status === 'error' || preferences.status === 'error'

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-slate-900">Category preferences</h1>
        <p className="mt-1 text-sm text-slate-600">
          Choose the topics you are most interested in. Your choices are used to rank your
          Recommended feed. You can select as many as you like, or none.
        </p>
      </div>

      {loading ? (
        <LoadingState>Loading your preferences…</LoadingState>
      ) : failed ? (
        <ErrorState
          message="Your preferences could not be loaded."
          error={categoriesState.status === 'error' ? categoriesState.error : preferences.error}
          onRetry={() => {
            if (categoriesState.status === 'error') categoriesState.reload()
            if (preferences.status === 'error') preferences.reload()
          }}
        />
      ) : categoriesState.categories.length === 0 ? (
        <p className="rounded-lg border border-dashed border-slate-300 bg-white p-8 text-center text-sm text-slate-600">
          No categories are available yet.
        </p>
      ) : (
        <form onSubmit={handleSubmit} className="space-y-5">
          <fieldset disabled={preferences.saving} className="space-y-3">
            <legend className="text-sm font-medium text-slate-900">
              Preferred categories{' '}
              <span className="font-normal text-slate-500">
                ({selected.size} of {categoriesState.categories.length} selected)
              </span>
            </legend>
            <div className="grid gap-3 sm:grid-cols-2">
              {categoriesState.categories.map((category) => {
                const isSelected = selected.has(category.id)
                return (
                  <label
                    key={category.id}
                    className={`flex cursor-pointer items-start gap-3 rounded-lg border bg-white p-4 shadow-sm has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-indigo-600 ${
                      isSelected ? 'border-indigo-400 bg-indigo-50' : 'border-slate-200 hover:border-slate-300'
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={isSelected}
                      onChange={() => toggle(category.id)}
                      className="mt-0.5 size-4 accent-indigo-600"
                    />
                    <span className="min-w-0">
                      <span className="block text-sm font-medium text-slate-900">{category.name}</span>
                      {category.description ? (
                        <span className="mt-0.5 block text-xs text-slate-600">{category.description}</span>
                      ) : null}
                    </span>
                  </label>
                )
              })}
            </div>
          </fieldset>

          <div className="flex flex-wrap items-center gap-3">
            <button type="submit" disabled={!changed || preferences.saving} className={primaryButton}>
              {preferences.saving ? 'Saving…' : 'Save changes'}
            </button>
            <button
              type="button"
              onClick={() => update(preferences.savedIds)}
              disabled={!changed || preferences.saving}
              className={secondaryButton}
            >
              Discard changes
            </button>
            <button
              type="button"
              onClick={() => update(new Set())}
              disabled={selected.size === 0 || preferences.saving}
              className={secondaryButton}
            >
              Clear all
            </button>
            {changed && !preferences.saving ? (
              <span className="text-xs text-slate-500">You have unsaved changes.</span>
            ) : null}
          </div>

          {message ? (
            <p
              role={message.tone === 'error' ? 'alert' : 'status'}
              className={`rounded-md border px-3 py-2 text-sm ${
                message.tone === 'error'
                  ? 'border-red-200 bg-red-50 text-red-800'
                  : 'border-emerald-200 bg-emerald-50 text-emerald-800'
              }`}
            >
              {message.text}
            </p>
          ) : null}
        </form>
      )}
    </div>
  )
}
