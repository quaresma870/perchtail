import type { Protocol } from './types'

// WinRM is deprecated in PerchTail 1.0: it keeps working through 1.x and is
// removed in a later major release. The source editor warns when it is
// chosen and the sources list labels WinRM sources; Settings -> Sources shows
// a warning while any exist (/system-settings/warnings, `winrm_deprecated`,
// lib/system-warnings.ts).

// Help section ids (the in-app help, lib/help.ts), each written as a
// `help` field with a quoted literal, in the format lib/settings-nav.ts
// documents, which backend/tests/test_help_links.py reads and checks.
export const WINRM_HELP = {
  /** How to move a WinRM source, in the source setup guide. */
  migration: { help: 'source-setup/moving-a-winrm-source' },
  /** The protocol guide, which compares every way of reaching a host. */
  protocolChoice: { help: 'source-setup/choosing-how-to-reach-a-host' },
  /** The WinRM part of the guide, which explains the read-only JEA endpoint. */
  setup: { help: 'source-setup/winrm-windows-fallback-when-smb-isnt-open' },
} as const

export const WINRM_DEPRECATED_TEXT =
  'WinRM is deprecated and will be removed in a future major release.'

export const WINRM_ALTERNATIVES_TEXT =
  'Prefer the push agent, which needs no inbound port or stored password; an SMB share of the log folder; or the OpenSSH server included with Windows, as an SSH / SFTP source.'

/** Whether sources of this protocol are deprecated. */
export const isDeprecatedProtocol = (protocol: Protocol | string): boolean => protocol === 'winrm'
