import { createContext, use } from 'react'

export interface Navigation {
  previous?: { pathname: string; delta: number }
  listHref: (path: string) => string
}

export const NavigationContext = createContext<Navigation>({ listHref: (path) => path })
export const useDashboardNavigation = () => use(NavigationContext)
