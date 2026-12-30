/**
 * Reads of the API. The first part of each key names the data, so that a hint from the event
 * stream can mark it as outdated.
 */
import {
  keepPreviousData,
  MutationCache,
  QueryCache,
  QueryClient,
  useInfiniteQuery,
  useQuery,
  type QueryKey,
} from '@tanstack/react-query'

import { useConnection } from '../live/context'
import { ApiError, isUnauthenticated, type Query } from './client'
import * as api from './endpoints'
import type * as T from './types'

export const SESSION_KEY = ['session']

export function createQueryClient(): QueryClient {
  // Whoever is refused asks the server who is signed in; the session gate acts on the answer.
  const onError = (error: unknown) => {
    if (!isUnauthenticated(error)) return
    void queries.invalidateQueries({ queryKey: SESSION_KEY })
  }
  const queries: QueryClient = new QueryClient({
    queryCache: new QueryCache({ onError }),
    mutationCache: new MutationCache({ onError }),
    defaultOptions: {
      queries: {
        // The API is local: the browser's idea of being offline says nothing about it.
        networkMode: 'always',
        retry: (count, error) => count < 1 && !(error instanceof ApiError && error.status),
        retryDelay: 500,
        staleTime: 1_000,
      },
      // A change must never be sent again on its own, also not after a reconnection. Some
      // changes carry or return an API key, so nothing is remembered once the form is gone.
      mutations: { networkMode: 'always', retry: false, gcTime: 0 },
    },
  })
  return queries
}

/** Who is signed in, or null. Read again when a request or the event stream is refused. */
export const useSessionQuery = () =>
  useQuery({
    queryKey: SESSION_KEY,
    queryFn: async ({ signal }): Promise<T.Principal | null> => {
      try {
        return await api.getSession(signal)
      } catch (error) {
        if (isUnauthenticated(error)) return null
        throw error
      }
    },
    staleTime: Infinity,
    gcTime: Infinity,
    // Until the API has answered once there is nothing to show, so keep asking.
    refetchInterval: (query) =>
      query.state.data === undefined && query.state.error ? 5_000 : false,
  })

function useLive<T>(queryKey: QueryKey, read: (signal: AbortSignal) => Promise<T>) {
  const { refreshMs } = useConnection()
  return useQuery({
    queryKey,
    queryFn: ({ signal }) => read(signal),
    refetchInterval: refreshMs,
  })
}

/** Like `useLive`, but keeps the old rows on screen while other filters or a page load. */
function useList<T>(queryKey: QueryKey, read: (signal: AbortSignal) => Promise<T>) {
  const { refreshMs } = useConnection()
  return useQuery({
    queryKey,
    queryFn: ({ signal }) => read(signal),
    refetchInterval: refreshMs,
    placeholderData: keepPreviousData,
  })
}

export const useOverview = () => useLive(['overview'], api.getOverview)

const STATISTICS_REFRESH_MS = 15_000

/** Aggregates over many rows, so they follow a clock and not the hints of the event stream. */
export const useStatistics = (window: api.StatisticsWindow) =>
  useQuery({
    queryKey: ['statistics', window],
    queryFn: ({ signal }) => api.getStatistics(window, signal),
    refetchInterval: STATISTICS_REFRESH_MS,
    placeholderData: keepPreviousData,
  })

export const useCredentials = (query: Query) =>
  useList(['credentials', query], (signal) => api.listCredentials(query, signal))

export const useTasks = () =>
  useQuery({
    queryKey: ['tasks'],
    queryFn: ({ signal }) => api.listTasks(signal),
    staleTime: 60_000,
  })

export const useJobs = (query: Query) =>
  useList(['jobs', 'list', query], (signal) => api.listJobs(query, signal))

export const useJob = (id: string) => useLive(['jobs', 'one', id], (s) => api.getJob(id, s))

/** Attempts and events are numbered, so later pages can be added to the ones already read. */
function useSequence<T>(
  queryKey: QueryKey,
  read: (after: number, signal: AbortSignal) => Promise<T.SequencePage<T>>,
) {
  const { refreshMs } = useConnection()
  return useInfiniteQuery({
    queryKey,
    queryFn: ({ pageParam, signal }) => read(pageParam, signal),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_after ?? undefined,
    refetchInterval: refreshMs,
  })
}

export const useAttempts = (id: string) =>
  useSequence(['jobs', 'attempts', id], (after, s) => api.listAttempts(id, after, s))

export const useJobEvents = (id: string) =>
  useSequence(['jobs', 'events', id], (after, s) => api.listJobEvents(id, after, s))

export const useDeadLetters = (query: Query) =>
  useList(['dead-letters', query], (signal) => api.listDeadLetters(query, signal))

export const useWorkers = (query: Query) =>
  useList(['workers', query], (signal) => api.listWorkers(query, signal))

export const useSchedules = (query: Query) =>
  useList(['schedules', 'list', query], (signal) => api.listSchedules(query, signal))

export const useSchedule = (id: string) =>
  useLive(['schedules', 'one', id], (s) => api.getSchedule(id, s))

export const useOccurrences = (id: string, query: Query) =>
  useList(['schedules', 'occurrences', id, query], (s) => api.listOccurrences(id, query, s))

export const useDefinitions = (query: Query) =>
  useList(['definitions', 'list', query], (signal) => api.listDefinitions(query, signal))

/** A published version never changes, so it is read once. */
export const useDefinition = (id: string | undefined) =>
  useQuery({
    queryKey: ['definitions', 'one', id],
    queryFn: ({ signal }) => api.getDefinition(id!, signal),
    enabled: id !== undefined,
    staleTime: Infinity,
  })

export const useRuns = (query: Query) =>
  useList(['runs', 'list', query], (signal) => api.listRuns(query, signal))

export const useRun = (id: string) => useLive(['runs', 'one', id], (s) => api.getRun(id, s))

export function useRunEvents(id: string) {
  const { refreshMs } = useConnection()
  return useInfiniteQuery({
    queryKey: ['runs', 'events', id],
    queryFn: ({ pageParam, signal }) => api.listRunEvents(id, pageParam, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: refreshMs,
  })
}
