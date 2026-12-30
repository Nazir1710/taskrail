/**
 * Changes made by the operator. A change is sent once per click. If its outcome is unknown,
 * the same request, with the same idempotency key, can be sent again on request.
 */
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useRef } from 'react'

export interface Action<I, R> {
  submit: (input: I) => void
  /** Sends the previous request again, unchanged. */
  resend: () => void
  reset: () => void
  pending: boolean
  error: unknown
  result: R | undefined
}

export function useAction<I, R>(
  run: (input: I, idempotencyKey: string) => Promise<R>,
  onDone?: (result: R) => void,
): Action<I, R> {
  const queries = useQueryClient()
  const intent = useRef<{ input: I; key: string } | null>(null)
  // A second click can arrive before the button has been disabled.
  const busy = useRef(false)
  const mutation = useMutation({
    mutationFn: ({ input, key }: { input: I; key: string }) => run(input, key),
    onSuccess: (result) => onDone?.(result),
    onSettled: () => {
      busy.current = false
      // After success the data changed; after a failure the screen should show what did.
      void queries.invalidateQueries()
    },
  })

  const send = () => {
    if (busy.current || !intent.current) return
    busy.current = true
    mutation.mutate(intent.current)
  }
  return {
    submit: (input) => {
      if (busy.current) return
      intent.current = { input, key: crypto.randomUUID() }
      send()
    },
    resend: send,
    reset: () => {
      intent.current = null
      mutation.reset()
    },
    pending: mutation.isPending,
    error: mutation.error,
    result: mutation.data,
  }
}
