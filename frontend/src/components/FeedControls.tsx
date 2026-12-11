import type { UseCategoriesResult } from '../hooks/useCategories'
import type { FeedSort } from '../types/api'

const chipBase =
  'rounded-full border px-3 py-1 text-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600'
const chipOn = 'border-indigo-600 bg-indigo-600 text-white'
const chipOff = 'border-slate-300 bg-white text-slate-700 hover:bg-slate-50'

const MODES: { sort: FeedSort; label: string }[] = [
  { sort: 'recommended', label: 'Recommended' },
  { sort: 'latest', label: 'Latest' },
]

/** Recommended / Latest switch. */
export function FeedModeSwitch({
  sort,
  onChange,
}: {
  sort: FeedSort
  onChange: (sort: FeedSort) => void
}) {
  return (
    <div role="group" aria-label="Feed order" className="inline-flex rounded-lg border border-slate-300 bg-white p-1">
      {MODES.map((mode) => (
        <button
          key={mode.sort}
          type="button"
          aria-pressed={sort === mode.sort}
          onClick={() => onChange(mode.sort)}
          className={`rounded-md px-4 py-1.5 text-sm font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 ${
            sort === mode.sort ? 'bg-indigo-600 text-white' : 'text-slate-700 hover:bg-slate-100'
          }`}
        >
          {mode.label}
        </button>
      ))}
    </div>
  )
}

/** "All" plus the categories from the API; shows its own loading and error states. */
export function CategoryFilter({
  categoriesState,
  categoryId,
  onChange,
}: {
  categoriesState: UseCategoriesResult
  categoryId: number | null
  onChange: (categoryId: number | null) => void
}) {
  const { status, categories, reload } = categoriesState

  if (status === 'loading') {
    return (
      <p role="status" className="text-sm text-slate-500">
        Loading categories…
      </p>
    )
  }
  if (status === 'error') {
    return (
      <div role="alert" className="flex flex-wrap items-center gap-2 text-sm text-red-800">
        <span>Categories could not be loaded.</span>
        <button
          type="button"
          onClick={reload}
          className="font-medium text-indigo-700 underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-indigo-600"
        >
          Retry
        </button>
      </div>
    )
  }

  return (
    <div role="group" aria-label="Filter by category" className="flex flex-wrap gap-2">
      <button
        type="button"
        aria-pressed={categoryId === null}
        onClick={() => onChange(null)}
        className={`${chipBase} ${categoryId === null ? chipOn : chipOff}`}
      >
        All
      </button>
      {categories.map((category) => (
        <button
          key={category.id}
          type="button"
          aria-pressed={categoryId === category.id}
          onClick={() => onChange(category.id)}
          className={`${chipBase} ${categoryId === category.id ? chipOn : chipOff}`}
        >
          {category.name}
        </button>
      ))}
    </div>
  )
}
