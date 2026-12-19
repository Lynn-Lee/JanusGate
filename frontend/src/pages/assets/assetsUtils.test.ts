import { describe, expect, it } from 'vitest';
import {
  WIRED_CONNECT_PROTOCOLS,
  connectProtocolsForAsset,
  connectProtocolsForPlatform,
  isK8sProtocol,
  isWiredConnectProtocol,
  k8sConnectBlockedCopy
} from './connectProtocols';
import { buildTree, impactCopy } from './treeUtils';
import type { Asset, AssetNode, Platform } from '../types';

function node(id: string, parentId: string | null, isRoot = false): AssetNode {
  return { id, tenant_id: 't', parent_id: parentId, name: `节点-${id}`, is_root: isRoot, ancestor_ids: [] };
}

function asset(overrides: Partial<Asset> = {}): Asset {
  return {
    id: 1,
    name: '主机',
    address: 'https://k8s.internal:6443',
    platform_id: 1,
    port: 443,
    is_active: true,
    namespace: 'prod',
    has_server_ca: true,
    ...overrides
  } as Asset;
}

describe('buildTree', () => {
  it('builds from the root node and nests children recursively', () => {
    const tree = buildTree([node('root', null, true), node('a', 'root'), node('b', 'a')]);
    expect(tree).toHaveLength(1);
    expect(tree[0].key).toBe('root');
    expect(tree[0].children?.[0].key).toBe('a');
    expect(tree[0].children?.[0].children?.[0].key).toBe('b');
  });

  it('falls back to parentless nodes when no root exists', () => {
    const tree = buildTree([node('a', null), node('b', 'a')]);
    expect(tree.map((item) => item.key)).toEqual(['a']);
    expect(tree[0].children?.[0].key).toBe('b');
  });

  it('returns empty for no nodes', () => {
    expect(buildTree([])).toEqual([]);
  });
});

describe('impactCopy', () => {
  it('reports no lost connections for empty impact', () => {
    expect(impactCopy({ lost: [] })).toBe('没有人会因此失去连接。');
  });

  it('lists each lost subject/asset pair on its own line', () => {
    expect(
      impactCopy({ lost: [{ subject_id: '2', asset_id: '5', asset_name: '主机A' }, { subject_id: '3', asset_id: '6', asset_name: '主机B' }] })
    ).toBe('2 将无法连接 主机A\n3 将无法连接 主机B');
  });
});

describe('connect protocol helpers', () => {
  it('parses platform protocols json with ssh fallbacks', () => {
    expect(connectProtocolsForPlatform({ protocols: '["ssh","sftp"]' } as Platform)).toEqual(['ssh', 'sftp']);
    expect(connectProtocolsForPlatform({ protocols: 'not-json' } as Platform)).toEqual(['ssh']);
    expect(connectProtocolsForPlatform({ protocols: '[]' } as Platform)).toEqual(['ssh']);
    expect(connectProtocolsForPlatform({ protocols: '{"a":1}' } as Platform)).toEqual(['ssh']);
    expect(connectProtocolsForPlatform(null)).toEqual(['ssh']);
    expect(connectProtocolsForPlatform(undefined)).toEqual(['ssh']);
  });

  it('prefers asset connect_protocols over platform', () => {
    expect(connectProtocolsForAsset(asset({ connect_protocols: ['rdp'] }), { protocols: '["ssh"]' } as Platform)).toEqual(['rdp']);
    expect(connectProtocolsForAsset(asset(), { protocols: '["sftp"]' } as Platform)).toEqual(['sftp']);
  });

  it('recognizes wired protocols case-insensitively and rejects unwired ones', () => {
    expect(isWiredConnectProtocol('SSH')).toBe(true);
    expect(isWiredConnectProtocol('Kubernetes')).toBe(true);
    expect(isWiredConnectProtocol('db2')).toBe(false);
    expect(WIRED_CONNECT_PROTOCOLS.has('ssh')).toBe(true);
    expect(WIRED_CONNECT_PROTOCOLS.has('db2')).toBe(false);
  });

  it('detects k8s protocol aliases', () => {
    expect(isK8sProtocol('k8s')).toBe(true);
    expect(isK8sProtocol('Kubernetes')).toBe(true);
    expect(isK8sProtocol('ssh')).toBe(false);
  });

  it('blocks k8s connect without HTTPS/CA or namespace', () => {
    expect(k8sConnectBlockedCopy(asset())).toBeNull();
    expect(k8sConnectBlockedCopy(asset({ address: 'http://k8s.internal:6443' }))).toBe('无法连接（需要 HTTPS 和 CA）');
    expect(k8sConnectBlockedCopy(asset({ address: '' }))).toBe('无法连接（需要 HTTPS 和 CA）');
    expect(k8sConnectBlockedCopy(asset({ has_server_ca: false }))).toBe('无法连接（需要 HTTPS 和 CA）');
    expect(k8sConnectBlockedCopy(asset({ namespace: '' }))).toBe('无法连接');
    expect(k8sConnectBlockedCopy(asset({ namespace: '  ' }))).toBe('无法连接');
  });
});