/** Decorative: a test car stops short of the wall, held by a gate until someone approves. */
export function CrashTrack() {
  return (
    <svg className="track" viewBox="0 0 620 300" aria-hidden="true">
      <path className="track-floor" d="M0 246h620v54H0z" />
      <path className="track-rail" d="M0 262h520" />
      <g className="track-wall">
        <path className="wall" d="M520 70h72v176h-72z" />
        <path className="wall-stripes" d="m520 106 36-36h36l-72 72zM520 178l72-72v36l-72 72zM592 178v36l-32 32h-36z" />
      </g>
      <g className="track-car">
        <path className="car-body" d="M60 204v-34q0-14 15-17l48-9 43-41q9-8 22-8h86q13 0 22 9l38 40 54 9q20 4 20 23v28q0 12-12 12H72q-12 0-12-12z" />
        <path className="car-glass" d="m146 144 32-31q5-4 12-4h27v35zM231 109h40q7 0 12 5l27 30h-79z" />
        <circle className="wheel" cx="138" cy="216" r="31" /><circle className="hub" cx="138" cy="216" r="12" />
        <circle className="wheel" cx="332" cy="216" r="31" /><circle className="hub" cx="332" cy="216" r="12" />
        <g className="marker"><circle cx="236" cy="180" r="22" /><path d="M236 180v-22a22 22 0 0 1 22 22zM236 180v22a22 22 0 0 1-22-22z" /></g>
      </g>
      <g className="track-gate">
        <path className="gate-post" d="M458 246V120" />
        <circle className="gate-light" cx="458" cy="108" r="15" />
      </g>
    </svg>
  )
}
