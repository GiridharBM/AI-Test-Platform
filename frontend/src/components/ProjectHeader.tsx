import { Link } from 'react-router-dom'

import { currentStageLabel, overallStatusLabel } from '../api/labels'
import type { PipelineOverallStatus } from '../api/types'

interface ProjectHeaderProps {
  projectId: string
  name?: string
  fallbackName?: string
  loading?: boolean
  pipeline?: {
    current_stage: string
    overall_status: PipelineOverallStatus
    user_decision_required: boolean
  }
}

export function ProjectHeader({
  projectId,
  name,
  fallbackName,
  loading = false,
  pipeline,
}: ProjectHeaderProps) {
  const displayName = name || fallbackName
  const showingRegistryHint = displayName === fallbackName && fallbackName !== undefined && name === undefined

  return (
    <header
      aria-busy={loading}
      className="pb-8 pt-4"
    >
      <div className="relative flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 max-w-full">
          <h1 className="text-lg font-semibold">
            Project Workspace
          </h1>
          {displayName !== undefined ? (
            <p className="lab-headline mt-2 break-words">
              <span>{displayName}</span>
              {showingRegistryHint && (
                <span className="block text-base font-normal tracking-normal">
                  {' '}
                  (from local registry — loading authoritative details…)
                </span>
              )}
            </p>
          ) : loading ? (
            <p className="mt-1 text-sm">Loading project details…</p>
          ) : null}
          <p className="mt-3 text-sm">
            Project ID: {projectId}
          </p>
        </div>

        <Link
          to="/"
          className="btn-secondary"
        >
          ← Back to dashboard
        </Link>
      </div>

      {pipeline !== undefined && (
        <div
          className="relative mt-5 flex flex-wrap gap-2"
          aria-label="Pipeline summary"
        >
          <span className="chip border-sky-200 bg-sky-50 text-sky-800">
            Stage: {currentStageLabel(pipeline.current_stage)}
          </span>
          <span className="chip">
            Status: {overallStatusLabel(pipeline.overall_status)}
          </span>
          {pipeline.user_decision_required && (
            <span className="chip border-amber-200 bg-amber-50 text-amber-800">
              <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-amber-500" />
              Action required
            </span>
          )}
        </div>
      )}
    </header>
  )
}
