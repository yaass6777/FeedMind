import { Link } from 'react-router'

import type { SourceBase } from '../types/api'
import { formatDate, safeExternalUrl } from '../utils/format'

export interface SourceCardProps {
  source: SourceBase
  following: boolean
  /** A follow/unfollow request for this source is in progress. */
  pending: boolean
  onToggleFollow: () => void
  /** When the user followed it (Following page only). */
  followedAt?: string
  /** False for a followed source that FeedMind has since deactivated. */
  active?: boolean
}

export const followButtonClass = (following: boolean) =>
  `shrink-0 rounded-md px-3 py-1.5 text-sm font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:opacity-60 ${
    following
      ? 'border border-slate-300 bg-white text-slate-700 hover:bg-slate-50'
      : 'bg-indigo-600 text-white hover:bg-indigo-700'
  }`

/** One catalog source: name (linking to its details), category, description, website, follow state. */
export function SourceCard({
  source,
  following,
  pending,
  onToggleFollow,
  followedAt,
  active = true,
}: SourceCardProps) {
  const titleId = `source-${source.id}-title`
  const website = source.website_url ? safeExternalUrl(source.website_url) : null
  const followedOn = followedAt ? formatDate(followedAt) : null

  return (
    <article
      aria-labelledby={titleId}
      className="flex flex-col gap-3 rounded-lg border border-slate-200 bg-white p-4 shadow-sm sm:flex-row sm:items-start sm:justify-between sm:p-5"
    >
      <div className="min-w-0 space-y-2">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="rounded-full bg-slate-100 px-2 py-0.5 text-slate-600">{source.category.name}</span>
          {following ? (
            <span className="rounded-full bg-indigo-50 px-2 py-0.5 font-medium text-indigo-700">Following</span>
          ) : null}
          {!active ? (
            <span className="rounded-full bg-amber-50 px-2 py-0.5 font-medium text-amber-800">
              No longer updated
            </span>
          ) : null}
        </div>
        <h2 id={titleId} className="text-base font-semibold text-slate-900">
          {active ? (
            <Link
              to={`/sources/${source.id}`}
              className="rounded-sm hover:text-indigo-700 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
            >
              {source.name}
            </Link>
          ) : (
            source.name
          )}
        </h2>
        {source.description ? (
          <p className="line-clamp-3 text-sm text-slate-600">{source.description}</p>
        ) : null}
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-500">
          {website ? (
            <a
              href={website}
              target="_blank"
              rel="noopener noreferrer"
              className="rounded-sm text-indigo-700 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
            >
              Website<span className="sr-only"> of {source.name} (opens in a new tab)</span>
            </a>
          ) : null}
          {followedOn ? <span>Following since {followedOn}</span> : null}
        </div>
      </div>

      <div className="flex items-center gap-2 sm:flex-col sm:items-end">
        <button
          type="button"
          onClick={onToggleFollow}
          disabled={pending}
          aria-label={`${following ? 'Unfollow' : 'Follow'} ${source.name}`}
          className={followButtonClass(following)}
        >
          {following ? 'Unfollow' : 'Follow'}
        </button>
        {pending ? (
          <span role="status" className="text-xs text-slate-500">
            Saving…
          </span>
        ) : null}
      </div>
    </article>
  )
}
