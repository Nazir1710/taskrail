/** The dashboard's controls, in the shadcn/ui manner: plain elements styled with Tailwind. */
import { clsx, type ClassValue } from 'clsx'
import {
  useId,
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from 'react'
import { twMerge } from 'tailwind-merge'

export const cn = (...classes: ClassValue[]) => twMerge(clsx(classes))

const BUTTONS = {
  primary: 'bg-accent text-accent-ink hover:brightness-110',
  secondary: 'border border-line-strong text-ink hover:bg-raised',
  danger: 'bg-danger text-danger-ink hover:brightness-110',
  ghost: 'text-muted hover:bg-raised hover:text-ink',
}

export const buttonClass = (variant: keyof typeof BUTTONS = 'secondary', className?: string) =>
  cn(
    'inline-flex min-h-8 items-center justify-center gap-1.5 rounded-md px-3 text-sm font-medium',
    'cursor-pointer disabled:cursor-not-allowed disabled:opacity-50',
    BUTTONS[variant],
    className,
  )

export function Button({
  variant,
  className,
  type = 'button',
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: keyof typeof BUTTONS }) {
  return <button type={type} className={buttonClass(variant, className)} {...props} />
}

const CONTROL =
  'w-full min-h-8 rounded-md border border-line-strong bg-surface px-2.5 text-ink ' +
  'placeholder:text-muted disabled:opacity-60 aria-invalid:border-danger'

interface FieldProps {
  label: string
  hint?: ReactNode
  error?: string | null
}

function Field({
  id,
  label,
  hint,
  error,
  children,
}: FieldProps & { id: string; children: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <label htmlFor={id} className="text-xs font-medium text-muted">
        {label}
      </label>
      {children}
      {hint && !error && (
        <p id={`${id}-note`} className="text-xs text-muted">
          {hint}
        </p>
      )}
      {error && (
        <p id={`${id}-note`} className="text-xs text-state-failed">
          {error}
        </p>
      )}
    </div>
  )
}

const described = (id: string, hint: unknown, error: unknown) => ({
  id,
  'aria-invalid': error ? true : undefined,
  'aria-describedby': hint || error ? `${id}-note` : undefined,
})

export function TextField({
  label,
  hint,
  error,
  className,
  ...props
}: FieldProps & InputHTMLAttributes<HTMLInputElement>) {
  const id = useId()
  return (
    <Field id={id} label={label} hint={hint} error={error}>
      <input className={cn(CONTROL, className)} {...described(id, hint, error)} {...props} />
    </Field>
  )
}

export function SelectField({
  label,
  hint,
  error,
  className,
  ...props
}: FieldProps & SelectHTMLAttributes<HTMLSelectElement>) {
  const id = useId()
  return (
    <Field id={id} label={label} hint={hint} error={error}>
      <select className={cn(CONTROL, className)} {...described(id, hint, error)} {...props} />
    </Field>
  )
}

export function TextAreaField({
  label,
  hint,
  error,
  className,
  ...props
}: FieldProps & TextareaHTMLAttributes<HTMLTextAreaElement>) {
  const id = useId()
  return (
    <Field id={id} label={label} hint={hint} error={error}>
      <textarea
        className={cn(CONTROL, 'py-2 font-mono text-xs leading-5', className)}
        spellCheck={false}
        {...described(id, hint, error)}
        {...props}
      />
    </Field>
  )
}
