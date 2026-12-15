const root = document.documentElement
const systemDark = matchMedia('(prefers-color-scheme: dark)')

export function preference(key: string) {
  try { return localStorage.getItem('rebase.' + key) } catch { return null }
}

export function remember(key: string, value: string) {
  try { localStorage.setItem('rebase.' + key, value) } catch { /* Private browsing */ }
}

function resolveTheme() {
  root.dataset.dark = String(root.dataset.theme === 'Dark' ||
    (root.dataset.theme !== 'Light' && systemDark.matches))
}

export function applyAppearance(theme: string, face: string) {
  root.dataset.theme = theme
  root.dataset.face = face
  resolveTheme()
}

applyAppearance(preference('theme') ?? 'System', preference('face') ?? 'Sans')
systemDark.addEventListener('change', resolveTheme)

// Some mobile browsers resize only the visual viewport when the keyboard opens.
const viewport = window.visualViewport
function resize() {
  if (!viewport || viewport.scale !== 1) return
  root.style.setProperty('--rb-height', viewport.height + 'px')
  root.style.setProperty('--rb-top', viewport.offsetTop + 'px')
}
viewport?.addEventListener('resize', resize)
viewport?.addEventListener('scroll', resize)
resize()
