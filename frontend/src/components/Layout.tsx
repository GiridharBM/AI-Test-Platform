import { Link, NavLink, Outlet } from 'react-router-dom'

export function Layout() {
  return (
    <div className="flex min-h-screen flex-col">
      <header className="sticky top-0 z-30 border-b border-line/70 bg-surface/80 backdrop-blur-xl">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-3 px-4 py-3 sm:px-6">
          <Link
            to="/"
            className="group flex items-center gap-3 rounded-xl"
          >
            <span
              aria-hidden="true"
              className="grid h-9 w-9 place-items-center rounded-xl bg-gradient-to-br from-teal-700 to-sky-600 font-mono text-xs font-bold text-white shadow-md shadow-teal-900/20 transition group-hover:scale-105"
            >
              ATP
            </span>
            <span className="flex flex-col leading-tight">
              <span className="text-sm font-semibold tracking-tight text-ink">
                Auto Testing Platform
              </span>
              <span className="font-mono text-[10px] uppercase tracking-[0.18em] text-slate-500">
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
                    ? 'bg-ink text-white shadow-sm'
                    : 'text-slate-600 hover:bg-paper hover:text-ink'
                }`
              }
            >
              Dashboard
            </NavLink>
          </nav>

          <div className="ml-auto flex items-center gap-3">
            <span className="chip border-teal-200 bg-teal-50 text-teal-800">
              <span
                aria-hidden="true"
                className="h-1.5 w-1.5 rounded-full bg-teal-500"
              />
              Local-first
            </span>
            <span className="hidden font-mono text-[11px] text-slate-500 lg:inline">
              opt-in inference
            </span>
          </div>
        </div>
      </header>

      <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-8 sm:px-6 sm:py-10">
        <Outlet />
      </main>

      <footer className="border-t border-line/60 bg-surface/50">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-2 px-4 py-4 font-mono text-[11px] text-slate-500 sm:px-6">
          <p>Repairs apply only after explicit human approval.</p>
          <p aria-hidden="true" className="hidden sm:block">
            no cloud · no telemetry
          </p>
        </div>
      </footer>
    </div>
  )
}
