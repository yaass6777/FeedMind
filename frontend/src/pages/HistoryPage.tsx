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
import { usePagedList } from '../hooks/usePagedList'
import { fetchHistory } from '../services/library'
import type { HistoryArticle } from '../types/api'
import { formatDateTime } from '../utils/format'

function OpenTimes({ article }: { article: HistoryArticle }) {
  const last = (
    <time dateTime={article.last_opened_at}>{formatDateTime(article.last_opened_at)}</time>
  )
  if (article.first_opened_at === article.last_opened_at) return <>Opened {last}</>
  return (
    <>
      Last opened {last} · First opened{' '}
      <time dateTime={article.first_opened_at}>{formatDateTime(article.first_opened_at)}</time>
    </>
  )
}

/**
 * Articles the user has opened (`GET /users/me/history`), most recently opened
 * first. This is a record of opens: it does not change whether an article is read.
 */
export default function HistoryPage() {
  const list = usePagedList(fetchHistory)
  const library = useLibraryActions()
  useDocumentTitle('Reading history')

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-slate-900">Reading history</h1>
        <p className="mt-1 text-sm text-slate-600">Articles you have opened, most recent first.</p>
      </div>

      <NoticeToast notice={library.notice} onClose={library.clearNotice} />

      {list.status === 'loading' ? (
        <LoadingState>Loading your reading history…</LoadingState>
      ) : list.status === 'error' ? (
        <ErrorState
          message="Your reading history could not be loaded."
          error={list.error}
          onRetry={list.reload}
        />
      ) : list.items.length === 0 && !list.hasMore ? (
        <EmptyState title="No reading history yet.">
          <p className="mt-1 text-sm text-slate-600">Articles you open from FeedMind appear here.</p>
          <Link to="/" className={`mt-4 inline-block ${secondaryButton}`}>
            Go to your feed
          </Link>
        </EmptyState>
      ) : (
        <section aria-label="Opened articles" className="space-y-4">
          {list.items.map((article) => (
            <ArticleCard
              key={article.id}
              article={article}
              pending={false}
              onOpen={(target) =>
                // Opening again moves "last opened"; the backend returns both times.
                library.recordOpen(target, (opened) =>
                  list.updateItem(target.id, {
                    first_opened_at: opened.first_opened_at,
                    last_opened_at: opened.last_opened_at,
                  }),
                )
              }
              footnote={<OpenTimes article={article} />}
            />
          ))}
          <LoadMoreFooter
            shown={list.items.length}
            total={list.total}
            noun="articles"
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
