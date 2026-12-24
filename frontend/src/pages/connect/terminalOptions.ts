import type { ITerminalOptions } from '@xterm/xterm';
import { FONT_FAMILY_MONO } from '../../theme/tokens';
import { JANUS_TERMINAL_THEME } from './terminalTheme';

export function terminalOptions(readonly: boolean): ITerminalOptions {
  return {
    theme: JANUS_TERMINAL_THEME,
    minimumContrastRatio: 4.5,
    fontFamily: FONT_FAMILY_MONO,
    fontWeightBold: '600',
    fontSize: 14,
    convertEol: false,
    disableStdin: readonly
  };
}
