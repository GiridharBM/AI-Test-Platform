import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'

import type { ProjectMeta } from '../api/types'
import { CrashTrack } from '../components/CrashTrack'
import { UploadProject } from '../components/UploadProject'
import { useBackendProjects } from '../hooks/useBackendProjects'
import { useProjectRegistry } from '../hooks/useProjectRegistry'
import { mergeProjects, type LocalProject } from '../registry/projects'

function formatAddedDate(createdAt: string | undefined): string | null {
  if (createdAt === undefined) {
    return null
  }
  const date = new Date(createdAt)
  if (Number.isNaN(date.getTime())) {
    return null
  }
  return date.toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  })
}

function originLabel(origin: 'upload' | 'path'): string {
  return origin === 'upload' ? 'Upload' : 'Path'
}

interface MetaRow {
  label: string
  value: string
}

function projectMetaRows(project: LocalProject): MetaRow[] {
  const rows: MetaRow[] = []
  const added = formatAddedDate(project.createdAt)
  if (added !== null) {
    rows.push({ label: 'Added', value: added })
  }
  if (project.origin !== undefined) {
    rows.push({ label: 'Origin', value: originLabel(project.origin) })
  }
  if (project.fileCount !== undefined) {
    rows.push({ label: 'Files', value: String(project.fileCount) })
  }
  if (project.profiled !== undefined) {
    rows.push({
      label: 'Profile',
      value: project.profiled ? 'Profiled' : 'Not profiled',
    })
  }
  return rows
}

export function DashboardPage() {
  const { projects, register, remove, clear, recovered } = useProjectRegistry()
  const { data: backendProjects } = useBackendProjects()
  const navigate = useNavigate()
  const [search, setSearch] = useState('')
  const [visibleLimit, setVisibleLimit] = useState(12)
  const [confirmingClear, setConfirmingClear] = useState(false)
  const cancelClearRef = useRef<HTMLButtonElement>(null)
  const confirmClearRef = useRef<HTMLButtonElement>(null)
  const clearTriggerRef = useRef<HTMLElement | null>(null)

  useEffect(() => {
    if (confirmingClear) {
      clearTriggerRef.current = document.activeElement as HTMLElement | null
      cancelClearRef.current?.focus()
    }
  }, [confirmingClear])

  function closeClearDialog() {
    setConfirmingClear(false)
    requestAnimationFrame(() => clearTriggerRef.current?.focus())
  }

  function handleUploaded(project: ProjectMeta): void {
    register({
      id: project.project_id,
      name: project.name,
      createdAt: project.created_at,
      origin: project.origin,
      fileCount: project.file_count ?? undefined,
      profiled: project.profiled,
    })
    navigate(`/projects/${encodeURIComponent(project.project_id)}`)
  }

  const mergedProjects = useMemo(
    () => mergeProjects(projects, backendProjects ?? []),
    [projects, backendProjects],
  )
  const query = search.trim().toLowerCase()
  const visibleProjects = useMemo(
    () =>
      query === ''
        ? mergedProjects
        : mergedProjects.filter((project) =>
            project.name.toLowerCase().includes(query),
          ),
    [mergedProjects, query],
  )
  const profiledCount = mergedProjects.filter((project) => project.profiled === true).length
  const uploadCount = mergedProjects.filter((project) => project.origin === 'upload').length
  const pathCount = mergedProjects.filter((project) => project.origin === 'path').length
  const shownProjects = visibleProjects.slice(0, visibleLimit)

  useEffect(() => {
    setVisibleLimit(12)
  }, [query])

  return (
    <div className="space-y-8">
      <header className="lab">
        <div className="grid items-end gap-6 pt-6 lg:grid-cols-[1fr_1fr]">
          <div className="space-y-4 pb-8 lg:pb-12">
            <h1 className="text-lg font-semibold">Dashboard</h1>
            <p className="lab-headline">Crash it here first.</p>
            <p className="max-w-[46ch] text-lg">
              Give it a Python project. It writes tests, runs them in a sandbox, finds what breaks
              and suggests a fix. Nothing changes until you approve.
            </p>
          </div>
          <CrashTrack />
        </div>
      </header>

      <section aria-labelledby="upload-heading" className="surface-card p-5 sm:p-6">
        <div className="grid gap-6 lg:grid-cols-[minmax(0,0.85fr)_minmax(0,1.4fr)] lg:items-start">
          <div className="space-y-2">
            <h2
              id="upload-heading"
              className="text-2xl font-bold tracking-tight text-ink"
            >
              Upload a Project
            </h2>
            <p className="text-sm leading-relaxed text-slate-600">
              Start a new project. Choose a local project folder to begin the
              automated test pipeline.
            </p>
          </div>
          <UploadProject onUploaded={handleUploaded} />
        </div>
      </section>

      <section aria-labelledby="projects-heading" className="space-y-4">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div className="space-y-1">
            <h2
              id="projects-heading"
              className="text-2xl font-bold tracking-tight text-ink"
            >
              Your Projects
            </h2>
            <p className="text-sm text-slate-600">
              Projects available on the backend appear here alongside saved
              references from this browser.
            </p>
          </div>
          {mergedProjects.length > 0 && (
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-600">
              <span>{profiledCount} profiled</span>
              <span aria-hidden="true">·</span>
              <span>{uploadCount} uploaded</span>
              <span aria-hidden="true">·</span>
              <span>{pathCount} local paths</span>
              {projects.length > 0 && (
                <button
                  type="button"
                  onClick={() => setConfirmingClear(true)}
                  className="btn-ghost ml-1 px-2 py-1 text-xs"
                >
                  Clear saved list
                </button>
              )}
            </div>
          )}
        </div>

        {recovered && (
          <p role="status" className="rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-800">
            Some saved project references could not be read and were skipped.
            The remaining saved projects are still listed below.
          </p>
        )}

        {mergedProjects.length > 0 && (
          <div className="relative max-w-md">
            <label
              htmlFor="project-search"
              className="mb-1.5 block text-xs font-medium text-slate-600"
            >
              Search projects
            </label>
            <div className="relative">
              <svg
                aria-hidden="true"
                viewBox="0 0 20 20"
                fill="none"
                className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500"
              >
                <circle cx="9" cy="9" r="5.5" stroke="currentColor" strokeWidth="1.6" />
                <path d="m13.2 13.2 3.3 3.3" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
              </svg>
              <input
                id="project-search"
                type="search"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="Search by project name"
                className="input-field pl-10"
              />
            </div>
          </div>
        )}

        {mergedProjects.length === 0 ? (
          <div className="surface-card flex flex-col items-start gap-3 p-8">
            <span
              aria-hidden="true"
              className="grid h-12 w-12 place-items-center rounded-2xl bg-lab text-onlab"
            >
              <svg viewBox="0 0 24 24" fill="none" className="h-6 w-6">
                <path
                  d="M4 7.5A2.5 2.5 0 0 1 6.5 5h3l2 2h6A2.5 2.5 0 0 1 20 9.5v7A2.5 2.5 0 0 1 17.5 19h-11A2.5 2.5 0 0 1 4 16.5v-9Z"
                  stroke="currentColor"
                  strokeWidth="1.5"
                />
              </svg>
            </span>
            <p className="text-sm font-medium text-slate-700">
              No projects registered yet. Projects added from this browser will
              appear here.
            </p>
            <p className="max-w-md text-sm text-slate-600">
              Upload a project folder above to start the automated test
              pipeline. A saved reference only points to a project in this
              browser.
            </p>
          </div>
        ) : visibleProjects.length === 0 ? (
          <p className="surface-card p-6 text-sm text-slate-600">
            No projects match your search.
          </p>
        ) : (
          <div className="space-y-4">
            <ul className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {shownProjects.map((project) => {
              const rows = projectMetaRows(project)
              return (
                <li
                  key={project.id}
                  className="surface-card group flex min-w-0 flex-col p-4 transition duration-200 hover:-translate-y-0.5 hover:shadow-lift"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-lg font-bold tracking-tight text-ink">
                        {project.name}
                      </p>
                      <p className="mt-0.5 truncate font-mono text-xs text-slate-600">
                        {project.id}
                      </p>
                    </div>
                    <span
                      aria-hidden="true"
                      className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${
                        project.profiled === true
                          ? 'bg-emerald-500'
                          : 'bg-slate-300'
                      }`}
                    />
                  </div>

                  {rows.length > 0 && (
                    <dl className="mt-3 flex flex-wrap gap-1.5">
                      {rows.map((row) => (
                        <div
                          key={row.label}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-line/70 bg-paper/60 px-2 py-1 text-xs"
                        >
                          <dt className="text-slate-600">{row.label}</dt>
                          <dd className="font-medium text-slate-700">{row.value}</dd>
                        </div>
                      ))}
                    </dl>
                  )}

                  <div className="mt-4 flex items-center justify-between gap-2 border-t border-line/70 pt-3">
                    <Link
                      to={`/projects/${encodeURIComponent(project.id)}`}
                      className="btn-primary"
                    >
                      Open Project
                    </Link>
                    <button
                      type="button"
                      onClick={() => remove(project.id)}
                      aria-label={`Remove ${project.name} from this browser's saved list`}
                      title="Removes this saved reference. The backend project is not affected."
                      className="btn-ghost text-sm text-slate-600 hover:text-red-700"
                    >
                      Remove
                    </button>
                  </div>
                </li>
              )
              })}
            </ul>
            {shownProjects.length < visibleProjects.length && (
              <div className="flex justify-center">
                <button
                  type="button"
                  onClick={() => setVisibleLimit((limit) => limit + 12)}
                  className="btn-secondary"
                >
                  Show more projects ({visibleProjects.length - shownProjects.length} remaining)
                </button>
              </div>
            )}
          </div>
        )}
      </section>

      {confirmingClear && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="clear-list-dialog-title"
          onKeyDown={(event) => {
            if (event.key === 'Escape') {
              closeClearDialog()
            }
          }}
          className="fixed inset-0 z-50 flex items-center justify-center bg-ink/50 p-4 backdrop-blur-sm"
        >
          <div className="w-full max-w-md rounded-2xl border border-linestrong bg-surface p-5 shadow-lift">
            <h3
              id="clear-list-dialog-title"
              className="text-lg font-bold tracking-tight text-ink"
            >
              Clear the saved list?
            </h3>
            <p className="mt-2 text-sm leading-relaxed text-slate-700">
              This removes the saved project references from this browser. It
              does not delete any backend projects — the projects themselves
              and their pipeline state are unaffected.
            </p>
            <div className="mt-5 flex justify-end gap-2">
              <button
                ref={cancelClearRef}
                type="button"
                onClick={closeClearDialog}
                className="btn-secondary"
              >
                Cancel
              </button>
              <button
                ref={confirmClearRef}
                type="button"
                onClick={() => {
                  clear()
                  closeClearDialog()
                }}
                className="inline-flex items-center justify-center rounded-xl bg-red-700 px-3 py-1.5 text-xs font-semibold text-white shadow-sm transition hover:bg-red-800"
              >
                Clear saved list
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
