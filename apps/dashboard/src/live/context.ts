import { createContext, useContext } from 'react'

export interface Connection {
  status: 'connecting' | 'live' | 'polling' | 'database' | 'schema' | 'unreachable'
  /** How often open data is read again, even without a hint from the stream. */
  refreshMs: number
}

export const ConnectionContext = createContext<Connection>({
  status: 'connecting',
  refreshMs: 5_000,
})

export const useConnection = () => useContext(ConnectionContext)
