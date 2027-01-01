import { AUTO_PIPELINE_STAGES, STAGE_LABELS, currentStageLabel, overallStatusLabel, stageKeyFromCurrentStage } from '../api/labels'
import type { PipelineOverallStatus } from '../api/types'

type StepState = 'done' | 'active' | 'pending' | 'failed' | 'attention'

const STEP_STATE_WORD: Record<StepState, string> = {
  done: 'done',
  active: 'in progress',
  pending: 'pending',
  failed: 'failed',
  attention: 'attention',
}

const STEP_STATE_CLASS: Record<StepState, string> = {
  done: 'border-emerald-200 bg-emerald-50 text-emerald-800',
  active: 'border-sky-200 bg-sky-50 text-sky-800',
  pending: 'border-line bg-surface text-slate-600',
  failed: 'border-red-200 bg-red-50 text-red-800',
  attention: 'border-amber-200 bg-amber-50 text-amber-800',
}

const STEP_MARKER_CLASS: Record<StepState, string> = {
  done: 'bg-emerald-500',
  active: 'bg-sky-500 ring-4 ring-sky-500/15',
  pending: 'bg-slate-300',
  failed: 'bg-red-500',
  attention: 'bg-amber-500',
}

const STEP_LABEL_CLASS: Record<StepState, string> = {
  done: 'text-ink',
  active: 'font-semibold text-ink',
  pending: 'text-slate-600',
  failed: 'font-medium text-ink',
  attention: 'text-slate-700',
}

const ATTENTION_STATUSES = new Set([
  'blocked',
  'unavailable',
  'rejected',
  'exhausted',
  'skipped',
])

interface PipelineProgressProps {
  currentStage: string
  completedStages: string[]
  overallStatus?: PipelineOverallStatus
  userDecisionRequired?: boolean
  stageStatuses?: Record<string, string>
}

export function PipelineProgress({
  currentStage,
  completedStages,
  overallStatus,
  userDecisionRequired,
  stageStatuses,
}: PipelineProgressProps) {
  const activeKey = stageKeyFromCurrentStage(currentStage)
  const completed = new Set(completedStages)
  const atGate = currentStage.startsWith('awaiting_')

  function stepState(stage: string): { state: StepState; word: string } {
    if (completed.has(stage)) {
      return { state: 'done', word: STEP_STATE_WORD.done }
    }
    const recorded = stageStatuses?.[stage]
    if (recorded === 'failed') {
      return { state: 'failed', word: STEP_STATE_WORD.failed }
    }
    if (recorded !== undefined && ATTENTION_STATUSES.has(recorded)) {
      return { state: 'attention', word: recorded }
    }
    if (stage === activeKey) {
      return { state: 'active', word: STEP_STATE_WORD.active }
    }
    return { state: 'pending', word: STEP_STATE_WORD.pending }
  }

  return (
    <div>
      {(overallStatus !== undefined || userDecisionRequired) && (
        <div className="mb-3 flex flex-wrap items-center gap-2">
          {overallStatus !== undefined && (
            <span
              role="status"
              className="chip border-teal-200 bg-teal-50 text-teal-900"
              aria-label={`Pipeline outcome: ${overallStatusLabel(overallStatus)}`}
            >
              Outcome: {overallStatusLabel(overallStatus)}
            </span>
          )}
          {userDecisionRequired && (
            <span
              role="status"
              className="chip border-amber-200 bg-amber-50 text-amber-800"
              aria-label="Pipeline decision gate"
            >
              <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-amber-500" />
              Waiting for a decision
            </span>
          )}
        </div>
      )}

      <ol
        className="divide-y divide-line/60 overflow-hidden rounded-xl border border-line/70 bg-paper/30"
        aria-label="Pipeline stages"
      >
        {AUTO_PIPELINE_STAGES.map((stage, index) => {
          const { state, word } = stepState(stage)
          const label = STAGE_LABELS[stage] ?? stage
          return (
            <li
              key={stage}
              className="flex items-center gap-3 px-3 py-2.5"
              aria-label={`${label}: ${word}`}
            >
              <span
                aria-hidden="true"
                className="flex w-10 shrink-0 items-center gap-2"
              >
                <span
                  className={`inline-block h-2.5 w-2.5 rounded-full ${STEP_MARKER_CLASS[state]}`}
                />
                <span className="whitespace-nowrap font-mono text-xs text-slate-600">
                  {String(index + 1).padStart(2, '0')}
                </span>
              </span>
              <span className={`min-w-0 flex-1 truncate text-sm ${STEP_LABEL_CLASS[state]}`}>
                {label}
              </span>
              <span
                className={`shrink-0 rounded-full border px-2 py-0.5 text-xs font-medium ${STEP_STATE_CLASS[state]}`}
              >
                {word}
              </span>
            </li>
          )
        })}
      </ol>

      {atGate && (
        <p className="mt-3 flex items-center gap-2 text-sm text-amber-800">
          <span aria-hidden="true" className="inline-block h-2 w-2 rotate-45 border border-amber-700" />
          Gate: {currentStageLabel(currentStage)}
        </p>
      )}
      <p className="mt-3 flex flex-wrap items-center gap-2 text-xs text-slate-600">
        <span className="chip border-dashed">
          M10 · Evaluation
        </span>
        <span>Standalone — not part of the automatic pipeline chain.</span>
      </p>
    </div>
  )
}
