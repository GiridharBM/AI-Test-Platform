import { useEffect } from 'react'
import { Link, NavLink, Outlet, useLocation } from 'react-router-dom'

export function Layout() {
  const { pathname } = useLocation()
  useEffect(() => {
    document.documentElement.scrollTop = 0
  }, [pathname])

  return (
    <div className="flex min-h-screen flex-col">
      <header className="sticky top-0 z-30 bg-lab text-onlab">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-3 px-4 py-3 sm:px-6">
          <Link
            to="/"
            className="group flex items-center gap-3 rounded-xl"
          >
            <svg viewBox="0 0 40 40" className="h-9 w-9" aria-hidden="true">
              <circle cx="20" cy="20" r="17" fill="#f5d33c" stroke="#1a1c22" strokeWidth="4" />
              <path d="M20 20V3a17 17 0 0 1 17 17zM20 20v17A17 17 0 0 1 3 20z" fill="#1a1c22" />
            </svg>
            <span className="flex flex-col leading-tight">
              <span className="text-base font-bold">
                Auto Testing Platform
              </span>
              <span className="text-sm">
                private test lab
              </span>
            </span>
          </Link>

          <nav aria-label="Primary">
            <NavLink
              to="/"
              end
              className={({ isActive }) =>
                `rounded-full px-3.5 py-1.5 text-sm transition ${
                  isActive
                    ? 'bg-onlab text-lab'
                    : 'hover:bg-onlab/10'
                }`
              }
            >
              Dashboard
            </NavLink>
          </nav>

          <div className="ml-auto flex items-center gap-3">
            <span className="text-sm font-semibold inline-flex items-center gap-2">
              <span
                aria-hidden="true"
                className="h-1.5 w-1.5 rounded-full bg-onlab"
              />
              Local-first
            </span>
            <span className="hidden text-sm lg:inline">
              opt-in inference
            </span>
          </div>
        </div>
      </header>

      <main className="mx-auto w-full max-w-6xl flex-1 px-4 pb-12 sm:px-6">
        <Outlet />
      </main>

      <footer className="border-t border-line">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-2 px-4 py-4 text-sm text-slate-600 sm:px-6">
          <p>Repairs apply only after explicit human approval.</p>
          <p aria-hidden="true" className="hidden sm:block">
            Runs on this computer
          </p>
        </div>
      </footer>
    </div>
  )
}
