import type { Navigation, SpaceName } from './navConfig';

const pairs = [
  ['/workspace/assets', '/console/assets'],
  ['/workspace/requests', '/console/approvals'],
  ['/workspace/sessions', '/console/sessions']
];
const key = (space: SpaceName) => 'jg.space.lastRoute.' + space;

export function rememberRoute(space: SpaceName, route: string) {
  sessionStorage.setItem(key(space), route);
}

export function switchRoute(nav: Navigation, target: SpaceName, current: string) {
  const saved = sessionStorage.getItem(key(target));
  const equivalent = pairs.find(pair => pair.includes(current))?.find(path => path.startsWith('/' + target + '/'));
  const destination = saved || equivalent;
  if (destination && nav[target].some(item => item[2] === destination.split('?')[0])) return destination;
  return target === 'console' ? nav.consoleHome ?? nav.workspaceHome : nav.workspaceHome;
}
