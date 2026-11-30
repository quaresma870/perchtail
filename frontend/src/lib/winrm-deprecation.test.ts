import { describe, expect, it } from 'vitest'
import {
  isDeprecatedProtocol,
  WINRM_ALTERNATIVES_TEXT,
  WINRM_DEPRECATED_TEXT,
  WINRM_HELP,
} from './winrm-deprecation'

describe('WinRM deprecation', () => {
  it('marks only WinRM as deprecated', () => {
    expect(isDeprecatedProtocol('winrm')).toBe(true)
    for (const protocol of ['ssh', 'smb', 'local', 'agent']) {
      expect(isDeprecatedProtocol(protocol)).toBe(false)
    }
  })

  it('says WinRM goes in a future major release and names the alternatives', () => {
    expect(WINRM_DEPRECATED_TEXT).toBe(
      'WinRM is deprecated and will be removed in a future major release.',
    )
    expect(WINRM_ALTERNATIVES_TEXT).toContain('push agent')
    expect(WINRM_ALTERNATIVES_TEXT).toContain('SMB')
    expect(WINRM_ALTERNATIVES_TEXT).toContain('OpenSSH')
  })

  it('opens the sections of the source setup guide in the in-app help', () => {
    expect(WINRM_HELP.migration.help).toBe('source-setup/moving-a-winrm-source')
    expect(WINRM_HELP.protocolChoice.help).toBe('source-setup/choosing-how-to-reach-a-host')
    expect(WINRM_HELP.setup.help).toBe('source-setup/winrm-windows-fallback-when-smb-isnt-open')
    for (const { help } of Object.values(WINRM_HELP)) {
      expect(help).not.toMatch(/github|docs\//)
    }
  })
})
