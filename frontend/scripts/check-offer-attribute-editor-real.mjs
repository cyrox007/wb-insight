import assert from 'node:assert/strict'
import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, expect, request } from 'playwright/test'
import { preview } from 'vite'

const upstream = new URL(process.env.WB_OFFER_BROWSER_API)
assert.equal(upstream.hostname, '127.0.0.1', 'Стенд должен быть локальным')
const credentials = { email: process.env.WB_OFFER_QA_EMAIL, password: process.env.WB_OFFER_QA_PASSWORD }
assert.ok(credentials.email?.endsWith('@example.com') && credentials.password, 'Нужен синтетический продавец')
const evidence = process.env.WB_OFFER_EVIDENCE
if (evidence) await mkdir(evidence, { recursive: true })
const server = await preview({
  configFile: false,
  preview: { host: '127.0.0.1', port: 0, proxy: { '/api/': { target: upstream.origin, rewrite: p => p.slice(4) } } },
})
const origin = 'http://127.0.0.1:' + server.httpServer.address().port
let browser
let other
try {
  browser = await chromium.launch({ executablePath: process.env.WB_QA_BROWSER || undefined })
  const ctx = await browser.newContext({ viewport: { width: 390, height: 900 }, reducedMotion: 'reduce' })
  // Прокси Vite передаёт запросы неизменёнными; Playwright не подменяет ни одного ответа API.
  const external = []
  await ctx.route('**/*', route => {
    if (new URL(route.request().url()).origin === origin) return route.continue()
    external.push(new URL(route.request().url()).hostname)
    return route.abort()
  })
  const json = async (response, status) => {
    assert.equal(response.status(), status, new URL(response.url()).pathname + ': ' + response.status())
    return response.json()
  }
  const login = async api => json(await api.post(origin + '/api/auth/login', { data: credentials }), 200)
  await login(ctx.request) // Установить настоящий HttpOnly cookie для восстановления сессии Vue.
  other = await request.newContext()
  const { access_token } = await login(other)
  const api = async (method, path, data, status = 200) => json(
    await other.fetch(upstream.origin + path, { method, data, headers: { Authorization: 'Bearer ' + access_token } }), status,
  )
  const catalog = '/catalog/products'
  const title = 'Стендовый товар для проверки ТП'
  let parent = await api('POST', catalog, { kind: 'variable', title }, 201)
  const base = catalog + '/' + parent.id
  const addAttribute = (slug, allow) => api('POST', '/catalog/attributes', {
    slug, type: 'string', allow_offer_override: allow,
  }, 201)
  const allowed = await addAttribute('density', true)
  const forbidden = await addAttribute('material', false)
  for (const [attr, value] of [[allowed, '180'], [forbidden, 'Хлопок']]) {
    parent = await api('PUT', base + '/attributes/' + attr.id, { expected_version: parent.version, values: [value] })
  }
  const offer = await api('POST', base + '/offers', { sku: 'PIM11-A' }, 201)
  const sibling = await api('POST', base + '/offers', { sku: 'PIM11-B' }, 201)
  const offerPath = id => base + '/offers/' + id
  const attrPath = offerPath(offer.id) + '/attributes/' + allowed.id
  const write = (path, values, expected, status = 200) => api('PUT', path, {
    expected_version: expected, expected_product_version: parent.version, values,
  }, status)
  const reject = await write(offerPath(offer.id) + '/attributes/' + forbidden.id, ['Лён'], offer.version, 403)
  assert.equal(reject.error.code, 'OFFER_OVERRIDE_FORBIDDEN')
  const effective = async id => (await api('GET', offerPath(id) + '/effective-attributes')).items
  const siblingBefore = await effective(sibling.id)
  assert.deepEqual((await effective(offer.id)).find(row => row.attribute_id === allowed.id).value, '180')

  const page = await ctx.newPage()
  const puts = []
  page.on('request', req => {
    if (req.method() === 'PUT' && new URL(req.url()).pathname === '/api' + attrPath) puts.push(req.postDataJSON())
  })
  const open = async sku => page.getByRole('button', { name: 'Итоговые характеристики: ' + sku }).click()
  await page.goto(origin + '/dashboard/catalog')
  await page.getByRole('button', { name: 'Сведения о черновике: ' + title }).click()
  await page.getByRole('button', { name: 'Показать SKU' }).click()
  await open(offer.sku)
  const result = page.getByRole('region', { name: 'Итоговые характеристики ТП: ' + offer.sku })
  await expect(result).toContainText('180')
  await expect(result).toContainText('Наследуется от товара')
  const editor = page.getByRole('region', { name: 'Редактирование характеристик ТП: ' + offer.sku })
  const edit = () => editor.getByRole('button', { name: 'Изменить характеристику ТП' }).click()
  const selectAttribute = editor.getByRole('combobox', { name: 'Характеристика', exact: true })
  const pick = async () => {
    await selectAttribute.selectOption(allowed.id)
    await expect(editor.getByRole('group', { name: 'Индивидуальные значения ТП' })).toBeVisible()
  }
  const row = editor.getByLabel('Значение 1', { exact: true })
  const save = editor.getByRole('button', { name: 'Сохранить характеристику' })
  const reset = editor.getByRole('button', { name: 'Вернуть значение товара' })
  const nextWrite = () => page.waitForResponse(r => r.request().method() === 'PUT' && new URL(r.url()).pathname === '/api' + attrPath)
  await edit()
  await pick()
  await expect(selectAttribute.locator('option[value="' + forbidden.id + '"]')).toHaveCount(0)
  await editor.getByRole('button', { name: 'Добавить значение' }).click()
  await row.fill('220')
  let pending = nextWrite()
  await save.click()
  const saved = await json(await pending, 200)
  await expect(result).toContainText('220')

  // Отдельный HTTP-клиент сохраняет новую версию между открытым вводом и отправкой Vue.
  await row.fill('250')
  const updated = await write(attrPath, ['230'], saved.version)
  pending = nextWrite()
  await save.click()
  const conflict = await json(await pending, 409)
  assert.equal(conflict.error.code, 'VERSION_CONFLICT')
  assert.equal(puts.at(-1).expected_version, saved.version)
  await expect(row).toHaveValue('250')
  const count = puts.length
  await editor.getByRole('button', { name: 'Сверить с сервером' }).click()
  const comparison = editor.getByRole('group', { name: 'Сверка значений' })
  await expect(comparison).toContainText('230')
  await expect(comparison).toContainText('250')
  assert.equal(puts.length, count, 'Сверка не должна автоматически записывать локальное значение')
  if (evidence) await page.screenshot({ path: join(evidence, 'WB-TP-real-409.png') })

  await expect(reset).toBeDisabled()
  page.once('dialog', dialog => dialog.accept())
  await editor.getByRole('button', { name: 'Закрыть редактор характеристики' }).click()
  await edit()
  await pick()
  await expect(row).toHaveValue('230')
  pending = nextWrite()
  await reset.click()
  const cleared = await json(await pending, 200)
  assert.equal(cleared.version, updated.version + 1)
  await expect(result).toContainText('180')
  await expect(result).not.toContainText('250')
  assert.deepEqual(await api('GET', base), parent)
  const after = (await api('GET', base + '/offers')).items
  assert.deepEqual(after.find(o => o.id === sibling.id), sibling)
  assert.deepEqual(after.find(o => o.id === offer.id), { ...offer, version: cleared.version })
  assert.deepEqual(await effective(sibling.id), siblingBefore)
  assert.deepEqual(await effective(offer.id), siblingBefore)
  const history = (await api('GET', offerPath(offer.id) + '/revisions')).items
  assert.equal(history.length, 4, 'Создание и ровно три успешные записи; отказ и конфликт без ревизий')
  assert.deepEqual(external, [], 'Браузер не должен обращаться за пределы стенда')
  // Меняем действительные значения через отдельный HTTP-сеанс, а не только версию.
  const explicit = page.getByRole('region', { name: 'Характеристики ТП: ' + offer.sku, exact: true })
  await explicit.getByRole('button', { name: 'Показать характеристики ТП' }).click()
  await expect(explicit).toContainText('У предложения пока нет сохранённых характеристик')
  const browserIO = []
  page.on('request', req => {
    const url = new URL(req.url())
    if (url.pathname.startsWith('/api/catalog/')) browserIO.push([req.method(), url.pathname])
  })
  const retryPreparation = editor.getByRole('button', { name: 'Повторить загрузку редактора' })
  const reloadAfterChange = async (changed, verify) => {
    await selectAttribute.selectOption('')
    await changed()
    await selectAttribute.selectOption(allowed.id)
    await expect(retryPreparation).toBeVisible()
    const before = browserIO.length
    await retryPreparation.click()
    await verify()
    await expect(selectAttribute).toHaveValue(allowed.id)
    await expect(selectAttribute).toBeFocused()
    const recent = browserIO.slice(before)
    assert(recent.some(([method, path]) => method === 'GET' && path === '/api' + offerPath(offer.id) + '/effective-attributes'))
    assert(recent.some(([method, path]) => method === 'GET' && path === '/api' + offerPath(offer.id) + '/attributes'))
    assert(recent.every(([method, path]) => method === 'GET'
      && !path.includes(offerPath(sibling.id)) && path !== '/api' + catalog),
    'Повторная загрузка перечитывает только данные выбранного ТП и не записывает значения')
  }
  await reloadAfterChange(async () => {
    parent = await api('PUT', base + '/attributes/' + allowed.id, { expected_version: parent.version, values: ['190'] })
  }, async () => {
    await expect(editor).toContainText('Значение товара: 190')
    await expect(result).toContainText('190')
    await expect(result).not.toContainText('180')
    await expect(explicit).toContainText('У предложения пока нет сохранённых характеристик')
  })
  await reloadAfterChange(async () => {
    await write(attrPath, ['240'], cleared.version)
  }, async () => {
    await expect(row).toHaveValue('240')
    await expect(result).toContainText('240')
    await expect(explicit).toContainText('240')
  })
  assert.equal(puts.length, 3, 'Повторная загрузка не добавляет PUT')

  const outcome = { inherited: '180', forbidden: 403, override: 200, staleVersion: 409,
    localAfterConflict: '250', serverAfterConflict: '230', reset: 200, writesFromVue: puts.length,
    unchangedParentAndSiblingDuringSave: true, parentReload: '180 → 190', offerReload: '240', offerRevisionsBeforeReloadChecks: history.length, externalRequests: external.length }
  if (evidence) await writeFile(join(evidence, 'WB-TP-real-result.json'), JSON.stringify(outcome, null, 2) + '\n')
  console.log(JSON.stringify(outcome))
} finally {
  try { await other?.dispose(); await browser?.close() } finally { await server.close() }
}
