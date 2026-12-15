const mark = 'M3 5C12 5 12 11 21 11H29M3 13C12 13 12 17 21 17H29M3 21C12 21 12 23 21 23H29'

export function BrandMark() {
  return <span className="rb-brand">
    <svg aria-hidden="true" width="24" height="21" viewBox="0 0 32 28" fill="none" stroke="currentColor"
      strokeWidth="2.3" strokeLinecap="round"><path d={mark} /></svg>
    rebase
  </span>
}

export function OnboardingLines({ playing = false }: { playing?: boolean }) {
  const lineOffsets = [-16, -10, -4, 0, 5, 11, 16]
  return <svg aria-hidden="true" className={playing ? 'rb-signature' : 'rb-onboarding-lines'} width="240" height="96" viewBox="0 0 240 96"
    fill="none" stroke="currentColor" strokeWidth="1.25" strokeLinecap="round">
    <g className="rb-curves">{lineOffsets.map((offset, index) => {
      const y = 24 + index * 8
      const end = index === 2 ? 200 : index === 6 ? 176 : 232
      return <path key={y} d={`M8 ${y + offset} C72 ${y + offset} 96 ${y} 148 ${y} H${end}`} />
    })}</g>
    {playing && <>
      <defs>
        <linearGradient id="band">
          {['0%', '44%', '70%', '100%'].map((offset, i) =>
            <stop offset={offset} key={offset} stopColor={`var(--band-${i})`} />)}
        </linearGradient>
        <mask id="middle"><path d="M8 40H200M8 48H232M8 56H232" stroke="white" /></mask>
      </defs>
      <g className="rb-level">
        <path d="M8 24H232M8 32H232M8 40H200M8 48H232M8 56H232M8 64H232M8 72H176" />
        <g mask="url(#middle)"><rect width="64" height="96" fill="url(#band)" stroke="none" /></g>
      </g>
      <path className="rb-settled" d={mark} transform="translate(8 34)" strokeWidth="2.3" />
    </>}
  </svg>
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
