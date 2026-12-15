import type { ReactNode } from 'react'

export type Tone = 'neutral' | 'success' | 'danger' | 'attention' | 'active'

const BADGE_TONE_CLASS: Record<Tone, string> = {
  neutral: 'border-line bg-paper/70 text-slate-700',
  success: 'border-emerald-200 bg-emerald-50 text-emerald-800',
  danger: 'border-red-200 bg-red-50 text-red-800',
  attention: 'border-amber-200 bg-amber-50 text-amber-800',
  active: 'border-sky-200 bg-sky-50 text-sky-800',
}

export function Badge({
  tone = 'neutral',
  label,
  children,
}: {
  tone?: Tone
  label?: string
  children: ReactNode
}) {
  return (
    <span
      role={label !== undefined ? 'status' : undefined}
      aria-label={label}
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium ${BADGE_TONE_CLASS[tone]}`}
    >
      {children}
    </span>
  )
}

export function SectionTitle({
  children,
  hint,
}: {
  children: ReactNode
  hint?: string
}) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-line/80 pb-3">
      <span
        aria-hidden="true"
        className="mb-0.5 inline-block h-4 w-1 rounded-full bg-gradient-to-b from-teal-600 to-sky-500"
      />
      <h2 className="text-lg font-semibold tracking-tight text-ink">
        {children}
      </h2>
      {hint !== undefined && (
        <p className="text-xs text-slate-500">{hint}</p>
      )}
    </div>
  )
}

export function EmptyState({
  title,
  children,
}: {
  title: string
  children?: ReactNode
}) {
  return (
    <div className="surface-card border-dashed p-8 text-center">
      <p className="text-sm font-medium text-slate-700">{title}</p>
      {children !== undefined && (
        <div className="mt-2 text-sm text-slate-500">{children}</div>
      )}
    </div>
  )
}

/**
 * Provenance mark: filled square = measured by the deterministic pipeline,
 * outlined square = suggested by the model (hypothesis, unverified).
 * Shape differs in addition to color so meaning never rests on color alone.
 */
export function ProvenanceMark({ kind }: { kind: 'measured' | 'suggested' }) {
  if (kind === 'measured') {
    return (
      <span aria-hidden="true" className="inline-block h-2 w-2 rounded-sm bg-slate-500" />
    )
  }
  return (
    <span
      aria-hidden="true"
      className="inline-block h-2 w-2 rounded-sm border border-amber-700"
    />
  )
}
