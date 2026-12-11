import { useEffect } from 'react'

/** Set the browser tab title for the current page: "<title> · FeedMind". */
export function useDocumentTitle(title: string): void {
  useEffect(() => {
    document.title = `${title} · FeedMind`
  }, [title])
}
