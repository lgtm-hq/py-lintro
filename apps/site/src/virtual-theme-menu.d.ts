declare module 'virtual:theme-menu' {
  export interface ThemeMenuItem {
    id: string;
    label: string;
    swatch: string;
    appearance: 'light' | 'dark';
  }
  export interface ThemeMenuGroup {
    id: string;
    label: string;
    themes: ThemeMenuItem[];
  }
  export const themeMenuGroups: readonly ThemeMenuGroup[];
}
