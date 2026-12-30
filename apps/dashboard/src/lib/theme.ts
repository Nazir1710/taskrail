export type Theme = 'dark' | 'light'

export const currentTheme = (): Theme =>
  document.documentElement.classList.contains('dark') ? 'dark' : 'light'

export function setTheme(theme: Theme): void {
  document.documentElement.classList.toggle('dark', theme === 'dark')
  try {
    localStorage.setItem('taskrail.theme', theme)
  } catch {
    // Storage can be blocked; the theme then lasts until the page is closed.
  }
}
