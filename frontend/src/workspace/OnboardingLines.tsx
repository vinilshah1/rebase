import { useId, useLayoutEffect, useRef } from 'react'

const waveSettleDuration = 840

const lines = [
  { y0: 10, y1: 24, amp: 8, freq: 2.1, speed: 0.72, phase: 0, convX: 144, xEnd: 218 },
  { y0: 24, y1: 32, amp: 10, freq: 2.6, speed: 0.88, phase: 1.4, convX: 152, xEnd: 232 },
  { y0: 38, y1: 40, amp: 12, freq: 2.9, speed: 1.02, phase: 2.6, convX: 147, xEnd: 194 },
  { y0: 48, y1: 48, amp: 13, freq: 2.3, speed: 0.84, phase: 4.1, convX: 156, xEnd: 226 },
  { y0: 58, y1: 56, amp: 11, freq: 2.8, speed: 0.96, phase: 5.2, convX: 146, xEnd: 210 },
  { y0: 72, y1: 64, amp: 9, freq: 2.4, speed: 0.80, phase: 0.9, convX: 154, xEnd: 224 },
  { y0: 86, y1: 72, amp: 7, freq: 2, speed: 0.68, phase: 3.3, convX: 148, xEnd: 168 },
]

function smoothstep(start: number, end: number, value: number) {
  const t = Math.max(0, Math.min(1, (value - start) / (end - start)))
  return t * t * (3 - 2 * t)
}

export function OnboardingLines({ settling, onSettled }: { settling: boolean; onSettled: () => void }) {
  const id = useId()
  const svg = useRef<SVGSVGElement>(null)
  const gradientA = useRef<SVGLinearGradientElement>(null)
  const gradientB = useRef<SVGLinearGradientElement>(null)
  const caret = useRef<SVGGElement>(null)
  const settleStart = useRef<number | null>(null)

  useLayoutEffect(() => {
    settleStart.current = settling ? performance.now() : null
  }, [settling])

  useLayoutEffect(() => {
    const drawing = svg.current!
    const section = drawing.parentElement!
    const gradA = gradientA.current!
    const gradB = gradientB.current!
    const cursor = caret.current!
    const paths = Array.from(drawing.querySelectorAll<SVGPathElement>('path[data-line]'))
      .sort((a, b) => Number(a.dataset.line) - Number(b.dataset.line))
    const motion = matchMedia('(prefers-reduced-motion: reduce)')
    const pointer = { x: 90, y: 48, active: 0, targetX: 90, targetY: 48, targetActive: 0 }
    const animation = { frame: 0, start: 0, previous: 0 }

    function move(event: PointerEvent) {
      if (motion.matches || settleStart.current !== null) return
      const rect = drawing.getBoundingClientRect()
      if (!rect.width || !rect.height) return
      pointer.targetX = (event.clientX - rect.left) / rect.width * 240
      pointer.targetY = (event.clientY - rect.top) / rect.height * 96
      pointer.targetActive = 1
    }

    function leave() {
      pointer.targetActive = 0
    }

    function render(time: number, settleFactor: number) {
      const cursorShift = (pointer.x - 120) * 0.22 * pointer.active
      const shiftA = (time * 22 + cursorShift) % 240
      const shiftB = (-time * 18 + cursorShift * 0.8) % 264
      gradA.setAttribute('gradientTransform', `translate(${shiftA.toFixed(2)} 0)`)
      gradB.setAttribute('gradientTransform', `translate(${shiftB.toFixed(2)} 0)`)
      cursor.setAttribute('fill-opacity', motion.matches || time % 0.86 < 0.48 ? '1' : '0.08')

      lines.forEach((line, index) => {
        let path = ''
        for (let i = 0; i <= 56; i++) {
          const u = i / 56
          const x = 8 + (line.convX - 8) * u
          const baseY = line.y0 + (line.y1 - line.y0) * smoothstep(0.06, 0.94, u)
          const envelope = settleFactor * Math.sin(Math.PI * Math.min(1, u * 1.04)) * (1 - smoothstep(0.42, 0.98, u))
          const wave = Math.sin(u * Math.PI * line.freq - time * line.speed + line.phase) * line.amp
            + Math.sin(u * Math.PI * (line.freq * 1.65) + time * (line.speed * 0.6) + line.phase * 0.7) * (line.amp * 0.28)
          const dx = x - pointer.x
          const dy = baseY - pointer.y
          const cursorOffset = dy / 26 * Math.exp(-(dx * dx + dy * dy) / 2400) * 5 * pointer.active
          const y = baseY + (wave + cursorOffset) * envelope
          path += `${i === 0 ? 'M' : 'L'}${x.toFixed(1)} ${y.toFixed(2)} `
        }
        paths[index]?.setAttribute('d', path + 'H' + line.xEnd)
      })
    }

    function tick(now: number) {
      if (motion.matches) {
        updateMotion()
        return
      }
      const elapsed = Math.max(0, Math.min(0.05, (now - animation.previous) / 1000))
      animation.previous = now
      const lerp = 1 - Math.exp(-elapsed * 8.5)
      pointer.x += (pointer.targetX - pointer.x) * lerp
      pointer.y += (pointer.targetY - pointer.y) * lerp
      pointer.active += (pointer.targetActive - pointer.active) * lerp
      const beganSettling = settleStart.current
      const settleFactor = beganSettling === null ? 1 : 1 - Math.min(1, Math.max(0, now - beganSettling) / waveSettleDuration)
      render((now - animation.start) / 1000, settleFactor)
      animation.frame = requestAnimationFrame(settleFactor > 0 ? tick : onSettled)
    }

    function updateMotion() {
      cancelAnimationFrame(animation.frame)
      if (motion.matches) {
        pointer.active = pointer.targetActive = 0
        render(0.6, 1)
        if (settleStart.current !== null) onSettled()
      } else {
        animation.start = animation.previous = performance.now()
        render(0, 1)
        animation.frame = requestAnimationFrame(tick)
      }
    }

    section.addEventListener('pointermove', move)
    section.addEventListener('pointerleave', leave)
    motion.addEventListener('change', updateMotion)
    updateMotion()
    return () => {
      cancelAnimationFrame(animation.frame)
      section.removeEventListener('pointermove', move)
      section.removeEventListener('pointerleave', leave)
      motion.removeEventListener('change', updateMotion)
    }
  }, [onSettled])

  return <svg ref={svg} aria-hidden="true" className={settling ? 'rb-signature' : 'rb-onboarding-lines'}
    width="240" height="96" viewBox="0 0 240 96" fill="none" overflow="visible">
    <defs>
      <linearGradient ref={gradientA} id={id + '-a'} gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="120" y2="0" spreadMethod="reflect">
        <stop offset="0%" stopColor="#0e3e50" />
        <stop offset="38%" stopColor="#175e78" />
        <stop offset="72%" stopColor="#68a8bf" />
        <stop offset="100%" stopColor="#595959" />
      </linearGradient>
      <linearGradient ref={gradientB} id={id + '-b'} gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="132" y2="0" spreadMethod="reflect">
        <stop offset="0%" stopColor="#595959" />
        <stop offset="32%" stopColor="#175e78" />
        <stop offset="68%" stopColor="#68a8bf" />
        <stop offset="100%" stopColor="#0e3e50" />
      </linearGradient>
      <filter id={id + '-texture'} x="-5%" y="-10%" width="110%" height="120%">
        <feTurbulence type="fractalNoise" baseFrequency="0.85" numOctaves="2" result="noise" />
        <feDisplacementMap in="SourceGraphic" in2="noise" scale="0.8" xChannelSelector="R" yChannelSelector="G" />
      </filter>
    </defs>
    <line x1="150" y1="18" x2="150" y2="78" stroke="var(--rb-rule)" strokeDasharray="2 3" />
    <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round">
      {[0, 1, 5, 6].map(index => <path key={index} data-line={index} />)}
    </g>
    <g strokeWidth="1.35" strokeLinecap="round" filter={`url(#${id}-texture)`}>
      <path data-line="2" stroke={`url(#${id}-a)`} />
      <path data-line="3" stroke={`url(#${id}-b)`} />
      <path data-line="4" stroke={`url(#${id}-a)`} />
    </g>
    <g ref={caret} fill="#175e78">
      <rect x="172" y="67" width="1.5" height="10" rx="0.4" />
      <rect x="170.5" y="66.5" width="4.5" height="1" rx="0.3" />
      <rect x="170.5" y="76.5" width="4.5" height="1" rx="0.3" />
    </g>
  </svg>
}
