import { expect, test, type Page } from '@playwright/test'

const password = 'Pomegranate-waterfall-83!'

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
  await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible()
  return new URL(page.url()).pathname.split('/').at(-1)!
}

test('handles a rejected challenge, rate limiting, signup, logout and sign-in', async ({ page }) => {
  const username = await signup(page, { testRejected: true })
  await expect(page.getByRole('navigation').or(page.getByLabel('Workspace navigation'))).toBeVisible()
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
  const initial = page.getByRole('treeitem', { name: 'Draft.md' })
  await expect(initial).toHaveAttribute('aria-level', '2')
  await actions(page, 'Draft.md', 'Rename')
  const rename = dialog(page, 'Rename document')
  const filename = rename.getByLabel('Filename')
  await expect(filename).toBeFocused()
  expect(await filename.evaluate((element: HTMLInputElement) => element.selectionEnd)).toBe(5)
  await filename.fill('Protocol.md')
  await rename.getByRole('button', { name: 'Save name' }).click()
  await expect(page.getByRole('heading', { name: 'Protocol.md' })).toBeVisible()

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
  await expect(page.getByRole('heading', { name: 'Protocol.md' })).toBeVisible()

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
    await expect(guest.getByRole('heading', { name: 'Shared.md' })).toBeVisible()
    await expect(guest.getByText('View only', { exact: true })).toBeVisible()
    await expect(guest.getByText('Private research', { exact: true })).toHaveCount(0)
    await expect(guest.getByRole('button', { name: 'Actions for Shared.md' })).toHaveCount(0)
  } finally {
    await guestContext.close()
  }
})
