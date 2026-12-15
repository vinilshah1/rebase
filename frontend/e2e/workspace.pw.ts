import { expect, test, type Page, type WebSocketRoute } from '@playwright/test'
import { readFile } from 'node:fs/promises'

const password = 'Pomegranate-waterfall-83!'
type BrowserAccount = { username: string; name: string; value: string }

async function useAccount(page: Page, role: 'formatting' | 'owner' | 'editor' | 'recovery') {
  const path = process.env.REBASE_BROWSER_ACCOUNTS
  if (!path) throw new Error('Create browser fixture sessions as described in the README.')
  const accounts = JSON.parse(await readFile(path, 'utf8')) as Record<typeof role, BrowserAccount>
  const { username, name, value } = accounts[role]
  const url = process.env.REBASE_BROWSER_ORIGIN ?? 'https://localhost:8044'
  await page.context().addCookies([{ name, value, url, secure: true, httpOnly: true, sameSite: 'Lax' }])
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Your documents', exact: true, level: 1 })).toBeVisible()
  return username
}

async function challenge(page: Page, accepted = true) {
  await page.route('https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit', route => route.fulfill({
    contentType: 'application/javascript',
    body: `window.turnstile = {
      render(element, options) {
        if (options.action !== 'signup') throw Error('Unexpected challenge action');
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = 'Verify account';
        button.onclick = () => options.callback('browser-fixture-${accepted ? 'accepted' : 'rejected'}-' + crypto.randomUUID());
        element.replaceChildren(button);
        return 'browser-fixture';
      },
      remove() {}
    }`,
  }))
}

async function signup(page: Page, options: { testRejected?: boolean } = {}) {
  const username = `writer-${crypto.randomUUID().slice(0, 12)}`
  await challenge(page, !options.testRejected)
  await page.goto('/')
  await page.getByRole('button', { name: 'Create an account', exact: true }).click()
  const form = page.getByRole('form', { name: 'Create an account' })
  await form.getByLabel('Username').fill(username)
  await form.getByLabel('Email').fill(`${username}@example.test`)
  await form.getByLabel('Password').fill(password)
  const create = form.getByRole('button', { name: 'Create an account' })
  await expect(create).toBeDisabled()
  await form.getByRole('button', { name: 'Verify account' }).click()
  await create.click()
  if (options.testRejected) {
    await expect(form.getByRole('alert')).toContainText('Check the registration details and challenge')
    await expect(form.getByLabel('Username')).toHaveValue(username)
    await expect(create).toBeDisabled()
    await page.unroute('https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit')
    await challenge(page)
    await page.reload()
    await page.getByRole('button', { name: 'Create an account', exact: true }).click()
    await form.getByLabel('Username').fill(username)
    await form.getByLabel('Email').fill(`${username}@example.test`)
    await form.getByLabel('Password').fill(password)
    await form.getByRole('button', { name: 'Verify account' }).click()
    await create.click()
  }
  await expect(page.getByRole('heading', { name: 'Your documents', exact: true, level: 1 })).toBeVisible()
  return username
}

const dialog = (page: Page, name: string) => page.getByRole('dialog', { name, exact: true })
const editor = (page: Page) => page.getByRole('textbox', { name: 'Markdown editor' })
const filename = (page: Page, title: string) => page.locator('.rb-document-header').getByText(title, { exact: true })

async function more(page: Page, action: string) {
  await page.getByRole('button', { name: 'More document actions' }).click()
  await page.getByRole('button', { name: action, exact: true }).click()
}

async function createFolder(page: Page, name: string) {
  await page.getByRole('button', { name: 'New folder', exact: true }).click()
  const form = dialog(page, 'New folder')
  await form.getByLabel('Folder name').fill(name)
  await form.getByRole('button', { name: 'Create folder' }).click()
  await expect(page.getByRole('treeitem', { name, exact: true })).toBeVisible()
}

async function actions(page: Page, title: string, action: string) {
  const node = page.getByRole('treeitem', { name: title, exact: true })
  await node.hover()
  await node.getByRole('button', { name: `Actions for ${title}` }).click()
  await node.getByRole('button', { name: action, exact: true }).click()
}

async function createDocument(page: Page, title: string, folder?: string) {
  if (folder) await actions(page, folder, 'New document')
  else await page.getByRole('button', { name: 'New document', exact: true }).first().click()
  const form = dialog(page, 'New document')
  await form.getByLabel('Filename').fill(title)
  await form.getByRole('button', { name: 'Create document' }).click()
  await expect(filename(page, title)).toBeVisible()
  await expect(editor(page)).toBeVisible()
  return new URL(page.url()).pathname.split('/').at(-1)!
}

test('handles a rejected challenge, rate limiting, signup, logout and sign-in', async ({ page }) => {
  const username = await signup(page, { testRejected: true })
  await expect(page.getByRole('navigation').or(page.getByLabel('Workspace navigation'))).toBeVisible()
  await page.getByRole('button', { name: 'Settings' }).click()
  await page.getByRole('button', { name: 'Sign out' }).click()
  const form = page.getByRole('form', { name: 'Sign in' })
  await expect(form).toBeVisible()
  await form.getByLabel('Username').fill(username)
  await form.getByLabel('Password').fill(password)
  await page.route('**/api/v1/auth/login', route => route.fulfill({
    status: 429, json: { code: 'rate_limited', message: 'Too many attempts. Try again later.' },
  }), { times: 1 })
  await form.getByRole('button', { name: 'Sign in' }).click()
  await expect(form.getByRole('alert')).toContainText('Too many attempts')
  await expect(form.getByLabel('Username')).toHaveValue(username)
  await form.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('heading', { name: 'Your documents', exact: true, level: 1 })).toBeVisible()
})

test('creates, renames, moves, searches and deletes workspace items', async ({ page }) => {
  await signup(page)
  await createFolder(page, 'Notes')
  await createFolder(page, 'Research')
  await createDocument(page, 'Draft.md', 'Notes')
  await expect(page.locator('.rb-signature')).toBeVisible()
  await expect(editor(page)).toBeFocused()
  await expect(page.locator('.cm-cursor-primary')).toBeVisible()
  await page.keyboard.insertText('First line')
  await expect(page.locator('.rb-signature')).toHaveCount(0)
  await expect(editor(page)).toHaveText('First line')
  await page.keyboard.press('Enter')
  const caret = page.locator('.cm-cursor-primary')
  await expect(caret).toBeVisible()
  await expect(caret).toHaveCSS('border-left-width', '2px')
  await expect(page.locator('.cm-cursorLayer')).toHaveCSS('animation-duration', '0s')
  await page.keyboard.press('Backspace')
  await expect.poll(() => page.evaluate(() => window.dispatchEvent(new Event('beforeunload', { cancelable: true })))).toBe(true)
  await expect(page.getByText('All changes saved', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Your documents', exact: true }).click()
  await expect(page.locator('.rb-onboarding-lines')).toBeVisible()
  const initial = page.getByRole('treeitem', { name: 'Draft.md' })
  await expect(initial).toHaveAttribute('aria-level', '2')
  await initial.click()
  await expect(filename(page, 'Draft.md')).toBeVisible()
  await actions(page, 'Draft.md', 'Rename')
  const rename = dialog(page, 'Rename document')
  const nameField = rename.getByLabel('Filename')
  await expect(nameField).toBeFocused()
  expect(await nameField.evaluate((element: HTMLInputElement) => element.selectionEnd)).toBe(5)
  await nameField.fill('Protocol.md')
  await rename.getByRole('button', { name: 'Save name' }).click()
  await expect(filename(page, 'Protocol.md')).toBeVisible()

  await actions(page, 'Protocol.md', 'Move')
  const move = dialog(page, 'Move document')
  await move.getByLabel('Destination folder').selectOption({ label: 'Research' })
  await move.getByRole('button', { name: 'Move here' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByTitle('Research').first()).toBeVisible()
  await page.keyboard.press('Control+k')
  const search = dialog(page, 'Search')
  const query = search.getByRole('combobox')
  await expect(query).toBeFocused()
  await query.fill('protocol')
  await expect(search.getByRole('option')).toContainText('Research')
  await query.press('Enter')
  await expect(filename(page, 'Protocol.md')).toBeVisible()

  await actions(page, 'Research', 'Delete')
  const deleteFolder = dialog(page, 'Delete folder')
  await expect(deleteFolder.getByRole('button', { name: 'Cancel' })).toBeFocused()
  await deleteFolder.getByRole('button', { name: 'Delete folder' }).click()
  await expect(deleteFolder.getByRole('alert')).toBeVisible()
  await deleteFolder.getByRole('button', { name: 'Cancel' }).click()
  await actions(page, 'Protocol.md', 'Delete')
  const deleteDoc = dialog(page, 'Delete document')
  await expect(deleteDoc).toContainText('This removes access for everyone.')
  await deleteDoc.getByRole('button', { name: 'Delete document' }).click()
  await expect(page.getByRole('treeitem', { name: 'Protocol.md' })).toHaveCount(0)
  await actions(page, 'Research', 'Delete')
  await deleteFolder.getByRole('button', { name: 'Delete folder' }).click()
  await expect(page.getByRole('treeitem', { name: 'Research' })).toHaveCount(0)
})

test('shows a shared document without revealing its private folder', async ({ page, browser }) => {
  const owner = await signup(page)
  await createFolder(page, 'Private research')
  const id = await createDocument(page, 'Shared.md', 'Private research')
  const guestContext = await browser.newContext({ ignoreHTTPSErrors: true, baseURL: new URL(page.url()).origin })
  try {
    const guest = await guestContext.newPage()
    const viewer = await signup(guest)
    const lookup = await page.request.get(`/api/v1/users/lookup?username=${viewer}`)
    const csrf = await page.request.get('/api/v1/auth/csrf')
    const grant = await page.request.put(`/api/v1/documents/${id}/permissions/${(await lookup.json()).id}`, {
      headers: { Origin: new URL(page.url()).origin, 'X-CSRFToken': (await csrf.json()).csrfToken },
      data: { role: 'viewer' },
    })
    expect(grant.ok()).toBe(true)
    await guest.reload()
    const shared = guest.getByRole('region', { name: 'Shared with me' })
    await shared.getByRole('button', { name: new RegExp(`Shared.md.*${owner}.*viewer`) }).click()
    await expect(filename(guest, 'Shared.md')).toBeVisible()
    await expect(guest.getByText('Read only', { exact: true })).toBeVisible()
    await expect(guest.getByText('Private research', { exact: true })).toHaveCount(0)
    await expect(guest.getByRole('button', { name: 'Actions for Shared.md' })).toHaveCount(0)
  } finally {
    await guestContext.close()
  }
})

test('keeps one editor through source mode, preserves Markdown and rejects an oversized paste', async ({ page }) => {
  await useAccount(page, 'formatting')
  await createDocument(page, 'Writing.md')
  await expect(editor(page)).toHaveAttribute('contenteditable', 'true')
  const content = '# Notes\n\n*Keep markers* 🌿\n<b data-review="literal">Raw HTML</b>'
  await page.keyboard.insertText(content)
  await expect(page.getByText('All changes saved', { exact: true })).toBeVisible()
  await expect(page.locator('.rb-md-h1')).toContainText('# Notes')
  await expect(page.locator('b[data-review="literal"]')).toHaveCount(0)
  const originalEditor = await editor(page).elementHandle()
  await more(page, 'View source')
  await expect(page.locator('.rb-editor-source')).toBeVisible()
  expect(await editor(page).evaluate((node, original) => node === original, originalEditor)).toBe(true)
  await expect(page.locator('.rb-md-h1')).toHaveCount(0)
  await more(page, 'View live Markdown')
  await expect(page.locator('.rb-md-h1')).toBeVisible()
  await editor(page).focus()
  await page.keyboard.press('Control+End')
  await page.keyboard.insertText('z'.repeat(20_001))
  await expect(page.getByText('That edit could not be applied. Your draft is still available.')).toBeVisible()
  expect(await editor(page).locator('.cm-line').evaluateAll(lines => lines.map(line => line.textContent).join('\n'))).toBe(content)

  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'])
  await more(page, 'Copy Markdown')
  await expect(page.getByText('Copied', { exact: true })).toBeVisible()
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(content)
  await page.evaluate(() => {
    Object.defineProperty(navigator.clipboard, 'writeText', {
      value: () => Promise.reject(new DOMException('Clipboard access denied', 'NotAllowedError')),
    })
  })
  await more(page, 'Copy Markdown')
  await expect(page.getByText('Could not copy. Select and copy the Markdown, or download a copy.')).toBeVisible()
})

test('shares live edits and presence, then applies downgrade and revoked access', async ({ page, browser }) => {
  await useAccount(page, 'owner')
  await createDocument(page, 'Collaboration.md')
  const origin = new URL(page.url()).origin
  const peerContext = await browser.newContext({ baseURL: origin, ignoreHTTPSErrors: true })
  try {
    const peer = await peerContext.newPage()
    const username = await useAccount(peer, 'editor')
    let blockSubmissions = false
    await peer.routeWebSocket(url => url.pathname.startsWith('/ws/v2/documents/'), socket => {
      const toServer = socket.connectToServer()
      socket.onMessage(data => {
        if (typeof data === 'string' && JSON.parse(data).type === 'submit' && blockSubmissions) return
        toServer.send(data)
      })
    })
    const indicator = page.locator('.rb-sync-indicator')
    await expect(indicator).toHaveText('All changes saved')
    const indicatorRight = () => indicator.evaluate(element => element.getBoundingClientRect().right)
    const withoutPeer = await indicatorRight()
    await page.getByRole('button', { name: 'Share', exact: true }).click()
    const sharing = dialog(page, 'Share Collaboration.md')
    await sharing.getByLabel('Username').fill(username)
    await sharing.getByLabel('Access', { exact: true }).selectOption('editor')
    await sharing.getByRole('button', { name: 'Share', exact: true }).click()
    await expect(sharing.getByText('Access updated.')).toBeVisible()
    await sharing.getByRole('button', { name: 'Close dialog' }).click()
    await peer.reload()
    await peer.getByRole('region', { name: 'Shared with me' }).getByRole('button', { name: /Collaboration\.md/ }).click()
    await expect(editor(peer)).toHaveAttribute('contenteditable', 'true')
    await editor(page).focus()
    await page.keyboard.insertText('Shared note')
    await expect(editor(peer)).toContainText('Shared note')
    await editor(peer).focus()
    await peer.keyboard.press('Control+End')
    await peer.keyboard.insertText(' and reply')
    await expect(editor(page)).toContainText('Shared note and reply')
    await expect(page.getByRole('button', { name: '1 person in the document' })).toBeVisible()
    expect(await indicatorRight()).toBeLessThan(withoutPeer)

    blockSubmissions = true
    await editor(peer).focus()
    await peer.keyboard.press('Control+End')
    await peer.keyboard.insertText(' and a private draft')
    await expect(peer.getByText('Saving…', { exact: true })).toBeVisible()

    await page.getByRole('button', { name: 'Share', exact: true }).click()
    await sharing.getByLabel(`Role for ${username}`).selectOption('viewer')
    await expect(peer.getByText('Read only', { exact: true })).toBeVisible()
    await expect(editor(peer)).toHaveAttribute('contenteditable', 'false')
    await expect(editor(peer)).toContainText('and a private draft')
    await expect(editor(page)).not.toContainText('private draft')
    await sharing.getByRole('button', { name: `Remove access for ${username}` }).click()
    await expect(peer.getByText('Access removed', { exact: true })).toBeVisible()
    const exportEvent = peer.waitForEvent('download')
    await peer.getByRole('button', { name: 'Download local draft', exact: true }).click()
    const exported = await (await exportEvent).createReadStream()
    const chunks: Buffer[] = []
    for await (const chunk of exported) chunks.push(Buffer.from(chunk))
    expect(Buffer.concat(chunks).toString('utf8')).toBe('Shared note and reply and a private draft')
    await expect(editor(peer)).toHaveAttribute('contenteditable', 'false')
  } finally {
    await peerContext.close()
  }
})

test('exports a pending draft and recovers it after losing the socket in the same tab', async ({ page }) => {
  await useAccount(page, 'recovery')
  let blockSubmissions = true
  let activeSocket: WebSocketRoute | undefined
  await page.routeWebSocket(url => url.pathname.startsWith('/ws/v2/documents/'), socket => {
    activeSocket = socket
    const toServer = socket.connectToServer()
    socket.onMessage(data => {
      if (typeof data === 'string' && JSON.parse(data).type === 'submit' && blockSubmissions) return
      toServer.send(data)
    })
  })
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.getByRole('button', { name: 'Open navigation' })).toBeVisible()
  await createDocument(page, 'Draft.md')
  // Emulate the space remaining above a software keyboard.
  await page.setViewportSize({ width: 320, height: 350 })
  await expect(editor(page)).toHaveAttribute('contenteditable', 'true')
  await page.keyboard.insertText('Keep this draft')
  await expect(page.getByText('Saving…', { exact: true })).toBeVisible()
  expect(await page.evaluate(() => !window.dispatchEvent(new Event('beforeunload', { cancelable: true })))).toBe(true)

  const download = page.waitForEvent('download')
  await more(page, 'Download Markdown')
  const file = await download
  expect(file.suggestedFilename()).toBe('Draft.md')
  const stream = await file.createReadStream()
  const data: Buffer[] = []
  for await (const chunk of stream) data.push(Buffer.from(chunk))
  expect(Buffer.concat(data).toString('utf8')).toBe('Keep this draft')
  await expect(page.getByText(/The copy includes unsaved edits/)).toBeVisible()

  expect(activeSocket).toBeDefined()
  await activeSocket!.close({ code: 1013, reason: 'Simulated disconnect' })
  await expect(page.locator('.rb-draft-notice')).toHaveCount(0)
  blockSubmissions = false
  await expect(page.getByText('All changes saved', { exact: true })).toBeVisible()
  await expect(editor(page)).toContainText('Keep this draft')
  expect(await page.evaluate(() => window.dispatchEvent(new Event('beforeunload', { cancelable: true })))).toBe(true)
  await page.reload()
  // A fresh tab needs a new editing identity. The shared test IP can exhaust its
  // bucket, so allow one 12-second refill plus the reconnect delay.
  await expect(editor(page)).toContainText('Keep this draft', { timeout: 20_000 })
})

test('undoes a typed word including its first letter, then redoes it', async ({ page }) => {
  await useAccount(page, 'formatting')
  await createDocument(page, 'Word history.md')
  await expect(editor(page)).toHaveAttribute('contenteditable', 'true', { timeout: 20_000 })
  await editor(page).focus()
  await page.keyboard.type('word', { delay: 40 })
  await expect(editor(page)).toHaveText('word')
  await page.keyboard.press('Control+z')
  await expect(editor(page)).toHaveText('')
  await page.keyboard.press('Control+Shift+Z')
  await expect(editor(page)).toHaveText('word')
  await expect.poll(() => page.evaluate(() => window.dispatchEvent(new Event('beforeunload', { cancelable: true })))).toBe(true)
  await expect(page.getByText('All changes saved', { exact: true })).toBeVisible()
  await page.reload()
  await expect(editor(page)).toHaveText('word', { timeout: 20_000 })
})

test('keeps real Chromium IME composition intact across own receipts and a peer edit', async ({ page, browser }) => {
  test.setTimeout(75_000)
  await useAccount(page, 'owner')
  let incoming = 0
  await page.routeWebSocket(url => url.pathname.startsWith('/ws/v2/documents/'), socket => {
    const server = socket.connectToServer()
    server.onMessage(data => {
      if (typeof data === 'string' && JSON.parse(data).type === 'committed') incoming++
      socket.send(data)
    })
  })
  const title = `Composition-${crypto.randomUUID().slice(0, 8)}.md`
  await createDocument(page, title)
  await expect(editor(page)).toHaveAttribute('contenteditable', 'true', { timeout: 20_000 })
  const context = await browser.newContext({ baseURL: new URL(page.url()).origin, ignoreHTTPSErrors: true })
  try {
    const peer = await context.newPage()
    const username = await useAccount(peer, 'editor')
    await page.getByRole('button', { name: 'Share', exact: true }).click()
    const sharing = dialog(page, `Share ${title}`)
    await sharing.getByLabel('Username').fill(username)
    await sharing.getByLabel('Access', { exact: true }).selectOption('editor')
    await sharing.getByRole('button', { name: 'Share', exact: true }).click()
    await expect(sharing.getByText('Access updated.')).toBeVisible()
    await sharing.getByRole('button', { name: 'Close dialog' }).click()
    await peer.reload()
    await peer.getByRole('region', { name: 'Shared with me' }).getByRole('button', { name: new RegExp(title) }).click()
    await expect(editor(peer)).toHaveAttribute('contenteditable', 'true', { timeout: 20_000 })

    const cdp = await page.context().newCDPSession(page)
    await editor(page).focus()
    await cdp.send('Input.imeSetComposition', { text: 'に', selectionStart: 1, selectionEnd: 1 })
    await expect(editor(page)).toHaveText('に')
    await expect(editor(peer)).toHaveText('に')
    await expect(page.getByText('All changes saved', { exact: true })).toBeVisible()
    await cdp.send('Input.imeSetComposition', { text: '日本', selectionStart: 2, selectionEnd: 2 })
    await expect(editor(peer)).toHaveText('日本')
    await expect(page.getByText('All changes saved', { exact: true })).toBeVisible()

    const before = incoming
    await editor(peer).focus()
    await peer.keyboard.press('Control+Home')
    await peer.keyboard.insertText('!')
    await expect.poll(() => incoming).toBeGreaterThan(before)
    await expect(editor(page)).toHaveText('日本')
    await editor(page).focus()
    await cdp.send('Input.insertText', { text: '日本語' })
    await expect(editor(page)).toHaveText('!日本語')
    await expect(editor(peer)).toHaveText('!日本語')
    await page.keyboard.press('Control+z')
    await expect(editor(page)).toHaveText('!日本')
    await expect(editor(peer)).toHaveText('!日本')

    await editor(page).focus()
    await page.keyboard.press('Control+End')
    await page.keyboard.insertText('\nnext')
    const lines = (target: Page) => editor(target).locator('.cm-line')
    await expect(lines(peer)).toHaveText(['!日本', 'next'])
    await page.keyboard.press('Control+Home')
    await page.keyboard.press('Control+Alt+ArrowDown')
    await editor(peer).focus()
    await peer.keyboard.press('Control+Home')
    await peer.keyboard.insertText('>')
    await expect(lines(page)).toHaveText(['>!日本', 'next'])
    await editor(page).focus()
    await page.keyboard.insertText('x')
    await expect(lines(peer)).toHaveText(['x>!日本', 'xnext'])
    await page.keyboard.press('Control+z')
    await expect(lines(peer)).toHaveText(['>!日本', 'next'])
  } finally {
    await context.close()
  }
})

test('preserves the reading position, selection and history across interrupted chrome changes', async ({ page }) => {
  await useAccount(page, 'formatting')
  await createDocument(page, 'Continuity.md')
  await expect(editor(page)).toHaveAttribute('contenteditable', 'true', { timeout: 20_000 })
  const content = '# Title\n\n' + 'A paragraph to keep in view.\n\n'.repeat(120) + 'Last word'
  await page.keyboard.insertText(content)
  await page.keyboard.press('Control+End')
  await page.keyboard.press('Control+Shift+ArrowUp')
  await page.keyboard.press('Control+Shift+ArrowUp')
  await page.keyboard.press('Control+Shift+ArrowUp')
  const selected = () => page.evaluate(() => window.getSelection()?.toString())
  const selection = await selected()
  expect(selection).toContain('\n')
  const view = await editor(page).elementHandle()
  const position = () => page.locator('.cm-line').last().evaluate(node => {
    const { x, y } = node.getBoundingClientRect()
    return { x, y }
  })
  const anchor = await position()
  const share = page.getByRole('button', { name: 'Share', exact: true })
  await share.click()
  await expect(page.getByLabel('Username')).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(share).toBeFocused()
  await editor(page).focus()
  expect(await selected()).toBe(selection)
  expect(await position()).toEqual(anchor)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await more(page, 'View source')
  expect(await selected()).toBe(selection)
  await more(page, 'View live Markdown')
  expect(await selected()).toBe(selection)
  await page.getByRole('button', { name: 'Settings' }).click()
  await page.getByLabel('Theme').selectOption('Dark')
  await page.getByLabel('Writing typeface').selectOption('Serif')
  await page.keyboard.press('Escape')
  await expect(page.locator('.rb-editor.rb-editor-live')).toHaveCSS('font-family', /Newsreader/)
  await expect(page.locator('.rb-shell')).toHaveCSS('background-color', 'rgb(21, 21, 21)')
  for (const width of [1024, 390, 320]) {
    await page.setViewportSize({ width, height: 768 })
    const open = page.getByRole('button', { name: 'Open navigation' })
    await open.click()
    await expect(page.getByRole('button', { name: 'Close navigation' })).toBeFocused()
    const scrim = page.locator('.rb-sidebar-scrim')
    await scrim.hover({ position: { x: width - 12, y: 100 } })
    await page.mouse.down()
    await expect(scrim).toHaveCSS('background-color', 'rgba(0, 0, 0, 0.48)')
    await page.mouse.up()
    await expect(open).toBeFocused()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width)
  }
  await editor(page).focus()
  expect(await selected()).toBe(selection)
  expect(await editor(page).evaluate((node, original) => node === original, view)).toBe(true)
  await page.keyboard.insertText('Replacement')
  await page.keyboard.press('Control+z')
  await expect(editor(page)).toContainText('Last word')
  await page.keyboard.press('Control+Shift+Z')
  await expect(editor(page)).toContainText('Replacement')
  await expect.poll(() => page.evaluate(() => window.dispatchEvent(new Event('beforeunload', { cancelable: true })))).toBe(true)
  await expect(page.getByText('All changes saved', { exact: true })).toBeVisible()
  await page.reload()
  await expect(page.locator('html')).toHaveAttribute('data-face', 'Serif')
  await expect(page.locator('html')).toHaveAttribute('data-dark', 'true')
})
