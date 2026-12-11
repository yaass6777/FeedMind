import { Link } from 'react-router'

import {
  EmptyState,
  ErrorState,
  LoadMoreFooter,
  LoadingState,
  NoticeToast,
  primaryButton,
} from '../components/PageStates'
import { SourceCard } from '../components/SourceCard'
import { useDocumentTitle } from '../hooks/useDocumentTitle'
import { useListFocus } from '../hooks/useListFocus'
import { usePagedList } from '../hooks/usePagedList'
import { useSourceFollow } from '../hooks/useSourceFollow'
import { fetchFollowedSources } from '../services/sources'

/** The sources the user follows (`GET /users/me/sources`), most recently followed first. */
export default function FollowingPage() {
  const list = usePagedList(fetchFollowedSources)
  const follow = useSourceFollow()
  const listFocus = useListFocus<HTMLElement>(list.items.length)
  useDocumentTitle('Following')

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-slate-900">Following</h1>
        <p className="mt-1 text-sm text-slate-600">Your feed is built from these sources.</p>
      </div>

      <NoticeToast notice={follow.notice} onClose={follow.clearNotice} />

      {list.status === 'loading' ? (
        <LoadingState>Loading the sources you follow…</LoadingState>
      ) : list.status === 'error' ? (
        <ErrorState
          message="The sources you follow could not be loaded."
          error={list.error}
          onRetry={list.reload}
        />
      ) : list.items.length === 0 && !list.hasMore ? (
        <EmptyState title="You don’t follow any sources yet.">
          <p className="mt-1 text-sm text-slate-600">
            Follow a few sources to start building your feed.
          </p>
          <Link to="/sources" className={`mt-4 inline-block ${primaryButton}`}>
            Explore sources
          </Link>
        </EmptyState>
      ) : (
        <section
          aria-label="Followed sources"
          className="space-y-4"
          ref={listFocus.ref}
          onFocus={listFocus.onFocus}
        >
          {list.items.map((source) => (
            <SourceCard
              key={source.id}
              source={source}
              following
              followedAt={source.followed_at}
              active={source.is_active}
              pending={follow.pending.has(source.id)}
              onToggleFollow={() =>
                // Unfollowed sources leave this list once the backend confirms.
                follow.toggleFollow(source, true, () => list.removeItem(source.id))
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
