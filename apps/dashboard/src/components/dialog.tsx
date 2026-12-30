/** A modal dialog built on Radix, which traps focus, closes on Escape and restores focus. */
import * as Radix from '@radix-ui/react-dialog'
import { X } from 'lucide-react'
import { useRef, type ReactNode } from 'react'

import { cn } from './ui'

export function Dialog({
  open,
  onClose,
  title,
  description,
  children,
  wide = false,
  fullscreen = false,
}: {
  open: boolean
  onClose: () => void
  title: string
  description?: ReactNode
  children: ReactNode
  wide?: boolean
  fullscreen?: boolean
}) {
  // Radix returns focus to its trigger, and these dialogs are opened by buttons of the page.
  const opener = useRef<Element | null>(null)
  const restoreFocus = (event: Event) => {
    event.preventDefault()
    const target = opener.current?.isConnected ? opener.current : document.getElementById('content')
    ;(target as HTMLElement | null)?.focus()
  }
  return (
    <Radix.Root open={open} onOpenChange={(next) => !next && onClose()}>
      <Radix.Portal>
        <Radix.Overlay className="fixed inset-0 z-40 bg-black/60" />
        <Radix.Content
          className={cn(
            'fixed top-1/2 left-1/2 z-50 max-h-[92dvh] w-[calc(100vw-1.5rem)] -translate-1/2',
            'overflow-y-auto rounded-lg border border-line-strong bg-surface p-4 shadow-xl sm:p-5',
            fullscreen
              ? 'flex h-dvh max-h-dvh w-full flex-col overflow-hidden rounded-none border-0'
              : wide
                ? 'max-w-3xl'
                : 'max-w-lg',
          )}
          {...(description ? {} : { 'aria-describedby': undefined })}
          onOpenAutoFocus={() => {
            opener.current = document.activeElement
          }}
          onCloseAutoFocus={restoreFocus}
        >
          <div className="mb-3 flex items-start justify-between gap-3">
            <Radix.Title className="text-base font-semibold">{title}</Radix.Title>
            <Radix.Close
              className="cursor-pointer rounded p-1 text-muted hover:text-ink"
              aria-label="Close"
            >
              <X size={16} aria-hidden />
            </Radix.Close>
          </div>
          {description && (
            <Radix.Description asChild>
              <div className="mb-4 text-muted">{description}</div>
            </Radix.Description>
          )}
          {children}
        </Radix.Content>
      </Radix.Portal>
    </Radix.Root>
  )
}
