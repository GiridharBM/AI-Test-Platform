import { currentStageLabel } from '../api/labels'
import type { PipelineState } from '../api/types'

import { PipelineActions } from './PipelineActions'

interface DecisionCardProps {
  projectId: string
  state: PipelineState
}

export function DecisionCard({ projectId, state }: DecisionCardProps) {
  if (!state.user_decision_required) {
    return null
  }

  return (
    <div className="rounded-md border border-amber-200 bg-amber-50 p-4">
      <h3 className="flex items-center gap-2 text-sm font-semibold text-amber-900">
        <span aria-hidden="true" className="inline-block h-2 w-2 rotate-45 border border-amber-700" />
        Decision required
      </h3>
      <p className="mt-1 text-sm text-amber-900/80">
        The pipeline is waiting for a decision before the{' '}
        {currentStageLabel(state.current_stage)} stage can proceed.
      </p>
      {state.reason !== '' && (
        <p className="mt-2 text-sm text-amber-900/80">
          Reason: {state.reason}
        </p>
      )}
      <div className="mt-3">
        <PipelineActions projectId={projectId} state={state} />
      </div>
    </div>
  )
}
