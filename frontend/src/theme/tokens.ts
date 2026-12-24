export type ThemeMode = 'light' | 'dark';
export type ThemePreference = ThemeMode | 'system';
export type DensityMode = 'default' | 'compact';

export interface SemanticTone {
  fg: string;
  bg: string;
  border: string;
  dot: string;
}

export interface JanusThemeTokens {
  mode: ThemeMode;
  bg: {
    canvas: string;
    surface: string;
    elevated: string;
    subtle: string;
    hover: string;
    active: string;
  };
  border: {
    subtle: string;
    default: string;
    control: string;
    strong: string;
  };
  text: {
    primary: string;
    secondary: string;
    tertiary: string;
    disabled: string;
    inverse: string;
  };
  brand: {
    primary: string;
    hover: string;
    active: string;
    text: string;
    softBg: string;
    softBorder: string;
  };
  focus: {
    ring: string;
    outline: string;
  };
  semantic: {
    success: SemanticTone;
    warning: SemanticTone;
    danger: SemanticTone;
    info: SemanticTone;
    neutral: SemanticTone;
  };
  shadow: {
    sm: string;
    md: string;
    lg: string;
  };
}

export const FONT_FAMILY_SANS =
  "-apple-system, BlinkMacSystemFont, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif";

export const FONT_FAMILY_MONO =
  "'JetBrains Mono', 'SFMono-Regular', ui-monospace, Menlo, Monaco, Consolas, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans Mono CJK SC', monospace";

export const RADIUS = {
  xs: 4,
  sm: 6,
  md: 8,
  lg: 10,
  pill: 9999
} as const;

export const LIGHT_TOKENS: JanusThemeTokens = {
  mode: 'light',
  bg: {
    canvas: '#F6F8FA',
    surface: '#FFFFFF',
    elevated: '#FFFFFF',
    subtle: '#EEF2F6',
    hover: '#E6ECF3',
    active: '#DCE5F0'
  },
  border: {
    subtle: '#E8EDF3',
    default: '#D5DEE8',
    control: '#8594A6',
    strong: '#64748B'
  },
  text: {
    primary: '#0F172A',
    secondary: '#475569',
    tertiary: '#64748B',
    disabled: '#94A3B8',
    inverse: '#FFFFFF'
  },
  brand: {
    primary: '#1D4ED8',
    hover: '#1E40AF',
    active: '#1E3A8A',
    text: '#1D4ED8',
    softBg: '#EFF6FF',
    softBorder: '#BFDBFE'
  },
  focus: {
    ring: 'rgba(29, 78, 216, 0.28)',
    outline: '#1D4ED8'
  },
  semantic: {
    success: { fg: '#15803D', bg: '#ECFDF3', border: '#BBF7D0', dot: '#16A34A' },
    warning: { fg: '#B45309', bg: '#FFFBEB', border: '#FDE68A', dot: '#D97706' },
    danger: { fg: '#B91C1C', bg: '#FEF2F2', border: '#FECACA', dot: '#DC2626' },
    info: { fg: '#1D4ED8', bg: '#EFF6FF', border: '#BFDBFE', dot: '#2563EB' },
    neutral: { fg: '#475569', bg: '#F1F5F9', border: '#CBD5E1', dot: '#64748B' }
  },
  shadow: {
    sm: '0 1px 2px rgba(15, 23, 42, 0.05)',
    md: '0 6px 16px -4px rgba(15, 23, 42, 0.08), 0 2px 6px -2px rgba(15, 23, 42, 0.04)',
    lg: '0 18px 40px -8px rgba(15, 23, 42, 0.14)'
  }
};

export const DARK_TOKENS: JanusThemeTokens = {
  mode: 'dark',
  bg: {
    canvas: '#0B0F17',
    surface: '#121824',
    elevated: '#182131',
    subtle: '#1C2536',
    hover: '#243045',
    active: '#2C3A52'
  },
  border: {
    subtle: '#1F293B',
    default: '#2A364B',
    control: '#475569',
    strong: '#64748B'
  },
  text: {
    primary: '#F1F5F9',
    secondary: '#A3B3C6',
    tertiary: '#7E91A8',
    disabled: '#4E5D73',
    inverse: '#FFFFFF'
  },
  brand: {
    primary: '#2563EB',
    hover: '#3B82F6',
    active: '#1D4ED8',
    text: '#60A5FA',
    softBg: 'rgba(59, 130, 246, 0.14)',
    softBorder: 'rgba(96, 165, 250, 0.32)'
  },
  focus: {
    ring: 'rgba(96, 165, 250, 0.36)',
    outline: '#60A5FA'
  },
  semantic: {
    success: { fg: '#4ADE80', bg: 'rgba(34, 197, 94, 0.14)', border: 'rgba(74, 222, 128, 0.30)', dot: '#22C55E' },
    warning: { fg: '#FBBF24', bg: 'rgba(245, 158, 11, 0.15)', border: 'rgba(251, 191, 36, 0.32)', dot: '#F59E0B' },
    danger: { fg: '#F87171', bg: 'rgba(239, 68, 68, 0.15)', border: 'rgba(248, 113, 113, 0.32)', dot: '#EF4444' },
    info: { fg: '#60A5FA', bg: 'rgba(59, 130, 246, 0.15)', border: 'rgba(96, 165, 250, 0.32)', dot: '#3B82F6' },
    neutral: { fg: '#94A3B8', bg: 'rgba(148, 163, 184, 0.14)', border: 'rgba(148, 163, 184, 0.28)', dot: '#64748B' }
  },
  shadow: {
    sm: '0 1px 2px rgba(0, 0, 0, 0.35)',
    md: '0 8px 24px rgba(0, 0, 0, 0.45)',
    lg: '0 20px 48px rgba(0, 0, 0, 0.65)'
  }
};

export function getThemeTokens(mode: ThemeMode): JanusThemeTokens {
  return mode === 'dark' ? DARK_TOKENS : LIGHT_TOKENS;
}
