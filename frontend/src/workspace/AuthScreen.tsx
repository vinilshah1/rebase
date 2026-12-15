import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { errorMessage, workspaceApi, type Account } from './api'
import { BrandMark } from './Brand'

interface Turnstile {
  render: (element: HTMLElement, options: {
    sitekey: string
    action: 'signup'
    size: 'flexible' | 'compact'
    callback: (token: string) => void
    'expired-callback': () => void
    'error-callback': () => void
    'timeout-callback': () => void
  }) => string
  remove: (widget: string) => void
}

declare global {
  interface Window { turnstile?: Turnstile }
}

let turnstileScript: Promise<Turnstile> | undefined

function loadChallenge(): Promise<Turnstile> {
  if (window.turnstile) return Promise.resolve(window.turnstile)
  if (!turnstileScript) {
    turnstileScript = new Promise<Turnstile>((resolve, reject) => {
      const script = document.createElement('script')
      script.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit'
      script.async = true
      const fail = () => {
        script.remove()
        turnstileScript = undefined
        reject(new Error('Verification could not be loaded.'))
      }
      const deadline = setTimeout(fail, 12_000)
      script.onload = () => {
        clearTimeout(deadline)
        if (window.turnstile) resolve(window.turnstile)
        else fail()
      }
      script.onerror = () => { clearTimeout(deadline); fail() }
      document.head.append(script)
    })
  }
  return turnstileScript
}

function Challenge({ onToken }: { onToken: (token: string) => void }) {
  const container = useRef<HTMLDivElement>(null)
  const [attempt, setAttempt] = useState(0)
  const [problem, setProblem] = useState('')
  const sitekey = import.meta.env.VITE_TURNSTILE_SITE_KEY as string | undefined

  useEffect(() => {
    if (!sitekey) return
    const lifetime = new AbortController()
    let widget: string | undefined
    const invalid = () => {
      if (lifetime.signal.aborted) return
      onToken('')
      setProblem('Verification needs to be restarted.')
    }
    void loadChallenge().then(api => {
      if (lifetime.signal.aborted || !container.current) return
      widget = api.render(container.current, {
        sitekey, action: 'signup', size: container.current.clientWidth < 300 ? 'compact' : 'flexible',
        callback: token => {
          if (!lifetime.signal.aborted) {
            setProblem('')
            onToken(token)
          }
        },
        'error-callback': invalid, 'expired-callback': invalid, 'timeout-callback': invalid,
      })
    }).catch(invalid)
    return () => {
      lifetime.abort()
      if (widget) window.turnstile?.remove(widget)
    }
  }, [attempt, onToken, sitekey])

  if (!sitekey) return <p role="alert">Registration is temporarily unavailable.</p>
  return <div className="rb-challenge">
    <div ref={container} aria-label="Account verification" />
    {problem && <div><p role="alert">{problem}</p><button className="rb-button" type="button"
      onClick={() => { setProblem(''); setAttempt(value => value + 1) }}>Retry verification</button></div>}
  </div>
}

export function AuthScreen({ onAccount }: { onAccount: (account: Account) => void }) {
  const [registering, setRegistering] = useState(false)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [email, setEmail] = useState('')
  const [token, setToken] = useState('')
  const [challenge, setChallenge] = useState(0)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const nameField = useRef<HTMLInputElement>(null)
  const acceptToken = useCallback((response: string) => setToken(response), [])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending || (registering && !token)) return
    setPending(true)
    setError('')
    try {
      const credentials = { username, password }
      const account = registering
        ? await workspaceApi.signUp({ ...credentials, email, turnstileToken: token })
        : await workspaceApi.signIn(credentials)
      onAccount(account)
    } catch (problem) {
      setError(errorMessage(problem))
      if (registering) {
        setToken('')
        setChallenge(value => value + 1)
      }
      nameField.current?.focus()
    } finally {
      setPending(false)
    }
  }

  const title = registering ? 'Create an account' : 'Sign in'
  return <main className="rb-auth">
    <div className="rb-auth-content">
      <BrandMark />
      <h1>{title}</h1>
      <form onSubmit={event => { void submit(event) }} aria-label={title}>
        <label>Username<input ref={nameField} value={username} onChange={event => setUsername(event.target.value)}
          autoComplete="username" autoCapitalize="none" required maxLength={150} /></label>
        {registering && <label>Email<input value={email} onChange={event => setEmail(event.target.value)}
          autoComplete="email" type="email" required maxLength={254} /></label>}
        <label>Password<input value={password} onChange={event => setPassword(event.target.value)} type="password"
          autoComplete={registering ? 'new-password' : 'current-password'} required maxLength={128} /></label>
        {registering && <Challenge key={challenge} onToken={acceptToken} />}
        {error && <p role="alert" className="rb-error">{error}</p>}
        <button className="rb-button rb-primary" type="submit" disabled={pending || (registering && !token)}>
          {pending ? (registering ? 'Creating account…' : 'Signing in…') : title}
        </button>
      </form>
      <button className="rb-text-button" type="button" disabled={pending} onClick={() => {
        setRegistering(!registering)
        setToken('')
        setError('')
      }}>{registering ? 'Already have an account? Sign in' : 'Create an account'}</button>
    </div>
  </main>
}
