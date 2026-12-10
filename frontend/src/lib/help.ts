import { get, writable } from 'svelte/store'
import { api, ApiError } from './api'
import { currentUser } from './auth'

// In-app help (GET /help, app/help.py): the public guides, section by
// section, as the server filters them for the user's role. The web
// interface never decides who sees what: it shows what the index holds and
// takes a 404 for a section as "not available".

export interface HelpSectionRef {
  id: string
  title: string
}

export interface HelpIndexDocument {
  id: string
  title: string
  sections: HelpSectionRef[]
}

export interface HelpIndexGroup {
  label: string
  documents: HelpIndexDocument[]
}

export interface HelpIndex {
  groups: HelpIndexGroup[]
}

export interface HelpSection {
  id: string
  document: { id: string; title: string }
  title: string
  /** Rendered on the server without embedded HTML (app/help.py). */
  html: string
  /** The deeper heading asked for, when it isn't the section's own. */
  anchor: string | null
  previous: HelpSectionRef | null
  next: HelpSectionRef | null
}

export interface HelpSearchResult {
  id: string
  title: string
  document_title: string
  snippet: string
}

/** Shortest query /help/search takes. */
export const HELP_SEARCH_MIN_CHARS = 2

/** The `<doc>` and `<anchor>` of a section id (`<doc>` or `<doc>/<anchor>`). */
export function splitHelpId(id: string): { doc: string; anchor: string } {
  const slash = id.indexOf('/')
  return slash === -1 ? { doc: id, anchor: '' } : { doc: id.slice(0, slash), anchor: id.slice(slash + 1) }
}

/** The Help page's route of a section (without the leading "#"). */
export function helpRoute(id: string): string {
  const { doc, anchor } = splitHelpId(id)
  return anchor
    ? `/help/${encodeURIComponent(doc)}/${encodeURIComponent(anchor)}`
    : `/help/${encodeURIComponent(doc)}`
}

/** The section id of a Help page link (`#/help/<doc>[/<anchor>]`, as the
 * server writes the links inside a section), or null for any other link. */
export function helpIdFromHref(href: string | null | undefined): string | null {
  const match = /^#\/help\/([^/?#]+)(?:\/([^/?#]+))?$/.exec(href ?? '')
  if (!match) return null
  try {
    const doc = decodeURIComponent(match[1])
    return match[2] ? `${doc}/${decodeURIComponent(match[2])}` : doc
  } catch {
    return null
  }
}

/** The ids of every section in the index. */
export function indexedSectionIds(index: HelpIndex | null): Set<string> {
  const ids = new Set<string>()
  for (const group of index?.groups ?? []) {
    for (const document of group.documents) {
      for (const section of document.sections) ids.add(section.id)
    }
  }
  return ids
}

/** Whether the index lists section `id` itself: true or false, or null
 * when only the server can tell (a deeper heading of a document the index
 * holds, whose `##` section the index doesn't name). */
export function indexOffers(index: HelpIndex | null, id: string | undefined): boolean | null {
  if (!index || !id) return false
  if (indexedSectionIds(index).has(id)) return true
  const { doc, anchor } = splitHelpId(id)
  const holds = index.groups.some((group) => group.documents.some((document) => document.id === doc))
  return holds && anchor ? null : false
}

/** The first section of the index, which `#/help` opens. */
export function firstHelpSection(index: HelpIndex | null): string | null {
  for (const group of index?.groups ?? []) {
    for (const document of group.documents) {
      if (document.sections.length > 0) return document.sections[0].id
    }
  }
  return null
}

// The index, loaded once per session and forgotten when the user changes
// or signs out.
export const helpIndex = writable<HelpIndex | null>(null)
let loading: Promise<HelpIndex | null> | null = null
let loadedFor: number | null = null
// Deeper headings already asked about (id -> whether the server answers it).
const resolved = new Map<string, Promise<boolean>>()

export function forgetHelpIndex(): void {
  loading = null
  loadedFor = null
  resolved.clear()
  helpIndex.set(null)
}

currentUser.subscribe((user) => {
  if ((user?.id ?? null) !== loadedFor) forgetHelpIndex()
})

/** The help index for the signed-in user, from the server the first time.
 * A failure leaves it empty and is tried again next time. */
export function loadHelpIndex(): Promise<HelpIndex | null> {
  const user = get(currentUser)
  if (!user) return Promise.resolve(null)
  if (!loading) {
    loadedFor = user.id
    const pending = api
      .get<HelpIndex>('/help')
      .then((index) => {
        if (loading === pending) helpIndex.set(index)
        return index
      })
      .catch(() => {
        if (loading === pending) loading = null
        return null
      })
    loading = pending
  }
  return loading
}

/** One section, or null when it isn't there or the user can't see it (the
 * server answers both with the same 404). */
export async function fetchHelpSection(id: string): Promise<HelpSection | null> {
  const { doc, anchor } = splitHelpId(id)
  const path = anchor
    ? `/help/sections/${encodeURIComponent(doc)}/${encodeURIComponent(anchor)}`
    : `/help/sections/${encodeURIComponent(doc)}`
  try {
    return await api.get<HelpSection>(path)
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return null
    throw err
  }
}

/** Whether the user may read section `id`: from the index, or for a deeper
 * heading the index doesn't name, from the server, asked once per session.
 * Only the server's answer is kept (200 or 404): after a network failure or
 * a server error it is asked again next time. */
export async function helpAvailable(id: string | undefined): Promise<boolean> {
  if (!id) return false
  const index = await loadHelpIndex()
  const offered = indexOffers(index, id)
  if (offered !== null) return offered
  let answer = resolved.get(id)
  if (!answer) {
    const pending: Promise<boolean> = fetchHelpSection(id).then(
      (section) => section !== null,
      () => {
        if (resolved.get(id) === pending) resolved.delete(id)
        return false
      },
    )
    resolved.set(id, pending)
    answer = pending
  }
  return answer
}

export async function searchHelp(query: string): Promise<HelpSearchResult[]> {
  const q = query.trim()
  if (q.length < HELP_SEARCH_MIN_CHARS) return []
  const answer = await api.get<{ results: HelpSearchResult[] }>(
    `/help/search?q=${encodeURIComponent(q.slice(0, 100))}`,
  )
  return answer.results
}

/** Makes the blocks of a rendered section that may scroll sideways (code,
 * tables) reachable with the keyboard. */
export function prepareHelpHtml(container: HTMLElement | null | undefined): void {
  container?.querySelectorAll('pre, table').forEach((block) => {
    if (!block.hasAttribute('tabindex')) block.setAttribute('tabindex', '0')
  })
}

// The help panel (HelpDrawer.svelte, mounted once in App.svelte): the
// section it shows and whoever opened it, focused again when it closes.
export interface HelpDrawerState {
  id: string
  opener: HTMLElement | null
}

export const helpDrawer = writable<HelpDrawerState | null>(null)

/** Opens the help panel on section `id`. */
export function openHelp(id: string): void {
  const active = typeof document !== 'undefined' ? document.activeElement : null
  helpDrawer.set({ id, opener: active instanceof HTMLElement ? active : null })
}

/** Shows section `id` in the open panel instead of the one it shows,
 * keeping whoever opened it: a link inside a section doesn't leave the page. */
export function showHelpInPanel(id: string): void {
  helpDrawer.update((state) => (state ? { ...state, id } : state))
}

/** Closes the panel; `refocus` gives the focus back to whoever opened it. */
export function closeHelp(refocus = true): void {
  const state = get(helpDrawer)
  helpDrawer.set(null)
  if (refocus && state?.opener?.isConnected) state.opener.focus()
}
