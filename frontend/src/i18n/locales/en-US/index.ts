import type { TranslationKey } from '../../types';
import connect from './connect';
import replay from './replay';
import common from './common';
import nav from './nav';
import auth from './auth';
import errors from './errors';
import workspace from './workspace';
import console from './console';
import status from './status';

export default {
  ...connect, ...replay, ...common, ...nav, ...auth, ...errors, ...workspace, ...console, ...status
} satisfies Record<TranslationKey, string>;
