import { EmptyState, ErrorState, LoadMoreFooter, LoadingState, NoticeToast } from '../components/PageStates'
import { SourceCard } from '../components/SourceCard'
import { useDocumentTitle } from '../hooks/useDocumentTitle'
import { usePagedList } from '../hooks/usePagedList'
import { useSourceFollow } from '../hooks/useSourceFollow'
import { fetchSources } from '../services/sources'

/** The curated source catalog (`GET /sources`), ordered by name. */
export default function ExploreSourcesPage() {
  const list = usePagedList(fetchSources)
  const follow = useSourceFollow()
  useDocumentTitle('Explore sources')

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-slate-900">Explore sources</h1>
        <p className="mt-1 text-sm text-slate-600">
          Follow sources to see their articles in your feed.
        </p>
      </div>

      <NoticeToast notice={follow.notice} onClose={follow.clearNotice} />

      {list.status === 'loading' ? (
        <LoadingState>Loading sources…</LoadingState>
      ) : list.status === 'error' ? (
        <ErrorState message="Sources could not be loaded." error={list.error} onRetry={list.reload} />
      ) : list.items.length === 0 && !list.hasMore ? (
        <EmptyState title="No sources are available yet.">
          <p className="mt-1 text-sm text-slate-600">Check back later.</p>
        </EmptyState>
      ) : (
        <section aria-label="Sources" className="space-y-4">
          {list.items.map((source) => (
            <SourceCard
              key={source.id}
              source={source}
              following={source.is_followed}
              pending={follow.pending.has(source.id)}
              onToggleFollow={() =>
                follow.toggleFollow(source, source.is_followed, (followed) =>
                  list.updateItem(source.id, { is_followed: followed }),
                )
              }
            />
          ))}
          <LoadMoreFooter
            shown={list.items.length}
            total={list.total}
            noun="sources"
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
