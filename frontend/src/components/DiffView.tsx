function parseBaseLine(sourceLocation: string): number | null {
  const match = /L(\d+)/.exec(sourceLocation)
  if (match === null) {
    return null
  }
  const line = Number.parseInt(match[1] ?? '', 10)
  return Number.isNaN(line) ? null : line
}

interface DiffViewProps {
  filePath: string
  sourceLocation?: string
  before: string
  after: string
}

function CodePane({
  label,
  code,
  baseLine,
  tone,
}: {
  label: string
  code: string
  baseLine: number | null
  tone: 'before' | 'after'
}) {
  const lines = code.split('\n')
  const dark = tone === 'before'
  return (
    <div className={dark ? 'bg-slate-950' : 'bg-emerald-50'}>
      <p
        className={`px-3 pt-2 text-xs font-medium ${
          dark ? 'text-red-300' : 'text-emerald-800'
        }`}
      >
        {label}
      </p>
      <pre
        className={`overflow-x-auto p-3 pt-1 font-mono text-xs leading-relaxed ${
          dark ? 'text-slate-200' : 'text-emerald-950'
        }`}
      >
        {lines.map((line, index) => (
          <span key={index} className="block whitespace-pre">
            <span
              aria-hidden="true"
              className={`mr-3 inline-block w-8 select-none text-right ${
                dark ? 'text-slate-600' : 'text-emerald-700/60'
              }`}
            >
              {baseLine !== null ? baseLine + index : ''}
            </span>
            {line === '' ? ' ' : line}
          </span>
        ))}
      </pre>
    </div>
  )
}

/**
 * Side-by-side before/after view for a single-line repair candidate.
 * Stacks vertically below the sm breakpoint. Never applies anything:
 * it only presents the validated proposal for human review.
 */
export function DiffView({ filePath, sourceLocation = '', before, after }: DiffViewProps) {
  const baseLine = parseBaseLine(sourceLocation)
  return (
    <div className="overflow-hidden rounded-md border border-linestrong">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 border-b border-linestrong bg-surface px-3 py-2 font-mono text-xs text-slate-600">
        <span className="min-w-0 flex-1 truncate">{filePath}</span>
        {sourceLocation !== '' && <span className="shrink-0">{sourceLocation}</span>}
      </div>
      <div className="grid gap-px bg-linestrong sm:grid-cols-2">
        <CodePane label="Before — current source" code={before} baseLine={baseLine} tone="before" />
        <CodePane label="After — proposed change" code={after} baseLine={baseLine} tone="after" />
      </div>
    </div>
  )
}
