import { Link, useNavigate, useParams } from 'react-router-dom'

import { apiErrorMessage, ApiError } from '../api/client'
import { isTerminalErrorStatus } from '../api/labels'
import { ArtifactsTabs } from '../components/ArtifactsTabs'
import { SectionTitle } from '../components/ui'
import { CompletionPanel } from '../components/CompletionPanel'
import { DecisionCard } from '../components/DecisionCard'
import { ErrorPanel } from '../components/ErrorPanel'
import { HypothesesPanel } from '../components/HypothesesPanel'
import { PipelineProgress } from '../components/PipelineProgress'
import { PipelineStatus } from '../components/PipelineStatus'
import { ProjectHeader } from '../components/ProjectHeader'
import { ResultsDigest } from '../components/ResultsDigest'
import { StageHistory } from '../components/StageHistory'
import { usePipeline } from '../hooks/usePipeline'
import { useProject } from '../hooks/useProject'
import { useProjectRegistry } from '../hooks/useProjectRegistry'

function apiStatus(error: unknown): number | null {
  return error instanceof ApiError ? error.status : null
}

export function ProjectWorkspacePage() {
  const { id = '' } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const { projects, remove: removeSaved } = useProjectRegistry()
  const localProject = projects.find((p) => p.id === id)

  const projectQuery = useProject(id)
  const pipelineQuery = usePipeline(id)

  const projectFailed =
    projectQuery.isError && projectQuery.data === undefined
  const projectNotFound =
    projectFailed && apiStatus(projectQuery.error) === 404

  const pipelineFailed =
    pipelineQuery.isError && pipelineQuery.data === undefined
  const pipelineNotFound =
    pipelineFailed && apiStatus(pipelineQuery.error) === 404

  const pipelineUpdating =
    pipelineQuery.isFetching && pipelineQuery.data !== undefined

  const p = pipelineQuery.data
  const isTerminalError = p !== undefined && isTerminalErrorStatus(p.overall_status)

  return (
    <div className="space-y-6">
      <nav aria-label="Breadcrumb">
        <ol className="flex items-center gap-2 text-xs text-slate-500">
          <li>
            <Link to="/" className="rounded px-1 py-0.5 hover:bg-paper hover:text-ink">
              Dashboard
            </Link>
          </li>
          <li aria-hidden="true">/</li>
          <li aria-current="page" className="truncate font-mono text-[11px] text-slate-500">
            Project {projectQuery.data?.name ?? localProject?.name ?? id}
          </li>
        </ol>
      </nav>
      <ProjectHeader
        projectId={id}
        name={projectQuery.data?.name}
        fallbackName={localProject?.name}
        loading={projectQuery.isPending}
        pipeline={p !== undefined ? { current_stage: p.current_stage, overall_status: p.overall_status, user_decision_required: p.user_decision_required } : undefined}
      />

      {p !== undefined && p.user_decision_required && (
        <section aria-label="Required decision" className="space-y-4">
          <DecisionCard projectId={id} state={p} />
        </section>
      )}

      <section aria-label="Pipeline status" className="surface-card space-y-4 p-5 sm:p-6">
        <SectionTitle>Pipeline</SectionTitle>

        {pipelineQuery.isPending && pipelineQuery.data === undefined && (
          <p aria-busy="true" className="text-sm text-slate-600">
            Loading pipeline state…
          </p>
        )}

        {pipelineNotFound && (
          <p className="text-sm text-slate-600">
            Pipeline state is not available yet. The pipeline starts
            automatically after upload.
          </p>
        )}

        {pipelineFailed && !pipelineNotFound && (
          <div className="rounded-xl border border-red-200/80 bg-red-50/80 p-4">
            <p className="text-sm font-medium text-red-800">
              Could not load pipeline state.
            </p>
            <p className="mt-1 text-xs text-red-700">
              Error: {apiErrorMessage(pipelineQuery.error)}
            </p>
            <button
              type="button"
              onClick={() => void pipelineQuery.refetch()}
              disabled={pipelineQuery.isFetching}
              className="btn-primary mt-3 px-3 py-1.5 text-xs"
            >
              Retry
            </button>
          </div>
        )}

        {p !== undefined && (
          <>
            {isTerminalError ? (
              <ErrorPanel projectId={id} state={p} />
            ) : (
              <PipelineStatus state={p} />
            )}
            {p.overall_status === 'completed' && projectQuery.data !== undefined && (
              <CompletionPanel project={projectQuery.data} />
            )}
            <PipelineProgress
              currentStage={p.current_stage}
              completedStages={p.completed_stages}
              overallStatus={p.overall_status}
              userDecisionRequired={p.user_decision_required}
              stageStatuses={Object.fromEntries(
                p.stage_history.map((record) => [record.stage, record.status]),
              )}
            />
            {pipelineUpdating && (
              <p role="status" className="text-xs text-slate-600">
                Updating…
              </p>
            )}
          </>
        )}
      </section>

      <section aria-label="Results" className="surface-card space-y-3 p-5 sm:p-6">
        <SectionTitle>Results</SectionTitle>
        <ResultsDigest projectId={id} />
      </section>

      {(projectQuery.data?.diagnosis?.potential_bugs.length ?? 0) > 0 && (
        <HypothesesPanel
          bugs={projectQuery.data?.diagnosis?.potential_bugs ?? []}
        />
      )}

      <section aria-label="Artifacts" className="surface-card space-y-3 p-5 sm:p-6">
        <SectionTitle>Artifacts</SectionTitle>

        {projectQuery.isPending && projectQuery.data === undefined && (
          <p aria-busy="true" className="text-sm text-slate-600">
            Loading project details…
          </p>
        )}

        {projectFailed && projectNotFound && (
          <div className="rounded-xl border border-red-200/80 bg-red-50/80 p-4">
            <p className="text-sm font-medium text-red-800">
              Project not found.
            </p>
            <p className="mt-1 text-xs text-red-700">
              The saved project reference could not be opened — the testing
              backend does not report a project with this ID. It may be a
              stale reference from this browser's saved list, or the project
              was removed on the backend.
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              {localProject !== undefined && (
                <button
                  type="button"
                  onClick={() => {
                    removeSaved(id)
                    navigate('/')
                  }}
                  className="btn-primary px-3 py-1.5 text-xs"
                >
                  Remove saved reference and return to Dashboard
                </button>
              )}
              <Link
                to="/"
                className="btn-primary px-3 py-1.5 text-xs"
              >
                Back to dashboard
              </Link>
            </div>
          </div>
        )}

        {projectFailed && !projectNotFound && (
          <div className="rounded-xl border border-red-200/80 bg-red-50/80 p-4">
            <p className="text-sm font-medium text-red-800">
              Could not open this project.
            </p>
            <p className="mt-1 text-xs text-red-700">
              The saved reference in this browser could not be opened right
              now. This is a connection or server problem — the project may
              still exist on the backend.
            </p>
            <p className="mt-1 text-xs text-red-700">
              Error: {apiErrorMessage(projectQuery.error)}
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => void projectQuery.refetch()}
                disabled={projectQuery.isFetching}
                className="rounded-md bg-slate-700 px-3 py-1.5 text-sm text-white hover:bg-slate-600 disabled:opacity-50"
              >
                Retry
              </button>
              <Link
                to="/"
                className="btn-primary px-3 py-1.5 text-xs"
              >
                Back to dashboard
              </Link>
            </div>
          </div>
        )}

        {projectQuery.data !== undefined && (
          <ArtifactsTabs project={projectQuery.data} pipeline={p} />
        )}
      </section>

      <section aria-label="Stage history" className="surface-card space-y-3 p-5 sm:p-6">
        <SectionTitle>Stage History</SectionTitle>
        <StageHistory records={pipelineQuery.data?.stage_history ?? []} />
      </section>
    </div>
  )
}