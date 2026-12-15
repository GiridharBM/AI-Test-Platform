import { apiErrorMessage } from '../api/client'
import { STAGE_LABELS, actionLabel, isTerminalErrorStatus, overallStatusLabel } from '../api/labels'
import type { PipelineState } from '../api/types'
import { usePipelineAction } from '../hooks/usePipeline'

interface ErrorPanelProps {
  projectId: string
  state: PipelineState
}

const RESUMABLE_STATUSES: readonly string[] = ['failed', 'unavailable']

export function ErrorPanel({ projectId, state }: ErrorPanelProps) {
  const resume = usePipelineAction(projectId)

  if (!isTerminalErrorStatus(state.overall_status)) {
    return null
  }

  const heading = overallStatusLabel(state.overall_status)
  const canResume = RESUMABLE_STATUSES.includes(state.overall_status)
  const failedRecord = [...state.stage_history]
    .reverse()
    .find((record) => ['failed', 'blocked', 'unavailable'].includes(record.status))
  const failedStageLabel =
    failedRecord !== undefined
      ? (STAGE_LABELS[failedRecord.stage] ?? failedRecord.stage)
      : null

  return (
    <div className="rounded-lg border border-red-200 bg-red-50 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold text-red-800">{heading}</h3>
        <span
          role="status"
          className="rounded border border-red-200 bg-white px-2 py-0.5 font-mono text-xs text-red-700"
        >
          ({state.overall_status})
        </span>
      </div>

      {failedRecord !== undefined && failedStageLabel !== null && (
        <div className="mt-3 rounded-md border border-red-200 bg-white p-3">
          <p className="text-sm font-medium text-red-800">
            Failed stage: {failedStageLabel}
          </p>
          {failedRecord.reason !== '' && failedRecord.reason !== state.reason && (
            <p className="mt-0.5 text-sm text-slate-700">{failedRecord.reason}</p>
          )}
        </div>
      )}
      {state.reason !== '' && (
        <p className="mt-2 text-sm text-red-800/90">{state.reason}</p>
      )}

      {state.error !== '' && (
        <div className="mt-3 rounded-md border border-red-200 bg-white p-3">
          <p className="text-sm font-medium text-red-800">Fatal error</p>
          <p className="mt-0.5 text-sm text-red-700">{state.error}</p>
        </div>
      )}

      {state.warnings.length > 0 && (
        <ul className="mt-3 list-inside list-disc space-y-0.5 text-sm text-amber-800">
          {state.warnings.map((warning, index) => (
            <li key={index}>{warning}</li>
          ))}
        </ul>
      )}

      {canResume && (
        <div className="mt-4 flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => resume.mutate('resume')}
            disabled={resume.isPending}
            aria-label={actionLabel('resume')}
            className="rounded-md bg-amber-600 px-3 py-1.5 text-sm font-medium text-slate-950 hover:bg-amber-500 disabled:opacity-50"
          >
            {actionLabel('resume')}
          </button>
          {resume.isPending && (
            <span role="status" className="self-center text-xs text-slate-600">
              Working…
            </span>
          )}
          {resume.isError && resume.error !== null && (
            <p role="alert" className="text-sm text-red-700">
              Resume failed: {apiErrorMessage(resume.error)}
            </p>
          )}
        </div>
      )}
    </div>
  )
}
