import { useEffect } from 'react'
import { Link, useSearchParams } from 'react-router'

import { ArticleCard } from '../components/ArticleCard'
import { CategoryFilter, FeedModeSwitch } from '../components/FeedControls'
import { useArticleActions } from '../hooks/useArticleActions'
import { useCategories } from '../hooks/useCategories'
import { useDocumentTitle } from '../hooks/useDocumentTitle'
import { useFeed } from '../hooks/useFeed'
import { useLibraryActions } from '../hooks/useLibraryActions'
import { useListFocus } from '../hooks/useListFocus'
import type { FeedSort } from '../types/api'
import { describeError } from '../utils/errorMessages'

const buttonClass =
  'rounded-md px-4 py-2 text-sm font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed'
const primaryButton = `${buttonClass} bg-indigo-600 text-white hover:bg-indigo-700 disabled:bg-indigo-400`
const secondaryButton = `${buttonClass} border border-slate-300 bg-white text-slate-700 hover:bg-slate-50 disabled:opacity-60`

/** The feed mode and category live in the URL (`?sort=latest&category=3`). */
function readFilters(params: URLSearchParams): { sort: FeedSort; categoryId: number | null } {
  const sort: FeedSort = params.get('sort') === 'latest' ? 'latest' : 'recommended'
  const rawCategory = params.get('category')
  const categoryId = rawCategory && /^[1-9][0-9]{0,15}$/.test(rawCategory) ? Number(rawCategory) : null
  return { sort, categoryId }
}

export default function FeedPage() {
  const [params, setParams] = useSearchParams()
  const { sort, categoryId } = readFilters(params)
  const categoriesState = useCategories()
  const feed = useFeed(sort, categoryId)
  const actions = useArticleActions(sort, feed)
  const library = useLibraryActions()
  const listFocus = useListFocus<HTMLElement>(feed.items.length)
  useDocumentTitle('Your feed')

  // One notice at a time: a new one from either hook replaces the other's
  // (the effects react to new notices only, so the clear functions are not deps).
  const { clearNotice: clearActionNotice } = actions
  const { clearNotice: clearLibraryNotice } = library
  useEffect(() => {
    if (library.notice) clearActionNotice()
  }, [library.notice])
  useEffect(() => {
    if (actions.notice) clearLibraryNotice()
  }, [actions.notice])
  const notice = library.notice ?? actions.notice
  const clearNotice = () => {
    clearActionNotice()
    clearLibraryNotice()
  }

  function setFilters(next: { sort: FeedSort; categoryId: number | null }) {
    const search = new URLSearchParams()
    if (next.sort === 'latest') search.set('sort', 'latest')
    if (next.categoryId !== null) search.set('category', String(next.categoryId))
    setParams(search)
  }

  const categoryName =
    categoryId === null
      ? null
      : (categoriesState.categories.find((category) => category.id === categoryId)?.name ??
        'this category')

  return (
    <div className="space-y-6">
      <div className="space-y-4">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h1 className="text-2xl font-semibold text-slate-900">Your feed</h1>
            <p className="mt-1 text-sm text-slate-600">
              {sort === 'recommended'
                ? 'Ranked for you from the sources you follow.'
                : 'Newest articles from the sources you follow.'}
            </p>
          </div>
          <FeedModeSwitch sort={sort} onChange={(next) => setFilters({ sort: next, categoryId })} />
        </div>
        <CategoryFilter
          categoriesState={categoriesState}
          categoryId={categoryId}
          onChange={(next) => setFilters({ sort, categoryId: next })}
        />
      </div>

      {notice ? (
        // Fixed, so it never shifts the cards under the pointer.
        <div
          role={notice.tone === 'error' ? 'alert' : 'status'}
          className={`fixed inset-x-4 bottom-4 z-20 flex items-start justify-between gap-3 rounded-md border px-3 py-2 text-sm shadow-lg sm:left-auto sm:w-96 ${
            notice.tone === 'error'
              ? 'border-red-200 bg-red-50 text-red-800'
              : 'border-emerald-200 bg-emerald-50 text-emerald-800'
          }`}
        >
          <span>{notice.text}</span>
          <button
            type="button"
            onClick={clearNotice}
            className="shrink-0 font-medium underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-indigo-600"
          >
            Close
          </button>
        </div>
      ) : null}

      {feed.status === 'loading' ? (
        <p role="status" className="py-10 text-center text-sm text-slate-600">
          Loading articles…
        </p>
      ) : feed.status === 'error' ? (
        <div role="alert" className="rounded-lg border border-red-200 bg-white p-6 text-center">
          <p className="text-sm text-red-800">
            Your feed could not be loaded. {describeError(feed.error)}
          </p>
          <button type="button" onClick={feed.reload} className={`mt-4 ${primaryButton}`}>
            Try again
          </button>
        </div>
      ) : feed.items.length === 0 && !feed.hasMore ? (
        <div className="rounded-lg border border-dashed border-slate-300 bg-white p-8 text-center">
          {categoryName ? (
            <>
              <p className="font-medium text-slate-900">No articles in {categoryName} yet.</p>
              <p className="mt-1 text-sm text-slate-600">
                None of the sources you follow have articles in this category right now.
              </p>
              <button
                type="button"
                onClick={() => setFilters({ sort, categoryId: null })}
                className={`mt-4 ${secondaryButton}`}
              >
                Show all categories
              </button>
            </>
          ) : (
            <>
              <p className="font-medium text-slate-900">
                {sort === 'recommended'
                  ? 'No recommendations yet.'
                  : 'No articles yet.'}
              </p>
              <p className="mt-1 text-sm text-slate-600">
                Articles from the sources you follow appear here once they have been collected.
              </p>
              <Link to="/sources" className={`mt-4 inline-block ${secondaryButton}`}>
                Explore sources
              </Link>
            </>
          )}
        </div>
      ) : (
        <section aria-label="Articles" className="space-y-4" ref={listFocus.ref} onFocus={listFocus.onFocus}>
          {feed.items.map((article) => (
            <ArticleCard
              key={article.id}
              article={article}
              pending={actions.pending.has(article.id) || library.pending.has(article.id)}
              onOpen={actions.recordOpen}
              onToggleRead={actions.toggleRead}
              onToggleFeedback={actions.toggleFeedback}
              onDismiss={actions.dismiss}
              onToggleBookmark={(target) =>
                library.toggleBookmark(target, (bookmarked) =>
                  feed.updateArticle(target.id, { is_bookmarked: bookmarked }),
                )
              }
            />
          ))}

          <div className="flex flex-col items-center gap-3 pt-2">
            <p className="text-xs text-slate-500">
              Showing {feed.items.length} of {Math.max(feed.total, feed.items.length)} articles
            </p>
            {feed.loadMoreError ? (
              <p role="alert" className="text-sm text-red-800">
                More articles could not be loaded. {describeError(feed.loadMoreError)}
              </p>
            ) : null}
            {feed.hasMore ? (
              <button
                type="button"
                onClick={feed.loadMore}
                disabled={feed.loadingMore}
                className={secondaryButton}
              >
                {feed.loadingMore ? 'Loading…' : feed.loadMoreError ? 'Try again' : 'Load more'}
              </button>
            ) : null}
          </div>
        </section>
      )}
    </div>
  )
}
