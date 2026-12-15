import type { PotentialBug } from '../api/types'

import { ProvenanceMark } from './ui'

interface HypothesesPanelProps {
  bugs: PotentialBug[]
}

export function HypothesesPanel({ bugs }: HypothesesPanelProps) {
  if (bugs.length === 0) {
    return null
  }
  return (
    <section aria-label="AI hypotheses" className="space-y-3">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-line pb-2">
        <h2 className="text-lg font-semibold tracking-tight text-ink">
          AI hypotheses
        </h2>
        <p className="text-xs text-slate-600">
          Model suggestions — unverified. They may be wrong.
        </p>
      </div>
      <ul className="space-y-2">
        {bugs.map((bug, index) => (
          <li
            key={index}
            className="rounded-md border border-dashed border-amber-600/60 bg-amber-50 p-3"
          >
            <p className="flex items-start gap-2 text-sm text-ink">
              <span className="mt-1.5 shrink-0">
                <ProvenanceMark kind="suggested" />
              </span>
              <span>{bug.description}</span>
            </p>
            {bug.rationale !== '' && (
              <p className="mt-1 text-xs text-slate-600">{bug.rationale}</p>
            )}
            <p className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 font-mono text-xs text-slate-600">
              {bug.source_file !== '' && <span>{bug.source_file}</span>}
              <span>confidence {bug.confidence.toFixed(2)}</span>
              {bug.model !== '' && <span>model {bug.model}</span>}
            </p>
          </li>
        ))}
      </ul>
    </section>
  )
}
