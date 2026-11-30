import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { get } from 'svelte/store'
import { ApiError } from './api'
import type { CurrentUser } from './types'

vi.mock('./api', async () => {
  const actual = await vi.importActual<typeof import('./api')>('./api')
  return { ...actual, api: { get: vi.fn() } }
})

import { api } from './api'
import { currentUser } from './auth'
import {
  closeHelp,
  fetchHelpSection,
  firstHelpSection,
  forgetHelpIndex,
  helpAvailable,
  helpDrawer,
  helpIdFromHref,
  helpIndex,
  helpRoute,
  indexOffers,
  loadHelpIndex,
  openHelp,
  searchHelp,
  showHelpInPanel,
  splitHelpId,
  type HelpIndex,
} from './help'

const get_ = api.get as unknown as ReturnType<typeof vi.fn>

function user(id: number): CurrentUser {
  return {
    id,
    username: `u${id}`,
    display_name: null,
    email: null,
    auth_provider: 'local',
    preferences: {},
    role_id: 2,
    active: true,
    must_change_password: false,
    mfa_enabled: false,
    mfa_required: false,
    is_super_admin: false,
    global_capabilities: [],
  }
}

const INDEX: HelpIndex = {
  groups: [
    {
      label: 'Using PerchTail',
      documents: [
        {
          id: 'user-guide',
          title: 'User guide',
          sections: [
            { id: 'user-guide', title: 'User guide' },
            { id: 'user-guide/tail', title: 'Tail' },
          ],
        },
      ],
    },
  ],
}

beforeEach(() => {
  get_.mockReset()
  currentUser.set(user(1))
  forgetHelpIndex()
})

afterEach(() => {
  helpDrawer.set(null)
  currentUser.set(null)
  document.body.innerHTML = ''
})

describe('ids and routes', () => {
  it('splits a section id at its first slash', () => {
    expect(splitHelpId('admin-guide')).toEqual({ doc: 'admin-guide', anchor: '' })
    expect(splitHelpId('admin-guide/users')).toEqual({ doc: 'admin-guide', anchor: 'users' })
  })

  it('routes to the Help page', () => {
    expect(helpRoute('admin-guide')).toBe('/help/admin-guide')
    expect(helpRoute('configuration/settings--sign-in-security')).toBe(
      '/help/configuration/settings--sign-in-security',
    )
  })

  it('reads the section of a Help page link, and nothing else', () => {
    expect(helpIdFromHref('#/help/admin-guide')).toBe('admin-guide')
    expect(helpIdFromHref('#/help/configuration/settings--sign-in-security')).toBe(
      'configuration/settings--sign-in-security',
    )
    expect(helpIdFromHref('#/help/user-guide/caf%C3%A9')).toBe('user-guide/café')
    expect(helpIdFromHref('#' + helpRoute('source-setup/local-sources'))).toBe(
      'source-setup/local-sources',
    )
    for (const other of [
      null,
      undefined,
      '',
      '#/help',
      '#/help/',
      '#/settings/sources',
      '#/help/a/b/c',
      'https://example.com/#/help/admin-guide',
      '/help/admin-guide',
      '#/help/bad%E0',
    ]) {
      expect(helpIdFromHref(other)).toBeNull()
    }
  })

  it('opens the first section of the index', () => {
    expect(firstHelpSection(INDEX)).toBe('user-guide')
    expect(firstHelpSection({ groups: [] })).toBeNull()
    expect(firstHelpSection(null)).toBeNull()
  })

  it('tells what the index offers, and leaves deeper headings to the server', () => {
    expect(indexOffers(INDEX, 'user-guide/tail')).toBe(true)
    expect(indexOffers(INDEX, 'admin-guide/users')).toBe(false)
    expect(indexOffers(INDEX, 'user-guide/forgotten-password')).toBeNull()
    expect(indexOffers(INDEX, 'user-guide')).toBe(true)
    expect(indexOffers(null, 'user-guide')).toBe(false)
    expect(indexOffers(INDEX, undefined)).toBe(false)
  })
})

describe('the index', () => {
  it('is loaded once per session', async () => {
    get_.mockResolvedValue(INDEX)
    await Promise.all([loadHelpIndex(), loadHelpIndex()])
    await loadHelpIndex()
    expect(get_).toHaveBeenCalledTimes(1)
    expect(get_).toHaveBeenCalledWith('/help')
    expect(get(helpIndex)).toEqual(INDEX)
  })

  it('is forgotten on logout and loaded again for the next user', async () => {
    get_.mockResolvedValue(INDEX)
    await loadHelpIndex()
    currentUser.set(null)
    expect(get(helpIndex)).toBeNull()
    currentUser.set(user(2))
    await loadHelpIndex()
    expect(get_).toHaveBeenCalledTimes(2)
  })

  it('is forgotten when another user signs in', async () => {
    get_.mockResolvedValue(INDEX)
    await loadHelpIndex()
    currentUser.set(user(3))
    expect(get(helpIndex)).toBeNull()
  })

  it('is asked again after a failure', async () => {
    get_.mockRejectedValueOnce(new ApiError(500, 'boom')).mockResolvedValueOnce(INDEX)
    expect(await loadHelpIndex()).toBeNull()
    expect(await loadHelpIndex()).toEqual(INDEX)
  })

  it('is not asked for without a user', async () => {
    currentUser.set(null)
    expect(await loadHelpIndex()).toBeNull()
    expect(get_).not.toHaveBeenCalled()
  })
})

describe('sections', () => {
  it('takes a 404 as not available', async () => {
    get_.mockRejectedValueOnce(new ApiError(404, 'Not Found'))
    expect(await fetchHelpSection('admin-guide/users')).toBeNull()
    expect(get_).toHaveBeenCalledWith('/help/sections/admin-guide/users')
  })

  it('throws other failures', async () => {
    get_.mockRejectedValueOnce(new ApiError(500, 'boom'))
    await expect(fetchHelpSection('user-guide')).rejects.toBeInstanceOf(ApiError)
  })

  it('asks the server once about a deeper heading the index does not name', async () => {
    get_.mockImplementation(async (path: string) => {
      if (path === '/help') return INDEX
      if (path === '/help/sections/user-guide/forgotten-password') return { id: 'user-guide/signing-in' }
      throw new ApiError(404, 'Not Found')
    })
    expect(await helpAvailable('user-guide/forgotten-password')).toBe(true)
    expect(await helpAvailable('user-guide/forgotten-password')).toBe(true)
    expect(await helpAvailable('user-guide/nothing-here')).toBe(false)
    expect(await helpAvailable('admin-guide/users')).toBe(false)
    expect(await helpAvailable('user-guide/tail')).toBe(true)
    expect(await helpAvailable(undefined)).toBe(false)
    const asked = get_.mock.calls.map((call) => call[0])
    expect(asked.filter((path) => path === '/help/sections/user-guide/forgotten-password')).toHaveLength(1)
    // Neither the index's own sections nor other documents are asked about.
    expect(asked).not.toContain('/help/sections/admin-guide/users')
    expect(asked).not.toContain('/help/sections/user-guide/tail')
  })

  it('asks again about a deeper heading after a network failure or a server error', async () => {
    let failure: Error | null = new TypeError('Failed to fetch')
    get_.mockImplementation(async (path: string) => {
      if (path === '/help') return INDEX
      if (failure) throw failure
      return { id: 'user-guide/signing-in' }
    })
    expect(await helpAvailable('user-guide/forgotten-password')).toBe(false)
    failure = new ApiError(503, 'Service Unavailable')
    expect(await helpAvailable('user-guide/forgotten-password')).toBe(false)
    failure = null
    expect(await helpAvailable('user-guide/forgotten-password')).toBe(true)
    expect(await helpAvailable('user-guide/forgotten-password')).toBe(true)
    const asked = get_.mock.calls.map((call) => call[0])
    expect(asked.filter((path) => path === '/help/sections/user-guide/forgotten-password')).toHaveLength(3)
  })
})

describe('search', () => {
  it('needs two characters', async () => {
    expect(await searchHelp(' a ')).toEqual([])
    expect(get_).not.toHaveBeenCalled()
  })

  it('asks /help/search with the query encoded', async () => {
    get_.mockResolvedValueOnce({ results: [{ id: 'user-guide/tail', title: 'Tail' }] })
    const results = await searchHelp(' tail & follow ')
    expect(get_).toHaveBeenCalledWith('/help/search?q=tail%20%26%20follow')
    expect(results).toHaveLength(1)
  })
})

describe('the help panel', () => {
  it('opens on a section and remembers who opened it', () => {
    const opener = document.createElement('button')
    document.body.append(opener)
    opener.focus()
    openHelp('admin-guide/users')
    expect(get(helpDrawer)).toEqual({ id: 'admin-guide/users', opener })
  })

  it('gives the focus back to whoever opened it when it closes', () => {
    const opener = document.createElement('button')
    const other = document.createElement('button')
    document.body.append(opener, other)
    opener.focus()
    openHelp('admin-guide/users')
    other.focus()
    closeHelp()
    expect(get(helpDrawer)).toBeNull()
    expect(document.activeElement).toBe(opener)
  })

  it('shows another section in place, keeping whoever opened it', () => {
    const opener = document.createElement('button')
    document.body.append(opener)
    opener.focus()
    openHelp('admin-guide/users')
    showHelpInPanel('admin-guide/roles')
    expect(get(helpDrawer)).toEqual({ id: 'admin-guide/roles', opener })
    closeHelp()
    showHelpInPanel('admin-guide/users')
    expect(get(helpDrawer)).toBeNull()
  })

  it('leaves the focus alone when closed to navigate', () => {
    const opener = document.createElement('button')
    const other = document.createElement('button')
    document.body.append(opener, other)
    opener.focus()
    openHelp('admin-guide/users')
    other.focus()
    closeHelp(false)
    expect(document.activeElement).toBe(other)
  })
})
