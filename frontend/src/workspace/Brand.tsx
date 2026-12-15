import { useId } from 'react'

const mark = 'M3 5C12 5 12 11 21 11H29M3 13C12 13 12 17 21 17H29M3 21C12 21 12 23 21 23H29'

export function BrandMark() {
  const id = useId()
  return <span className="rb-brand">
    <svg aria-hidden="true" width="24" height="21" viewBox="0 0 32 28" fill="none" stroke="currentColor"
      strokeWidth="2.3" strokeLinecap="round" strokeLinejoin="round">
      <defs>
        <linearGradient id={id + '-sweep'}>
          <stop offset="0%" stopColor="#0e3e50" stopOpacity="0" />
          <stop offset="25%" stopColor="#0e3e50" />
          <stop offset="50%" stopColor="#91bed0" />
          <stop offset="75%" stopColor="#175e78" />
          <stop offset="100%" stopColor="#0e3e50" stopOpacity="0" />
        </linearGradient>
        <mask id={id + '-mark'} maskUnits="userSpaceOnUse" x="0" y="0" width="32" height="28">
          <path d={mark} stroke="white" />
        </mask>
      </defs>
      <path d={mark} />
      <g mask={`url(#${id}-mark)`}>
        <rect className="rb-brand-sweep" x="-36" width="36" height="28" stroke="none" fill={`url(#${id}-sweep)`} />
      </g>
    </svg>
    rebase
  </span>
}

const shapes = {
  plus: 'M10 4v12M4 10h12', search: 'M15 9a6 6 0 1 1-12 0 6 6 0 0 1 12 0Zm-2 4 4 4',
  folder: 'M2.5 6a2 2 0 0 1 2-2h4l2 2h5a2 2 0 0 1 2 2v6a2 2 0 0 1-2 2h-11a2 2 0 0 1-2-2Z',
  file: 'M5 3h7l3 3v10a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Zm7 0v4h3M7 10h5m-5 3h4',
  chevron: 'm8 5 4 5-4 5', panel: 'M3 4h14v12H3zM8 4v12', close: 'm5 5 10 10m0-10L5 15',
  check: 'm4 10 4 4 8-8',
  more: 'M4 10h.25M9.875 10h.25m5.625 0H16',
} as const

export function Icon({ name }: { name: keyof typeof shapes }) {
  return <svg aria-hidden="true" width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="currentColor"
    strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><path d={shapes[name]} /></svg>
}
