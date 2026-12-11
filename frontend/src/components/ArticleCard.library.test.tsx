import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { makeArticle } from '../test/helpers'
import { ArticleCard } from './ArticleCard'

describe('ArticleCard bookmark and optional actions', () => {
  it('offers Bookmark or Remove bookmark from the article state', () => {
    const onToggleBookmark = vi.fn()
    const { rerender } = render(
      <ArticleCard article={makeArticle(1)} pending={false} onOpen={vi.fn()} onToggleBookmark={onToggleBookmark} />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Bookmark' }))
    expect(onToggleBookmark).toHaveBeenCalledWith(expect.objectContaining({ id: 1 }))

    rerender(
      <ArticleCard
        article={makeArticle(1, { is_bookmarked: true })}
        pending
        onOpen={vi.fn()}
        onToggleBookmark={onToggleBookmark}
      />,
    )
    expect(screen.getByRole('button', { name: 'Remove bookmark' })).toBeDisabled()
  })

  it('shows only the actions it is given, and a footnote', () => {
    render(
      <ArticleCard
        article={makeArticle(2, { is_read: true })}
        pending={false}
        onOpen={vi.fn()}
        footnote={<span>Opened today</span>}
      />,
    )

    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    expect(screen.getByText('Opened today')).toBeInTheDocument()
    expect(screen.getByText('Read')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Article 2/ })).toHaveAttribute('rel', 'noopener noreferrer')
  })
})
