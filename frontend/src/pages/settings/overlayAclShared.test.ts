import { describe, expect, it } from 'vitest';
import {
  ACTION_OPTIONS,
  LOGIN_OVERLAY_ACTION_OPTIONS,
  PROTOCOL_OPTIONS,
  actionLabel,
  loginAclUserLabel,
  type LoginAcl
} from './overlayAclShared';

function acl(overrides: Partial<LoginAcl> = {}): LoginAcl {
  return {
    id: 'la-1',
    name: '测试',
    priority: 50,
    action: 'reject',
    subject_id: '2',
    ...overrides
  };
}

describe('actionLabel', () => {
  it('maps accept/review/reject to readable labels', () => {
    expect(actionLabel('accept')).toBe('允许');
    expect(actionLabel('review')).toBe('复核');
    expect(actionLabel('reject')).toBe('拒绝');
  });
});

describe('loginAclUserLabel', () => {
  const users = [
    { id: 2, username: 'alice', display_name: '爱丽丝' },
    { id: 3, username: 'bob' }
  ];

  it('prefers subject_username from the record', () => {
    expect(loginAclUserLabel(acl({ subject_username: 'carol' }), users)).toBe('carol');
  });

  it('resolves numeric subject_id against the directory', () => {
    expect(loginAclUserLabel(acl({ subject_id: '2' }), users)).toBe('alice');
    expect(loginAclUserLabel(acl({ subject_id: '3' }), users)).toBe('bob');
  });

  it('returns empty for uuid/empty/unknown subjects', () => {
    expect(loginAclUserLabel(acl({ subject_id: '123e4567-e89b-12d3-a456-426614174000' }), users)).toBe('');
    expect(loginAclUserLabel(acl({ subject_id: '' }), users)).toBe('');
    expect(loginAclUserLabel(acl({ subject_id: '999' }), users)).toBe('');
  });
});

describe('overlay ACL option constants', () => {
  it('keeps action and protocol options aligned with backend semantics', () => {
    expect(ACTION_OPTIONS.map((item) => item.value)).toEqual(['accept', 'reject']);
    expect(LOGIN_OVERLAY_ACTION_OPTIONS.map((item) => item.value)).toEqual(['accept', 'reject', 'review']);
    expect(PROTOCOL_OPTIONS.map((item) => item.value)).toEqual(['ssh', 'k8s', 'sftp']);
  });
});