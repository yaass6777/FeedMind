import type { ReactNode } from 'react'

import type { Article } from '../types/api'
import { formatDate, safeExternalUrl } from '../utils/format'

export interface ArticleCardProps {
  article: Article
  /** An interaction for this article is in progress: its controls are disabled. */
  pending: boolean
  onOpen: (article: Article) => void
  // Each action's button is shown only when its handler is given.
  onToggleRead?: (article: Article) => void
  onToggleFeedback?: (article: Article, type: 'LIKE' | 'DISLIKE') => void
  onDismiss?: (article: Article) => void
  onToggleBookmark?: (article: Article) => void
  /** Extra line under the metadata, e.g. when it was bookmarked or opened. */
  footnote?: ReactNode
}

const actionClass =
  'rounded-md border px-2.5 py-1 text-xs font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:opacity-50'
const idleClass = 'border-slate-300 bg-white text-slate-700 hover:bg-slate-50'

function ActionButton({
  pressed,
  activeClass,
  ...props
}: {
  pressed?: boolean
  activeClass?: string
  disabled: boolean
  onClick: () => void
  children: ReactNode
}) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      className={`${actionClass} ${pressed && activeClass ? activeClass : idleClass}`}
      {...props}
    />
  )
}

/** One feed article: metadata, a link to the publisher, read state and feedback. */
export function ArticleCard({
  article,
  pending,
  onOpen,
  onToggleRead,
  onToggleFeedback,
  onDismiss,
  onToggleBookmark,
  footnote,
}: ArticleCardProps) {
  const url = safeExternalUrl(article.original_url)
  const published = article.published_at ? formatDate(article.published_at) : null
  const sourceNames = article.sources.map((source) => source.name).join(', ')
  const titleId = `article-${article.id}-title`
  const hasActions = Boolean(onToggleRead || onToggleFeedback || onDismiss || onToggleBookmark)

  return (
    <article
      aria-labelledby={titleId}
      className={`rounded-lg border bg-white p-4 shadow-sm sm:p-5 ${
        article.is_read ? 'border-slate-200' : 'border-slate-300'
      }`}
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-500">
        {sourceNames ? <span className="font-medium text-slate-700">{sourceNames}</span> : null}
        {published && article.published_at ? (
          <time dateTime={article.published_at}>{published}</time>
        ) : null}
        {article.categories.map((category) => (
          <span
            key={category.id}
            className="rounded-full bg-slate-100 px-2 py-0.5 text-slate-600"
          >
            {category.name}
          </span>
        ))}
        <span
          className={`ml-auto rounded-full px-2 py-0.5 font-medium ${
            article.is_read ? 'bg-slate-100 text-slate-500' : 'bg-indigo-50 text-indigo-700'
          }`}
        >
          {article.is_read ? 'Read' : 'Unread'}
        </span>
      </div>

      <h2
        id={titleId}
        className={`mt-2 text-base leading-snug sm:text-lg ${
          article.is_read ? 'font-medium text-slate-600' : 'font-semibold text-slate-900'
        }`}
      >
        {url ? (
          <a
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            onClick={() => onOpen(article)}
            onAuxClick={(event) => {
              if (event.button === 1) onOpen(article) // middle click opens a tab too
            }}
            className="hover:text-indigo-700 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
          >
            {article.title}
            <span className="sr-only"> (opens the publisher’s site in a new tab)</span>
          </a>
        ) : (
          article.title
        )}
      </h2>

      {article.description ? (
        <p className="mt-2 line-clamp-3 text-sm text-slate-600">{article.description}</p>
      ) : null}
      {article.author ? <p className="mt-2 text-xs text-slate-500">By {article.author}</p> : null}
      {footnote ? <div className="mt-2 text-xs text-slate-500">{footnote}</div> : null}

      {hasActions ? (
        <div className="mt-4 flex flex-wrap items-center gap-2" aria-busy={pending || undefined}>
          {onToggleRead ? (
            <ActionButton disabled={pending} onClick={() => onToggleRead(article)}>
              {article.is_read ? 'Mark as unread' : 'Mark as read'}
            </ActionButton>
          ) : null}
          {onToggleFeedback ? (
            <>
              <ActionButton
                pressed={article.feedback === 'LIKE'}
                activeClass="border-emerald-300 bg-emerald-50 text-emerald-800"
                disabled={pending}
                onClick={() => onToggleFeedback(article, 'LIKE')}
              >
                Like
              </ActionButton>
              <ActionButton
                pressed={article.feedback === 'DISLIKE'}
                activeClass="border-amber-300 bg-amber-50 text-amber-800"
                disabled={pending}
                onClick={() => onToggleFeedback(article, 'DISLIKE')}
              >
                Dislike
              </ActionButton>
            </>
          ) : null}
          {onToggleBookmark ? (
            <ActionButton disabled={pending} onClick={() => onToggleBookmark(article)}>
              {article.is_bookmarked ? 'Remove bookmark' : 'Bookmark'}
            </ActionButton>
          ) : null}
          {onDismiss ? (
            <ActionButton disabled={pending} onClick={() => onDismiss(article)}>
              Dismiss
            </ActionButton>
          ) : null}
          {pending ? (
            <span role="status" className="text-xs text-slate-500">
              Saving…
            </span>
          ) : null}
        </div>
      ) : null}
    </article>
  )
}
