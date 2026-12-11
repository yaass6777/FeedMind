// Small presentational pieces shared by the source pages: buttons, loading and
// error blocks, the "load more" footer and the action notice.

import type { ReactNode } from 'react'

import type { Notice } from '../hooks/useSourceFollow'
import { describeError } from '../utils/errorMessages'

const buttonClass =
  'rounded-md px-4 py-2 text-sm font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed'
export const primaryButton = `${buttonClass} bg-indigo-600 text-white hover:bg-indigo-700 disabled:bg-indigo-400`
export const secondaryButton = `${buttonClass} border border-slate-300 bg-white text-slate-700 hover:bg-slate-50 disabled:opacity-60`

export function LoadingState({ children }: { children: ReactNode }) {
  return (
    <p role="status" className="py-10 text-center text-sm text-slate-600">
      {children}
    </p>
  )
}

export function ErrorState({
  message,
  error,
  onRetry,
}: {
  message: string
  error: unknown
  onRetry: () => void
}) {
  return (
    <div role="alert" className="rounded-lg border border-red-200 bg-white p-6 text-center">
      <p className="text-sm text-red-800">
        {message} {describeError(error)}
      </p>
      <button type="button" onClick={onRetry} className={`mt-4 ${primaryButton}`}>
        Try again
      </button>
    </div>
  )
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-slate-300 bg-white p-8 text-center">
      <p className="font-medium text-slate-900">{title}</p>
      {children}
    </div>
  )
}

export function LoadMoreFooter({
  shown,
  total,
  noun,
  hasMore,
  loadingMore,
  loadMoreError,
  onLoadMore,
}: {
  shown: number
  total: number
  /** Plural noun, e.g. "sources". */
  noun: string
  hasMore: boolean
  loadingMore: boolean
  loadMoreError: unknown
  onLoadMore: () => void
}) {
  return (
    <div className="flex flex-col items-center gap-3 pt-2">
      <p className="text-xs text-slate-500">
        Showing {shown} of {Math.max(total, shown)} {noun}
      </p>
      {loadMoreError ? (
        <p role="alert" className="text-sm text-red-800">
          More {noun} could not be loaded. {describeError(loadMoreError)}
        </p>
      ) : null}
      {hasMore ? (
        <button type="button" onClick={onLoadMore} disabled={loadingMore} className={secondaryButton}>
          {loadingMore ? 'Loading…' : loadMoreError ? 'Try again' : 'Load more'}
        </button>
      ) : null}
    </div>
  )
}

/** The outcome of an action, fixed to the screen so it never shifts the content. */
export function NoticeToast({ notice, onClose }: { notice: Notice | null; onClose: () => void }) {
  if (!notice) return null
  return (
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
        onClick={onClose}
        className="shrink-0 font-medium underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-indigo-600"
      >
        Close
      </button>
    </div>
  )
}
