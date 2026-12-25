/** 与后端 services/windows_account.py 同一套规则。 */
export const windowsProtocols = ['rdp', 'winrm'];
const illegal = /[/[\]:*?"<>|,;=+]/;

export type WindowsAccount = { error: 'invalid' | 'conflict' } | { error?: undefined; user: string; domain: string };

export function parseWindowsAccount(username: string, domain = ''): WindowsAccount {
  const name = username.trim(), extra = domain.trim();
  const slashes = name.split('\\').length - 1, ats = name.split('@').length - 1;
  if (illegal.test(name) || illegal.test(extra) || /[\\@]/.test(extra) || slashes + ats > 1) return { error: 'invalid' };
  const same = (value: string) => !extra || value.toLowerCase() === extra.toLowerCase();
  if (slashes) {
    const [prefix, user] = name.split('\\');
    if (!prefix || !user) return { error: 'invalid' };
    return same(prefix) ? { user, domain: prefix } : { error: 'conflict' };
  }
  if (ats) {
    const [user, suffix] = name.split('@');
    const parts = suffix.split('.');
    if (!user || parts.length < 2 || parts.some((part) => !part)) return { error: 'invalid' };
    return same(suffix) ? { user, domain: suffix } : { error: 'conflict' };
  }
  return { user: name, domain: extra };
}
