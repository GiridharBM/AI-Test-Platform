import { currentStageLabel, overallStatusLabel } from '../api/labels'
import type { PipelineState } from '../api/types'

interface PipelineStatusProps {
  state: PipelineState
}

export function PipelineStatus({ state }: PipelineStatusProps) {
  const {
    overall_status,
    current_stage,
    current_improvement_round,
    maximum_improvement_rounds,
    user_decision_required,
    reason,
    warnings,
    error,
  } = state
  const repairRound = state.current_repair_round ?? 0
  const repairMax = state.maximum_repair_rounds ?? 0
  const tolerated = state.tolerated_test_failures ?? []

  return (
    <div className="rounded-xl border border-line/60 bg-paper/30 p-4 sm:p-5">
      <div className="flex flex-wrap items-center gap-2">
        <span
          role="status"
          className="chip border-teal-200 bg-teal-50 font-semibold text-teal-900"
        >
          {overallStatusLabel(overall_status)}{' '}
          <span className="font-mono text-xs text-slate-600">
            ({overall_status})
          </span>
        </span>
        <span
          role="status"
          className="chip"
        >
          Stage: {currentStageLabel(current_stage)}
          <span className="font-mono text-xs text-slate-600">
            {' '}
            ({current_stage})
          </span>
        </span>
        {current_improvement_round > 0 && (
          <span
            role="status"
            className="chip"
          >
            Improvement round {current_improvement_round} of{' '}
            {maximum_improvement_rounds}
          </span>
        )}
        {repairRound > 0 && (
          <span
            role="status"
            className="chip"
          >
            Repair round {repairRound} of {repairMax}
          </span>
        )}
      </div>

      {user_decision_required && (
        <p role="status" className="mt-3 text-sm text-amber-800">
          A user decision is required before the pipeline can continue.
        </p>
      )}

      {reason !== '' && (
        <div role="status" className="mt-3">
          <p className="text-sm font-medium text-ink">Reason</p>
          <p className="mt-0.5 text-sm text-slate-700">{reason}</p>
        </div>
      )}

      {warnings.length > 0 && (
        <div className="mt-3 rounded-xl border border-amber-200/80 bg-amber-50/80 p-3">
          <p className="text-sm font-medium text-amber-800">Warnings</p>
          <ul className="mt-1 list-inside list-disc space-y-0.5 text-sm text-amber-800">
            {warnings.map((warning, index) => (
              <li key={index}>{warning}</li>
            ))}
          </ul>
        </div>
      )}

      {tolerated.length > 0 && (
        <div className="mt-3 rounded-xl border border-amber-200/80 bg-amber-50/80 p-3">
          <p className="text-sm font-medium text-amber-800">
            Tolerated failing tests (not counted as passing)
          </p>
          <ul className="mt-1 list-inside list-disc space-y-0.5 font-mono text-xs text-amber-800">
            {tolerated.map((name) => (
              <li key={name}>{name}</li>
            ))}
          </ul>
        </div>
      )}

      {error !== '' && (
        <div className="mt-3 rounded-xl border border-red-200/80 bg-red-50/80 p-3">
          <p className="text-sm font-medium text-red-800">Error</p>
          <p className="mt-0.5 text-sm text-red-700">{error}</p>
        </div>
      )}
    </div>
  )
}