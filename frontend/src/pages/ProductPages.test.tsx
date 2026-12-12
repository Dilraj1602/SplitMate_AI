import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { AccountSettingsPage, AllExpensesPage, ExpenseCreatePage, ExpenseRows, GroupPage, SecurityPage, SettlementsPage, InviteMemberPage, InviteLinkPage, InvitePreviewPage, NotificationsPage } from './ProductPages'
import { LandingPage } from './AuthPages'
import { AuthProvider } from '../app/auth'
import { ToastProvider } from '../components/ui/ToastProvider'
import { QuickActionPreferencesProvider } from '../features/quickActions/preferences'
import { AppShell } from '../layouts/AppShell'

afterEach(() => { cleanup(); vi.unstubAllGlobals(); window.sessionStorage.clear(); window.localStorage.removeItem('splitmate-theme'); delete document.documentElement.dataset.theme })
function renderWithQueries(ui: ReactNode, initialEntries = ['/']) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<ToastProvider><QueryClientProvider client={client}><MemoryRouter initialEntries={initialEntries}>{ui}</MemoryRouter></QueryClientProvider></ToastProvider>)
}

describe('account settings and expense details', () => {
  it('offers the saved theme toggle on the public landing page', async () => {
    const user = userEvent.setup()
    renderWithQueries(<LandingPage />)
    await user.click(screen.getByRole('button', { name: 'Switch to dark theme' }))
    expect(document.documentElement).toHaveAttribute('data-theme', 'dark')
    expect(window.localStorage.getItem('splitmate-theme')).toBe('dark')
    expect(screen.getByRole('button', { name: 'Switch to light theme' })).toBeInTheDocument()
  })

  it('persists the dark theme and keeps the sidebar identity to a truncated username', async () => {
    const username = 'very_long_splitmate_username_123456'
    window.sessionStorage.setItem('splitmate_access_token', 'test-token')
    vi.stubGlobal('fetch', vi.fn(async (input: string | URL | Request) => {
      const url = String(input)
      const body = url.endsWith('/auth/me') ? { data: { id: 'user-id' } }
        : url.endsWith('/users/me') ? { data: { id: 'user-id', username, display_name: 'Long Display Name', email: 'very.long.email.address@example.com' } }
          : url.endsWith('/notifications/unread-count') ? { data: { unread_count: 0 } }
            : { data: [] }
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const user = userEvent.setup()
    render(<ToastProvider><QueryClientProvider client={client}><MemoryRouter initialEntries={['/app']}><AuthProvider><Routes><Route path="/app" element={<AppShell />}><Route index element={<p>Overview content</p>} /></Route></Routes></AuthProvider></MemoryRouter></QueryClientProvider></ToastProvider>)

    expect(await screen.findByText(username)).toBeInTheDocument()
    expect(screen.queryByText('very.long.email.address@example.com')).not.toBeInTheDocument()
    expect(screen.getByText(username)).toHaveAttribute('title', username)
    await user.click(screen.getByRole('button', { name: 'Switch to dark theme' }))
    expect(document.documentElement).toHaveAttribute('data-theme', 'dark')
    expect(window.localStorage.getItem('splitmate-theme')).toBe('dark')
    await user.click(screen.getByRole('button', { name: 'Switch to light theme' }))
    expect(document.documentElement).toHaveAttribute('data-theme', 'light')
  })

  it('shows a negative amount error directly below the amount field', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ data: [{ user_id: 'alice', username: 'alice', display_name: 'Alice' }] }), { status: 200, headers: { 'Content-Type': 'application/json' } })))
    const user = userEvent.setup()
    renderWithQueries(<Routes><Route path="/app/groups/:groupId/expenses/new" element={<ExpenseCreatePage />} /></Routes>, ['/app/groups/group-id/expenses/new'])

    const amount = await screen.findByLabelText('Amount (INR)')
    await user.type(amount, '-1000.00')
    await user.tab()

    const fieldError = await screen.findByText('Amount must be greater than 0.')
    expect(fieldError).toHaveClass('field-error')
    expect(amount).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText('Amount (INR)').parentElement).toContainElement(fieldError)
    expect(screen.getByText('Enter an amount')).toBeInTheDocument()
  })

  it('shows a back action and uses a parent page when there is no prior route', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ data: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } })))
    const user = userEvent.setup()
    renderWithQueries(<Routes><Route path="/app/groups/:groupId/expenses" element={<p>Group expense list</p>} /><Route path="/app/groups/:groupId/expenses/new" element={<ExpenseCreatePage />} /></Routes>, ['/app/groups/group-id/expenses/new'])
    await user.click(await screen.findByRole('button', { name: 'Back' }))
    expect(await screen.findByText('Group expense list')).toBeInTheDocument()
  })

  it('lets the payer split an expense between other group members without a blocking alert', async () => {
    const fetch = vi.fn(async (_input: string | URL | Request, init?: RequestInit) => {
      if (init?.method === 'POST') return new Response(JSON.stringify({ data: { id: 'created-expense' } }), { status: 201, headers: { 'Content-Type': 'application/json' } })
      return new Response(JSON.stringify({ data: [
        { user_id: 'alice', username: 'alice', display_name: 'Alice' },
        { user_id: 'bob', username: 'bob', display_name: 'Bob' },
      ] }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    })
    vi.stubGlobal('fetch', fetch)
    const user = userEvent.setup()
    renderWithQueries(<Routes><Route path="/app/groups/:groupId/expenses/new" element={<ExpenseCreatePage />} /><Route path="/app/groups/:groupId/expenses/:expenseId" element={<p>Created expense detail</p>} /></Routes>, ['/app/groups/group-id/expenses/new'])

    await user.type(await screen.findByLabelText('Description'), 'Lunch for the team')
    await user.type(screen.getByLabelText('Amount (INR)'), '100')
    await user.selectOptions(screen.getByLabelText('Paid by'), 'alice')
    await user.click(screen.getByLabelText('Bob'))
    await user.click(screen.getByRole('button', { name: 'Save expense' }))

    expect(await screen.findByText('Created expense detail')).toBeInTheDocument()
    expect(JSON.parse(fetch.mock.calls.find(([, init]) => init?.method === 'POST')?.[1]?.body as string)).toMatchObject({ paid_by_user_id: 'alice', splits: [{ user_id: 'bob', amount: '100.00' }] })
  })

  it('shows a timezone validation error under the recurring schedule', async () => {
    const fetch = vi.fn(async (_input: string | URL | Request, init?: RequestInit) => {
      if (init?.method === 'POST') return new Response(JSON.stringify({ detail: [{ loc: ['body', 'timezone'], msg: 'Value error, Provide a valid IANA timezone.', type: 'value_error' }] }), { status: 422, headers: { 'Content-Type': 'application/json' } })
      return new Response(JSON.stringify({ data: [{ user_id: 'alice', username: 'alice', display_name: 'Alice' }] }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    })
    vi.stubGlobal('fetch', fetch)
    const user = userEvent.setup()
    renderWithQueries(<Routes><Route path="/app/groups/:groupId/expenses/new" element={<ExpenseCreatePage />} /></Routes>, ['/app/groups/group-id/expenses/new'])

    await user.type(await screen.findByLabelText('Description'), 'Test')
    await user.type(screen.getByLabelText('Amount (INR)'), '100')
    await user.selectOptions(screen.getByLabelText('Paid by'), 'alice')
    await user.click(screen.getByLabelText('Select all'))
    await user.click(screen.getByLabelText('Make this a recurring autopay request'))
    await user.click(screen.getByRole('button', { name: 'Send autopay request' }))

    const timezoneError = await screen.findByText('Your device timezone is not supported. Check the timezone setting and try again.')
    expect(timezoneError).toHaveClass('field-error')
    expect(timezoneError.parentElement).toHaveClass('form-stack')
  })

  it('lets regular members copy the stable invitation link without management actions', async () => {
    window.sessionStorage.setItem('splitmate_access_token', 'member-token')
    const clipboardWrite = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: clipboardWrite } })
    vi.stubGlobal('fetch', vi.fn(async (input: string | URL | Request) => {
      const url = String(input)
      const body = url.endsWith('/auth/me') ? { data: { id: 'member-id' } }
        : url.endsWith('/groups/group-id') ? { data: { id: 'group-id', name: 'Trip', status: 'active', join_approval_required: false } }
          : { data: { id: 'link-id', url: 'http://localhost:5173/invite/persistent-token', active: true, revoked: false, expiration_option: 'never', expires_at: null, can_manage: false } }
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<ToastProvider><QueryClientProvider client={client}><MemoryRouter initialEntries={['/app/groups/group-id/members/invite-link']}><AuthProvider><Routes><Route path="/app/groups/:groupId/members/invite-link" element={<InviteLinkPage />} /></Routes></AuthProvider></MemoryRouter></QueryClientProvider></ToastProvider>)
    const input = await screen.findByLabelText('Group invitation link')
    expect(input).toHaveValue('http://localhost:5173/invite/persistent-token')
    expect(screen.getByRole('button', { name: 'Copy link' })).toBeInTheDocument()
    expect(screen.queryByLabelText('Link validity')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Require admin approval')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Revoke link' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /create link/i })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Copy link' }))
    expect(clipboardWrite).toHaveBeenCalledWith('http://localhost:5173/invite/persistent-token')
  })

  it('joins immediately when an authenticated user opens a no-approval invitation link', async () => {
    window.sessionStorage.setItem('splitmate_access_token', 'member-token')
    const fetch = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/auth/me')) return new Response(JSON.stringify({ data: { id: 'member-id' } }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      if (url.endsWith('/invite-links/share-token/preview')) return new Response(JSON.stringify({ data: { name: 'Trip', description: 'Weekend trip', approval_required: false } }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      if (url.endsWith('/invite-links/share-token/join-requests') && init?.method === 'POST') return new Response(JSON.stringify({ status: 'joined', message: 'You joined Trip.' }), { status: 202, headers: { 'Content-Type': 'application/json' } })
      return new Response(JSON.stringify({ data: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    })
    vi.stubGlobal('fetch', fetch)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<ToastProvider><QueryClientProvider client={client}><MemoryRouter initialEntries={['/invite/share-token']}><AuthProvider><Routes><Route path="/invite/:token" element={<InvitePreviewPage />} /></Routes></AuthProvider></MemoryRouter></QueryClientProvider></ToastProvider>)
    expect((await screen.findAllByText('You joined Trip.')).length).toBeGreaterThan(0)
    expect(fetch.mock.calls.some(([url, init]) => String(url).endsWith('/invite-links/share-token/join-requests') && init?.method === 'POST')).toBe(true)
    window.sessionStorage.clear()
  })

  it('removes autopay response actions after accepting from a notification', async () => {
    let approvalStatus = 'pending'
    let isRead = false
    const fetch = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const url = String(input)
      if (url.includes('/autopays/autopay-id/accept') && init?.method === 'POST') {
        approvalStatus = 'accepted'
        isRead = true
        return new Response(JSON.stringify({ data: {} }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }
      if (url.endsWith('/notifications/unread-count')) return new Response(JSON.stringify({ data: { unread_count: isRead ? 0 : 1 } }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      return new Response(JSON.stringify({ data: [{ id: 'notification-id', type: 'autopay_invitation', title: 'New Autopay Request', body: 'Monthly rent', is_read: isRead, created_at: '2026-11-04T12:00:00Z', related_entity_type: 'autopay', related_entity_id: 'autopay-id', related_entity_status: approvalStatus }], pagination: { limit: 50, offset: 0, total: 1 } }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    })
    vi.stubGlobal('fetch', fetch)
    const user = userEvent.setup()
    renderWithQueries(<NotificationsPage />)
    await user.click(await screen.findByRole('button', { name: 'Accept autopay' }))
    expect(await screen.findByText('Accepted')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Accept autopay' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Decline' })).not.toBeInTheDocument()
  })

  it('separates account settings from the password page', () => {
    render(<MemoryRouter><QuickActionPreferencesProvider><AccountSettingsPage /></QuickActionPreferencesProvider></MemoryRouter>)
    expect(screen.getByRole('link', { name: /Profile information/ })).toHaveAttribute('href', '/app/settings/profile')
    expect(screen.getByRole('link', { name: /Password and security/ })).toHaveAttribute('href', '/app/settings/security')
  })

  it('supports showing and hiding the current and new password fields', async () => {
    renderWithQueries(<SecurityPage />)
    expect(screen.getByLabelText('Current password')).toHaveAttribute('type', 'password')
    expect(screen.getByLabelText('New password')).toHaveAttribute('type', 'password')
    await userEvent.setup().click(screen.getAllByRole('button', { name: 'Show password' })[0])
    expect(screen.getByLabelText('Current password')).toHaveAttribute('type', 'text')
    expect(screen.getByLabelText('New password')).toHaveAttribute('type', 'text')
  })

  it('explains that a password change requires a different new password', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const user = userEvent.setup()
    renderWithQueries(<SecurityPage />)
    await user.type(screen.getByLabelText('Current password'), 'samePass1')
    await user.type(screen.getByLabelText('New password'), 'samePass1')
    await user.type(screen.getByLabelText('Confirm new password'), 'samePass1')
    await user.click(screen.getByRole('button', { name: 'Update password' }))
    expect(await screen.findByText('Choose a new password that is different from your current password.')).toBeInTheDocument()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('sends password values without trimming leading or trailing spaces', async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ message: 'Password updated.' }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    vi.stubGlobal('fetch', fetch)
    const user = userEvent.setup()
    renderWithQueries(<SecurityPage />)
    await user.type(screen.getByLabelText('Current password'), ' oldpass ')
    await user.type(screen.getByLabelText('New password'), ' newpass ')
    await user.type(screen.getByLabelText('Confirm new password'), ' newpass ')
    await user.click(screen.getByRole('button', { name: 'Update password' }))
    expect(await screen.findByRole('status')).toHaveTextContent('Password updated. Sign in again with your new password.')
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toMatchObject({ current_password: ' oldpass ', new_password: ' newpass ' })
  })

  it('shows group totals, the current user share, and payer distribution on group overview', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: string | URL | Request) => {
      const url = String(input)
      const body = url.endsWith('/users/me') ? { data: { id: 'alice-id' } }
        : url.endsWith('/groups/group-id') ? { data: { id: 'group-id', name: 'Weekend trip', status: 'active', member_count: 3 } }
          : url.includes('/analytics/expense-distribution') ? { data: { group_id: 'group-id', currency: 'INR', total_expenses: '100.00', member_count: 3, current_user_expense: { paid_amount: '100.00', share_amount: '50.00', share_percentage: 50 }, members: [
            { user_id: 'alice-id', username: 'alice', display_name: 'Alice', total_spent: '100.00', percentage: 100 },
          ] } }
            : { data: [] }
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }))
    renderWithQueries(<Routes><Route path="/app/groups/:groupId" element={<GroupPage/>}/></Routes>, ['/app/groups/group-id'])
    expect(await screen.findByText('Total group expenses')).toBeInTheDocument()
    expect(screen.getByText('Your expense share')).toBeInTheDocument()
    expect(screen.getByText('Your share of group total')).toBeInTheDocument()
    expect(screen.getByText('50.0%')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Balances' })).not.toBeInTheDocument()
  })

  it('shows payer credits, owed shares, and uninvolved expenses distinctly', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: string | URL | Request) => {
      const body = String(input).endsWith('/users/me') ? { data: { id: 'alice-id' } } : { data: [
        { id: 'one', group_id: 'group-id', description: 'Groceries', total_amount: '120.00', currency: 'INR', expense_date: '2026-10-26', paid_by_user_id: 'alice-id', payer_name: 'Alice', splits: [{ user_id: 'alice-id', amount: '20.00' }, { user_id: 'bob-id', amount: '100.00' }] },
        { id: 'two', group_id: 'group-id', description: 'Taxi', total_amount: '80.00', currency: 'INR', expense_date: '2026-10-25', paid_by_user_id: 'bob-id', payer_name: 'Bob', splits: [{ user_id: 'alice-id', amount: '30.00' }, { user_id: 'bob-id', amount: '50.00' }] },
        { id: 'three', group_id: 'group-id', description: 'Coffee', total_amount: '40.00', currency: 'INR', expense_date: '2026-10-24', paid_by_user_id: 'carol-id', payer_name: 'Carol', splits: [{ user_id: 'bob-id', amount: '40.00' }] },
      ] }
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }))
    renderWithQueries(<ExpenseRows endpoint="/groups/group-id/expenses" />)
    expect(await screen.findByText(/You paid · ₹100.00 owed to you/)).toBeInTheDocument()
    expect(screen.getByText(/Your share · ₹30.00 owed/)).toBeInTheDocument()
    expect(screen.getAllByText(/Not in your split/)).toHaveLength(2)
    expect(screen.getByRole('link', { name: /Groceries/ })).toHaveClass('expense-role-credit')
    expect(screen.getByRole('link', { name: /Taxi/ })).toHaveClass('expense-role-debit')
    expect(screen.getByRole('link', { name: /Coffee/ })).toHaveClass('expense-role-neutral')
  })

  it('shows settlement balances on the group settlements page and prefills a partial proposal', async () => {
    const fetch = vi.fn(async (_input: string | URL | Request, init?: RequestInit) => {
      if (init?.method === 'POST') return new Response(JSON.stringify({ data: { id: 'settlement-id' } }), { status: 201, headers: { 'Content-Type': 'application/json' } })
      const url = String(_input)
      const body = url.endsWith('/groups/group-id/settlements')
        ? { data: [] }
        : { data: [{ user_id: 'alice-id', username: 'alice', display_name: 'Alice', currency: 'INR', outstanding_amount: '50.00', pending_amount: '0.00', available_amount: '50.00' }] }
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
    })
    vi.stubGlobal('fetch', fetch)
    const user = userEvent.setup()
    const entry = '/app/groups/group-id/settlements'
    renderWithQueries(<Routes><Route path="/app/groups/:groupId/settlements" element={<SettlementsPage/>}/></Routes>, [entry])
    expect(await screen.findByText(/Outstanding ₹50.00 · Available now ₹50.00/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Settle' }))
    expect(screen.getByLabelText('Amount')).toHaveValue(50)
    await user.clear(screen.getByLabelText('Amount'))
    await user.type(screen.getByLabelText('Amount'), '20')
    expect(screen.getByText(/You are proposing to pay/)).toHaveTextContent('You are proposing to pay Alice ₹20.00.')
    await user.click(screen.getByRole('button', { name: 'Record proposed settlement' }))
    expect(await screen.findByRole('status')).toHaveTextContent(/Settlement proposal sent to Alice/)
    const postCall = fetch.mock.calls.find(([, init]) => init?.method === 'POST')
    expect(JSON.parse(postCall?.[1]?.body as string)).toMatchObject({ recipient_user_id: 'alice-id', amount: '20', currency: 'INR' })
  })

  it('sends a username invitation through the existing invitation API', async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ data: { id: 'invitation-id' } }), { status: 201, headers: { 'Content-Type': 'application/json' } }))
    vi.stubGlobal('fetch', fetch)
    const user = userEvent.setup()
    const entry = '/app/groups/group-id/members/invite'
    renderWithQueries(<Routes><Route path="/app/groups/:groupId/members/invite" element={<InviteMemberPage/>}/></Routes>, [entry])
    await user.selectOptions(screen.getByLabelText('Invite using'), 'username')
    await user.type(screen.getByLabelText('Username'), 'rahul_23')
    await user.click(screen.getByRole('button', { name: 'Send invitation' }))
    expect(await screen.findByRole('status')).toHaveTextContent('Invitation sent successfully.')
    expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/groups/group-id/invitations'), expect.objectContaining({ body: JSON.stringify({ username: 'rahul_23' }) }))
  })

  it('shows invitation API failures as dismissible error toasts', async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: 'No account matches that username.' }), { status: 404, headers: { 'Content-Type': 'application/json' } }))
    vi.stubGlobal('fetch', fetch)
    const user = userEvent.setup()
    const entry = '/app/groups/group-id/members/invite'
    renderWithQueries(<Routes><Route path="/app/groups/:groupId/members/invite" element={<InviteMemberPage/>}/></Routes>, [entry])
    await user.selectOptions(screen.getByLabelText('Invite using'), 'username')
    await user.type(screen.getByLabelText('Username'), 'unknowner')
    await user.click(screen.getByRole('button', { name: 'Send invitation' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('No account matches that username.')
    expect(screen.getByRole('button', { name: 'Dismiss notification' })).toBeInTheDocument()
  })

  it('shows all accessible expenses with their group and links to expense details', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: string | URL | Request) => {
      const url = String(input)
      const body = url.endsWith('/users/me')
        ? { data: { id: 'alice-id' } }
        : { data: [{ id: 'expense-id', group_id: 'group-id', group_name: 'Weekend', description: 'Dinner', total_amount: '100.00', currency: 'INR', expense_date: '2026-10-26', paid_by_user_id: 'alice-id', payer_name: 'Alice' }], pagination: { limit: 20, offset: 0, total: 1 } }
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }))
    renderWithQueries(<Routes><Route path="/app/expenses" element={<AllExpensesPage/>}/></Routes>, ['/app/expenses'])
    expect(await screen.findByText('Dinner')).toBeInTheDocument()
    expect(screen.getByText(/Weekend/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Dinner/ })).toHaveAttribute('href', '/app/expenses/expense-id')
  })
})
