import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { makeArticle } from '../test/helpers'
import type { Article } from '../types/api'
import { ArticleCard } from './ArticleCard'

function renderCard(article: Article, pending = false) {
  const handlers = {
    onOpen: vi.fn(),
    onToggleRead: vi.fn(),
    onToggleFeedback: vi.fn(),
    onDismiss: vi.fn(),
  }
  render(<ArticleCard article={article} pending={pending} {...handlers} />)
  return handlers
}

describe('ArticleCard', () => {
  it('shows the article metadata', () => {
    renderCard(
      makeArticle(1, {
        title: 'Rust 2.0 released',
        description: 'What changes for everyone.',
        author: 'Jane Doe',
        sources: [
          { id: 3, name: 'Example Times' },
          { id: 4, name: 'Daily Code' },
        ],
        categories: [
          { id: 1, name: 'Technology', slug: 'technology' },
          { id: 2, name: 'Programming', slug: 'programming' },
        ],
      }),
    )

    expect(screen.getByRole('heading', { name: /Rust 2\.0 released/ })).toBeInTheDocument()
    expect(screen.getByText('What changes for everyone.')).toBeInTheDocument()
    expect(screen.getByText('Example Times, Daily Code')).toBeInTheDocument()
    expect(screen.getByText('Technology')).toBeInTheDocument()
    expect(screen.getByText('Programming')).toBeInTheDocument()
    expect(screen.getByText('By Jane Doe')).toBeInTheDocument()
    expect(screen.getByText('Unread')).toBeInTheDocument()
    const time = document.querySelector('time')
    expect(time).toHaveAttribute('dateTime', '2026-12-10T08:30:00Z')
    expect(time?.textContent).toMatch(/2026/)
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
    expect(screen.queryByText('1')).not.toBeInTheDocument() // no raw ids
  })

  it('omits missing optional metadata', () => {
    renderCard(
      makeArticle(2, {
        description: null,
        author: null,
        published_at: null,
        image_url: null,
        categories: [],
      }),
    )

    expect(screen.getByRole('heading', { name: /Article 2/ })).toBeInTheDocument()
    expect(document.querySelector('time')).toBeNull()
    expect(screen.queryByText(/^By /)).not.toBeInTheDocument()
    expect(screen.queryByText(/Summary/)).not.toBeInTheDocument()
  })

  it('links to the publisher safely and reports the open', () => {
    const handlers = renderCard(makeArticle(3))
    const link = screen.getByRole('link', { name: /Article 3/ })

    expect(link).toHaveAttribute('href', 'https://publisher.example/articles/3')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')

    link.addEventListener('click', (event) => event.preventDefault()) // jsdom cannot navigate
    fireEvent.click(link)
    expect(handlers.onOpen).toHaveBeenCalledWith(expect.objectContaining({ id: 3 }))
  })

  it('never links a non-http(s) URL', () => {
    renderCard(makeArticle(4, { original_url: 'javascript:alert(1)' }))

    expect(screen.getByRole('heading', { name: 'Article 4' })).toBeInTheDocument()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })

  it('shows the read state and offers the opposite action', () => {
    const handlers = renderCard(makeArticle(5, { is_read: true }))

    expect(screen.getByText('Read')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Mark as unread' }))
    expect(handlers.onToggleRead).toHaveBeenCalledWith(expect.objectContaining({ id: 5 }))
  })

  it('shows the current feedback as pressed buttons', () => {
    const handlers = renderCard(makeArticle(6, { feedback: 'LIKE' }))

    expect(screen.getByRole('button', { name: 'Like' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Dislike' })).toHaveAttribute('aria-pressed', 'false')

    fireEvent.click(screen.getByRole('button', { name: 'Dislike' }))
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(handlers.onToggleFeedback).toHaveBeenCalledWith(expect.objectContaining({ id: 6 }), 'DISLIKE')
    expect(handlers.onDismiss).toHaveBeenCalledTimes(1)
  })

  it('disables its controls while an action is pending', () => {
    renderCard(makeArticle(7), true)

    for (const name of ['Mark as read', 'Like', 'Dislike', 'Dismiss']) {
      expect(screen.getByRole('button', { name })).toBeDisabled()
    }
    expect(screen.getByRole('status')).toHaveTextContent('Saving…')
  })
})
