import { translator } from '../../i18n';
import type { Asset, Platform } from '../types';

/** 已接线可建连通道（与 backend WIRED_CONNECT_PROTOCOLS 对齐）。未接线灰显「尚未支持」。 */
export const WIRED_CONNECT_PROTOCOLS = new Set([
  'ssh',
  'sftp',
  'rdp',
  'vnc',
  'k8s',
  'kubernetes',
  'postgresql',
  'mysql',
  'mariadb',
  'sqlserver',
  'oracle'
]);

export function isWiredConnectProtocol(protocol: string): boolean {
  return WIRED_CONNECT_PROTOCOLS.has(protocol.toLowerCase());
}

export function connectProtocolsForPlatform(platform?: Platform | null): string[] {
  if (platform?.protocols) {
    try {
      const parsed = JSON.parse(platform.protocols) as unknown;
      if (Array.isArray(parsed) && parsed.length) {
        return parsed.map(String);
      }
    } catch {
      return ['ssh'];
    }
  }
  return ['ssh'];
}

export function connectProtocolsForAsset(asset: Asset, platform?: Platform | null): string[] {
  if (Array.isArray(asset.connect_protocols)) {
    return asset.connect_protocols;
  }
  return connectProtocolsForPlatform(platform);
}

export function isK8sProtocol(protocol: string): boolean {
  const value = protocol.toLowerCase();
  return value === 'k8s' || value === 'kubernetes';
}

export function k8sConnectBlockedCopy(asset: Asset, t = translator('zh-CN')): string | null {
  const address = (asset.address || '').trim();
  const lowered = address.toLowerCase();
  if (!address || lowered.startsWith('http://') || !asset.has_server_ca) {
    return t('workspace.assets.requireTls');
  }
  if (!(asset.namespace || '').trim()) {
    return t('workspace.assets.blocked');
  }
  return null;
}
