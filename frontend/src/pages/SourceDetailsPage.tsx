import { Link, useParams } from 'react-router'

import { EmptyState, ErrorState, LoadingState, NoticeToast, secondaryButton } from '../components/PageStates'
import { followButtonClass } from '../components/SourceCard'
import { useDocumentTitle } from '../hooks/useDocumentTitle'
import { useSource } from '../hooks/useSource'
import { useSourceFollow } from '../hooks/useSourceFollow'
import { ApiError } from '../services/apiClient'
import type { CatalogSource } from '../types/api'
import { safeExternalUrl } from '../utils/format'

/** A route id the backend could accept (a positive integer), else null. */
function parseSourceId(raw: string | undefined): number | null {
  return raw && /^[1-9][0-9]{0,15}$/.test(raw) ? Number(raw) : null
}

function BackLink() {
  return (
    <Link
      to="/sources"
      className="inline-block rounded-sm text-sm font-medium text-indigo-700 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
    >
      ← All sources
    </Link>
  )
}

function SourceNotFound() {
  return (
    <EmptyState title="Source not found.">
      <p className="mt-1 text-sm text-slate-600">
        This source does not exist or is no longer available.
      </p>
      <Link to="/sources" className={`mt-4 inline-block ${secondaryButton}`}>
        Browse all sources
      </Link>
    </EmptyState>
  )
}

export default function SourceDetailsPage() {
  const sourceId = parseSourceId(useParams().sourceId)
  useDocumentTitle(sourceId === null ? 'Source not found' : 'Source details')
  return (
    <div className="space-y-6">
      <BackLink />
      {sourceId === null ? <SourceNotFound /> : <SourceDetails key={sourceId} sourceId={sourceId} />}
    </div>
  )
}

function SourceDetails({ sourceId }: { sourceId: number }) {
  const { status, source, error, reload, setFollowed } = useSource(sourceId)
  const follow = useSourceFollow()
  // The page sets a generic title once; this replaces it with the name when it loads.
  useDocumentTitle(source ? source.name : 'Source details')

  if (status === 'loading') return <LoadingState>Loading source…</LoadingState>
  if (status === 'error' || !source) {
    if (error instanceof ApiError && error.code === 'SOURCE_NOT_FOUND') return <SourceNotFound />
    return <ErrorState message="This source could not be loaded." error={error} onRetry={reload} />
  }

  return (
    <>
      <NoticeToast notice={follow.notice} onClose={follow.clearNotice} />
      <SourceSummary
        source={source}
        pending={follow.pending.has(source.id)}
        onToggleFollow={() => follow.toggleFollow(source, source.is_followed, setFollowed)}
      />
    </>
  )
}

function SourceSummary({
  source,
  pending,
  onToggleFollow,
}: {
  source: CatalogSource
  pending: boolean
  onToggleFollow: () => void
}) {
  const website = source.website_url ? safeExternalUrl(source.website_url) : null
  const feedUrl = safeExternalUrl(source.feed_url)

  return (
    <section
      aria-labelledby="source-name"
      className="space-y-5 rounded-lg border border-slate-200 bg-white p-5 shadow-sm sm:p-6"
    >
      <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0 space-y-2">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="rounded-full bg-slate-100 px-2 py-0.5 text-slate-600">{source.category.name}</span>
            {source.is_followed ? (
              <span className="rounded-full bg-indigo-50 px-2 py-0.5 font-medium text-indigo-700">Following</span>
            ) : null}
          </div>
          <h1 id="source-name" className="text-2xl font-semibold text-slate-900">
            {source.name}
          </h1>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onToggleFollow}
            disabled={pending}
            className={followButtonClass(source.is_followed)}
          >
            {source.is_followed ? 'Unfollow' : 'Follow'}
          </button>
          {pending ? (
            <span role="status" className="text-xs text-slate-500">
              Saving…
            </span>
          ) : null}
        </div>
      </div>

      {source.description ? (
        <p className="text-sm text-slate-700">{source.description}</p>
      ) : (
        <p className="text-sm text-slate-500">No description available.</p>
      )}

      <dl className="grid gap-3 text-sm sm:grid-cols-[8rem_1fr]">
        {website ? (
          <>
            <dt className="font-medium text-slate-500">Website</dt>
            <dd className="min-w-0">
              <ExternalLink href={website} />
            </dd>
          </>
        ) : null}
        <dt className="font-medium text-slate-500">RSS feed</dt>
        <dd className="min-w-0">
          {feedUrl ? <ExternalLink href={feedUrl} /> : <span className="break-all">{source.feed_url}</span>}
        </dd>
      </dl>

      <p className="text-xs text-slate-500">
        {source.is_followed
          ? 'Articles from this source appear in your feed.'
          : 'Follow this source to see its articles in your feed.'}
      </p>
    </section>
  )
}

function ExternalLink({ href }: { href: string }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className="break-all rounded-sm text-indigo-700 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
    >
      {href}
      <span className="sr-only"> (opens in a new tab)</span>
    </a>
  )
}
