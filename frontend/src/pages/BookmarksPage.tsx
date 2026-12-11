import { Link } from 'react-router'

import { ArticleCard } from '../components/ArticleCard'
import {
  EmptyState,
  ErrorState,
  LoadMoreFooter,
  LoadingState,
  NoticeToast,
  secondaryButton,
} from '../components/PageStates'
import { useDocumentTitle } from '../hooks/useDocumentTitle'
import { useLibraryActions } from '../hooks/useLibraryActions'
import { useListFocus } from '../hooks/useListFocus'
import { usePagedList } from '../hooks/usePagedList'
import { fetchBookmarks } from '../services/library'
import { formatDateTime } from '../utils/format'

/** The user's bookmarks (`GET /users/me/bookmarks`), most recently bookmarked first. */
export default function BookmarksPage() {
  const list = usePagedList(fetchBookmarks)
  const library = useLibraryActions()
  const listFocus = useListFocus<HTMLElement>(list.items.length)
  useDocumentTitle('Bookmarks')

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-slate-900">Bookmarks</h1>
        <p className="mt-1 text-sm text-slate-600">Articles you saved to read later.</p>
      </div>

      <NoticeToast notice={library.notice} onClose={library.clearNotice} />

      {list.status === 'loading' ? (
        <LoadingState>Loading bookmarks…</LoadingState>
      ) : list.status === 'error' ? (
        <ErrorState message="Your bookmarks could not be loaded." error={list.error} onRetry={list.reload} />
      ) : list.items.length === 0 && !list.hasMore ? (
        <EmptyState title="No bookmarks yet.">
          <p className="mt-1 text-sm text-slate-600">
            Use “Bookmark” on an article in your feed to save it here.
          </p>
          <Link to="/" className={`mt-4 inline-block ${secondaryButton}`}>
            Go to your feed
          </Link>
        </EmptyState>
      ) : (
        <section
          aria-label="Bookmarked articles"
          className="space-y-4"
          ref={listFocus.ref}
          onFocus={listFocus.onFocus}
        >
          {list.items.map((article) => (
            <ArticleCard
              key={article.id}
              article={article}
              pending={library.pending.has(article.id)}
              onOpen={(target) => library.recordOpen(target)}
              onToggleBookmark={(target) =>
                // Removed from this list once the backend confirms; the article itself is kept.
                library.toggleBookmark(target, () => list.removeItem(target.id))
              }
              footnote={
                <>
                  Bookmarked <time dateTime={article.bookmarked_at}>{formatDateTime(article.bookmarked_at)}</time>
                </>
              }
            />
          ))}
          <LoadMoreFooter
            shown={list.items.length}
            total={list.total}
            noun="bookmarks"
            hasMore={list.hasMore}
            loadingMore={list.loadingMore}
            loadMoreError={list.loadMoreError}
            onLoadMore={list.loadMore}
          />
        </section>
      )}
    </div>
  )
}
