/** Theme, navigation and keyboard use of the frame around every page. */
import { screen, waitFor, within } from '@testing-library/react'
import { expect, it } from 'vitest'

import { fakeApi, renderApp } from '../test/harness'

it('switches the theme and remembers the choice', async () => {
  fakeApi()
  const { user } = renderApp('/jobs')

  await user.click(screen.getByRole('button', { name: 'Use the light theme' }))

  expect(document.documentElement).not.toHaveClass('dark')
  expect(localStorage.getItem('taskrail.theme')).toBe('light')
  await user.click(screen.getByRole('button', { name: 'Use the dark theme' }))
  expect(document.documentElement).toHaveClass('dark')
})

it('lets the keyboard skip to the content, and moves focus to a new page', async () => {
  fakeApi({ 'GET /api/v1/workers': () => ({ body: { items: [], next_cursor: null } }) })
  const { user } = renderApp('/jobs')

  await user.tab()
  expect(screen.getByRole('link', { name: 'Skip to content' })).toHaveFocus()
  await user.tab()
  const navigation = screen.getByRole('navigation', { name: 'Main' })
  expect(within(navigation).getByRole('link', { name: 'Overview' })).toHaveFocus()

  within(navigation).getByRole('link', { name: 'Workers' }).focus()
  await user.keyboard('{Enter}')

  expect(await screen.findByRole('heading', { level: 1, name: 'Workers' })).toBeInTheDocument()
  expect(screen.getByRole('main')).toHaveFocus()
})

it('closes a dialog with Escape and returns focus to what opened it', async () => {
  fakeApi()
  const { user } = renderApp('/jobs')
  const opener = screen.getByRole('button', { name: 'Submit job' })

  await user.click(opener)
  expect(screen.getByRole('dialog')).toContainElement(document.activeElement as HTMLElement)
  await user.keyboard('{Escape}')

  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  await waitFor(() => expect(opener).toHaveFocus())
})

it('offers the navigation in a drawer on narrow screens, and closes it on use', async () => {
  fakeApi({ 'GET /api/v1/schedules': () => ({ body: { items: [], next_cursor: null } }) })
  const { user } = renderApp('/jobs')

  await user.click(screen.getByRole('button', { name: 'Open the navigation' }))
  await user.click(within(screen.getByRole('dialog')).getByRole('link', { name: 'Schedules' }))

  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(await screen.findByRole('heading', { level: 1, name: 'Schedules' })).toBeInTheDocument()
})

it('remembers a collapsed sidebar, whose links keep their names', async () => {
  fakeApi()
  const { user, unmount } = renderApp('/jobs')
  await user.click(screen.getByRole('button', { name: 'Collapse the sidebar' }))
  unmount()

  renderApp('/jobs')

  expect(screen.getByRole('button', { name: 'Expand the sidebar' })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Dead letters' })).toBeInTheDocument()
})
