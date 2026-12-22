import { createContext, useContext } from 'react';
import { useAppearance } from './appearance';

const AppearanceContext = createContext(['dark', () => {}]);

export function AppearanceProvider({ children }) {
  return (
    <AppearanceContext.Provider value={useAppearance()}>{children}</AppearanceContext.Provider>
  );
}

export function useAppearanceContext() {
  return useContext(AppearanceContext);
}
