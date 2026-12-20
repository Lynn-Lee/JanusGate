import { createContext, useContext, useLayoutEffect, useState, type ReactNode } from 'react';
import type { DensityMode, ThemePreference, ThemeMode } from './tokens';

export function useMedia(query: string) {
  const [matches, setMatches] = useState(() => window.matchMedia(query).matches);
  useLayoutEffect(() => {
    const media = window.matchMedia(query);
    const update = () => setMatches(media.matches);
    update();
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, [query]);
  return matches;
}

const Preferences = createContext<{
  theme: ThemePreference;
  mode: ThemeMode;
  density: DensityMode;
  setTheme: (theme: ThemePreference) => void;
  setDensity: (density: DensityMode) => void;
}>({ theme: 'light', mode: 'light', density: 'default', setTheme: () => {}, setDensity: () => {} });

export function PreferencesProvider({ children }: { children: ReactNode }) {
  const [theme, setTheme] = useState<ThemePreference>(() => {
    const saved = localStorage.getItem('jg.theme');
    return saved === 'system' || saved === 'dark' ? saved : 'light';
  });
  const [density, setDensity] = useState<DensityMode>(() =>
    localStorage.getItem('jg.density') === 'compact' ? 'compact' : 'default'
  );
  const dark = useMedia('(prefers-color-scheme: dark)');
  const mode = theme === 'system' ? (dark ? 'dark' : 'light') : theme;
  useLayoutEffect(() => {
    document.documentElement.dataset.theme = mode;
    document.documentElement.dataset.density = density;
    localStorage.setItem('jg.theme', theme);
    localStorage.setItem('jg.density', density);
  }, [mode, theme, density]);
  return <Preferences.Provider value={{ theme, mode, setTheme, density, setDensity }}>{children}</Preferences.Provider>;
}

export const usePreferences = () => useContext(Preferences);
