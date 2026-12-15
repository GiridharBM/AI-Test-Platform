import { useEffect, useRef, useState } from 'react'

import { ApiError } from '../api/client'
import { uploadProject } from '../api/projects'
import type { ProjectMeta } from '../api/types'

interface UploadProjectProps {
  onUploaded?: (project: ProjectMeta) => void
}

function toUploadErrorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === null) {
      return 'Could not reach the server. Make sure the backend is running.'
    }
    if (err.status === 413) {
      return `Upload rejected: ${err.message}`
    }
    if (err.status === 422) {
      return 'Upload rejected: the provided files are not valid.'
    }
    if (err.status >= 500) {
      return `Server error (${err.status}). Please try again later.`
    }
    return `Upload failed: ${err.message}`
  }
  return 'An unexpected error occurred during upload.'
}

export function UploadProject({ onUploaded }: UploadProjectProps) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [files, setFiles] = useState<File[]>([])
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const input = inputRef.current
    if (input !== null) {
      input.setAttribute('webkitdirectory', '')
      input.setAttribute('directory', '')
    }
  }, [])

  async function handleUpload(): Promise<void> {
    if (files.length === 0 || uploading) {
      return
    }
    setUploading(true)
    setError(null)
    let meta: ProjectMeta | null = null
    try {
      meta = await uploadProject(files)
    } catch (err) {
      setError(toUploadErrorMessage(err))
      setUploading(false)
      return
    }
    setFiles([])
    if (inputRef.current !== null) {
      inputRef.current.value = ''
    }
    setUploading(false)
    try {
      onUploaded?.(meta)
    } catch {
      /* no-op */
    }
  }

  return (
    <form
      className="rounded-2xl border border-dashed border-linestrong bg-gradient-to-br from-paper/80 to-field p-4 shadow-inner sm:p-5"
      aria-busy={uploading}
      onSubmit={(event) => {
        event.preventDefault()
        void handleUpload()
      }}
    >
      <div className="flex items-start gap-3">
        <span
          aria-hidden="true"
          className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-gradient-to-br from-teal-600 to-sky-600 text-white shadow-sm"
        >
          <svg viewBox="0 0 24 24" fill="none" className="h-5 w-5">
            <path
              d="M12 16V5m0 0-3.5 3.5M12 5l3.5 3.5M5 15.5v1A2.5 2.5 0 0 0 7.5 19h9a2.5 2.5 0 0 0 2.5-2.5v-1"
              stroke="currentColor"
              strokeWidth="1.6"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </span>
        <div className="min-w-0">
          <label
            htmlFor="project-files"
            className="block text-sm font-semibold text-ink"
          >
            Project folder
          </label>
          <p className="mt-0.5 text-xs leading-relaxed text-slate-600">
            Select the project folder or its files. Relative paths are
            preserved. Analysis runs locally; nothing is sent to external
            services.
          </p>
        </div>
      </div>

      <div className="mt-4 flex flex-wrap items-center gap-3">
        <input
          id="project-files"
          ref={inputRef}
          type="file"
          multiple
          disabled={uploading}
          onChange={(event) => setFiles(Array.from(event.target.files ?? []))}
          className="block max-w-full text-xs text-slate-600 file:mr-3 file:rounded-lg file:border-0 file:bg-paper file:px-3 file:py-2 file:text-xs file:font-medium file:text-ink file:shadow-sm hover:file:bg-line/60"
        />
        <button
          type="submit"
          disabled={uploading || files.length === 0}
          aria-busy={uploading}
          className="btn-primary px-4 py-2 text-xs"
        >
          {uploading ? 'Uploading…' : 'Upload'}
        </button>
      </div>

      {files.length > 0 && !uploading && (
        <p className="mt-3 flex items-center gap-2 text-xs text-slate-600">
          <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-teal-500" />
          {files.length} file{files.length === 1 ? '' : 's'} selected
        </p>
      )}
      {error !== null && (
        <p
          role="alert"
          className="mt-3 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700"
        >
          {error}
        </p>
      )}
    </form>
  )
}
