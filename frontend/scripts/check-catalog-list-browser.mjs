import assert from 'node:assert/strict'
import { chromium, expect } from 'playwright/test'
import { preview } from 'vite'

const server = await preview({ configFile: false, preview: { host: '127.0.0.1', port: 0 } })
const origin = 'http://127.0.0.1:' + server.httpServer.address().port
const path = '/dashboard/catalog'
let browser
try {
  browser = await chromium.launch({ executablePath: process.env.WB_QA_BROWSER || undefined })
  for (const width of [360, 390, 768, 1280, 1440]) {
    const context = await browser.newContext({ viewport: { width, height: 900 }, reducedMotion: 'reduce' })
    try {
      const seen = []
      const unexpected = []
      const detailCalls = []
      const createCalls = []
      const offerCalls = []
      const axisCalls = []
      const emptyAxisCalls = []
      const attributeCalls = []
      const emptyAttributeCalls = []
      const offerAttributeCalls = []
      const offerHistoryCalls = []
      const historyCalls = []
      const activationPreviewCalls = []
      const archivePreviewCalls = []
      const deletePreviewCalls = []
      const archiveWrites = []
      const restoreWrites = []
      const restoreDetails = []
      let restoreVersion = 5
      let restored = false
      let archived = false
      let created = false
      let editorDraftVersion = 1
      let editorChanges = {}
      const editCalls = []
      const groupPreviewCalls = []
      const bundleCreateCalls = []
      const bundleEditCalls = []
      const bundleHistoryCalls = []
      const bundleDrafts = new Map()
      const groupCreateCalls = []
      const groupEditCalls = []
      let createdGroup = null
      const canOpenDraft = [360, 390, 768].includes(width)
      let releaseDetail
      let releaseOffers
      const pendingOffers = new Promise(resolve => { releaseOffers = resolve })
      const pendingDetail = new Promise(resolve => { releaseDetail = resolve })
      await context.route('**/*', async route => {
        const request = route.request()
        const url = new URL(request.url())
        if (url.origin !== origin) return route.abort()
        if (!url.pathname.startsWith('/api/')) return route.continue()
        const endpoint = request.method() + ' ' + url.pathname
        if (endpoint === 'POST /api/auth/refresh') {
          return route.fulfill({ json: {
            access_token: 'local-fixture',
            user: { id: 'seller-1', roles: ['user'], full_name: 'Продавец' },
          } })
        }
        if (endpoint === 'GET /api/dashboard/profile/') {
          return route.fulfill({ json: { tokens: [], capabilities: { catalog_list: true, catalog_write: canOpenDraft } } })
        }
        if (endpoint.startsWith('GET /api/dashboard/')) return route.fulfill({ json: { stats: {} } })
        if (endpoint === 'POST /api/catalog/products') {
          const data = request.postDataJSON()
          if (width === 768 && ['fixed_bundle', 'variable_bundle'].includes(data.kind)) {
            bundleCreateCalls.push(data)
            const draft = { ...data, id: `new-${data.kind}`, status: 'draft', version: 1 }
            bundleDrafts.set(draft.id, draft)
            return route.fulfill({ status: 201, json: draft })
          }
          if (width === 768 && data.kind === 'variable') {
            groupCreateCalls.push(data)
            createdGroup = { ...data, id: 'new-group', status: 'draft', version: 1 }
            return route.fulfill({ status: 201, json: createdGroup })
          }
          createCalls.push(data)
          if (width === 768) {
            created = true // The API saved the draft, but the browser never received its response.
            return route.abort('failed')
          }
          if (width === 390) {
            return route.fulfill({ status: 422, json: { detail: [{ loc: ['body', 'brand'] }] } })
          }
          if (width !== 360) { unexpected.push(endpoint); return route.fulfill({ status: 403 }) }
          created = true
          return route.fulfill({ status: 201, json: { ...data, id: 'new-simple', status: 'draft' } })
        }
        if (endpoint === 'GET /api/catalog/products') {
          const params = Object.fromEntries(url.searchParams)
          seen.push(params)
          const second = params.offset === '30'
          const filtered = Boolean(params.q)
          const name = second ? 'Товар со второй страницы' : 'А'.repeat(255)
          if (!filtered && params.status === 'archived') {
            const fixtureId = width === 360 ? 'new-simple' : 'archived-simple'
            const present = width === 360 ? archived : [390, 1280].includes(width) && !restored
            return route.fulfill({ json: {
              items: present ? [
                { id: fixtureId, title: 'Архивный товар стенда', kind: 'simple', status: 'archived', version: restoreVersion },
                { id: 'archived-group', title: 'Архивная группа', kind: 'variable', status: 'archived', version: 5 },
              ] : [],
              offset: Number(params.offset), limit: 30, has_more: false,
            } })
          }
          return route.fulfill({ json: {
            items: filtered ? [] : [{ id: second ? 'second' : 'first', title: name, kind: width === 768 && second ? 'variable' : 'simple', status: 'draft' }, ...(created && !archived && !second ? [{ id: 'new-simple', title: createCalls[0].title, kind: 'simple', status: 'draft' }] : []), ...(createdGroup && !second ? [createdGroup] : []), ...(!second ? bundleDrafts.values() : [])],
            offset: Number(params.offset), limit: 30, has_more: !second && !filtered,
          } })
        }
        const bundleHistoryMatch = url.pathname.match(/^\/api\/catalog\/products\/([^/]+)\/revisions$/)
        const bundleForHistory = bundleDrafts.get(bundleHistoryMatch?.[1])
        if (width === 768 && bundleForHistory && request.method() === 'GET') {
          bundleHistoryCalls.push([bundleForHistory.id, Object.fromEntries(url.searchParams)])
          return route.fulfill({ json: {
            items: [
              { version: 2, action: 'edit', snapshot: { title: bundleForHistory.title } },
              { version: 1, action: 'create', snapshot: { title: bundleForHistory.title.replace('после правки', 'стенда') } },
            ],
            offset: 0, limit: 30, has_more: false,
          } })
        }
        const bundle = bundleDrafts.get(url.pathname.split('/').at(-1))
        if (width === 768 && bundle && request.method() === 'GET') {
          return route.fulfill({ json: bundle })
        }
        if (width === 768 && bundle && request.method() === 'PATCH') {
          const data = request.postDataJSON()
          bundleEditCalls.push([bundle.id, data])
          const updated = { ...bundle, title: data.title, version: bundle.version + 1 }
          bundleDrafts.set(bundle.id, updated)
          return route.fulfill({ json: updated })
        }
        if (width === 768 && endpoint === 'PATCH /api/catalog/products/new-group') {
          const data = request.postDataJSON()
          groupEditCalls.push(data)
          if (groupEditCalls.length === 1) {
            createdGroup = { ...createdGroup, version: 2, manufacturer: 'Изготовитель с сервера' }
            return route.fulfill({ status: 409, json: { code: 'VERSION_CONFLICT' } })
          }
          createdGroup = { ...createdGroup, title: data.title, version: 3 }
          return route.fulfill({ json: createdGroup })
        }
        if (width === 768 && endpoint === 'GET /api/catalog/products/new-group') {
          return route.fulfill({ json: createdGroup })
        }
        if (endpoint === 'PATCH /api/catalog/products/new-simple' && width === 360) {
          const data = request.postDataJSON()
          editCalls.push(data)
          if (editCalls.length === 1) {
            editorDraftVersion = 2
            editorChanges = { brand: 'Бренд с сервера', description: 'Актуальное описание' }
            return route.fulfill({ status: 409, json: { code: 'VERSION_CONFLICT' } })
          }
          editorDraftVersion = 3
          editorChanges = { ...editorChanges, brand: data.brand }
          return route.fulfill({
            json: { id: 'new-simple', status: 'draft', ...createCalls[0], ...editorChanges, version: editorDraftVersion },
          })
        }
        if (width === 768 && endpoint === 'GET /api/catalog/products/new-group/attributes') {
          emptyAttributeCalls.push(Object.fromEntries(url.searchParams))
          return route.fulfill({ json: { items: [], offset: 0, limit: 30, has_more: false } })
        }
        if ((width === 768 && endpoint === 'GET /api/catalog/products/second/attributes')
          || (width === 360 && endpoint === 'GET /api/catalog/products/first/attributes')) {
          const params = Object.fromEntries(url.searchParams)
          attributeCalls.push(params)
          if (width === 768 && attributeCalls.length === 1) return route.fulfill({ status: 503 })
          const offset = Number(params.offset)
          const attribute = (slug, type, value, extra = {}) => ({
            attribute_id: 'internal-attribute-' + slug, slug, type, value, position: 0, unit: null,
            multiple: false, ...extra,
          })
          const items = offset === 0 ? [
            attribute('material', 'enum', { id: 'internal-option-oak', label: 'Дуб' }, { multiple: true }),
            attribute('material', 'enum', { id: 'internal-option-birch', label: 'Берёза' }, { multiple: true, position: 1 }),
            attribute('weight', 'number', '123456789012345678901234.56789012', { unit: 'кг' }),
            attribute('delicate', 'boolean', false),
            ...Array.from({ length: 26 }, (_, i) => attribute('tag-' + i, 'string', 'Признак ' + i)),
          ] : [attribute('first-stock', 'date', '2026-02-28'), attribute('paint', 'color', '#Aa1234')]
          return route.fulfill({ json: { items, offset, limit: 30, has_more: offset === 0 } })
        }
        if (width === 768 && endpoint === 'GET /api/catalog/products/new-group/variant-axes') {
          emptyAxisCalls.push(Object.fromEntries(url.searchParams))
          return route.fulfill({ json: { items: [], offset: 0, limit: 30, has_more: false } })
        }
        if (width === 768 && endpoint === 'GET /api/catalog/products/second/variant-axes') {
          const params = Object.fromEntries(url.searchParams)
          axisCalls.push(params)
          const offset = Number(params.offset)
          const items = offset === 0
            ? Array.from({ length: 30 }, (_, position) => ({
                attribute_id: 'private-axis-id-' + position, position, slug: 'color-' + position,
                type: 'enum', unit: null, allow_custom: false,
              }))
            : [{ attribute_id: 'private-axis-id-30', position: 30, slug: 'length-mm',
                type: 'number', unit: 'мм', allow_custom: true }]
          return route.fulfill({ json: { items, offset, limit: 30, has_more: offset === 0 } })
        }
        if (width === 768 && endpoint === 'GET /api/catalog/products/second/offers') {
          offerCalls.push(Object.fromEntries(url.searchParams))
          if (offerCalls.length === 1) {
            await pendingOffers
            return route.fulfill({ json: { items: [{ id: 'stale', product_id: 'second', sku: 'STALE', status: 'draft' }] } })
          }
          if (offerCalls.length === 2) return route.fulfill({ status: 403 })
          return route.fulfill({ json: {
            items: [
              { id: 'group-offer-1', product_id: 'second', sku: 'GROUP-SKU-1', status: 'draft' },
              { id: 'group-offer-2', product_id: 'second', sku: 'GROUP-SKU-2', status: 'draft' },
            ],
            offset: 0, limit: 30, has_more: false,
          } })
        }
        if (endpoint === 'GET /api/catalog/products/first/offers') {
          const params = Object.fromEntries(url.searchParams)
          offerCalls.push(params)
          if (offerCalls.length === 1) return route.fulfill({ status: 503 })
          return route.fulfill({ json: {
            items: params.offset === '0' ? [{ id: 'offer-1', product_id: 'first', sku: 'SKU-' + 'Я'.repeat(124), status: 'draft' }] : [],
            offset: Number(params.offset), limit: 30, has_more: params.offset === '0',
          } })
        }
        if (width === 360 && endpoint === 'GET /api/catalog/products/first/offers/offer-1/attributes') {
          offerAttributeCalls.push({ offer: 'simple', ...Object.fromEntries(url.searchParams) })
          if (offerAttributeCalls.length === 1) return route.fulfill({ status: 503 })
          return route.fulfill({ json: { items: [
            { attribute_id: 'private-offer-attribute', slug: 'вес-ТП', type: 'number', unit: 'кг',
              multiple: false, position: 0, value: '19.50000001' },
          ], limit: 30, offset: 0, has_more: false } })
        }
        if (width === 768 && /^GET \/api\/catalog\/products\/second\/offers\/group-offer-[12]\/attributes$/.test(endpoint)) {
          const offer = url.pathname.split('/').at(-2)
          const pageOffset = Number(url.searchParams.get('offset'))
          offerAttributeCalls.push({ offer, ...Object.fromEntries(url.searchParams) })
          const items = offer === 'group-offer-2' ? [] : pageOffset === 0
            ? Array.from({ length: 30 }, (_, position) => ({
              attribute_id: 'private-group-attribute', slug: 'материал-ТП', type: 'enum', unit: null,
              multiple: true, position, value: { id: 'private-group-option-' + position, label: 'Шпон ' + position },
            }))
            : [{ attribute_id: 'private-flag', slug: 'хрупкий-ТП', type: 'boolean', unit: null,
              multiple: false, position: 0, value: false }]
          return route.fulfill({ json: { items, limit: 30, offset: pageOffset, has_more: items.length === 30 } })
        }
        if (width === 768 && endpoint === 'GET /api/catalog/products/second/offers/group-offer-1/revisions') {
          offerHistoryCalls.push(Object.fromEntries(url.searchParams))
          return route.fulfill({ json: {
            items: [
              { version: 2, action: 'edit', snapshot: { sku: 'GROUP-SKU-1', sku_normalized: 'DO-NOT-SHOW-GROUP' } },
              { version: 1, action: 'create', snapshot: { sku: 'ORIGINAL-GROUP-SKU' } },
            ],
            offset: 0, limit: 30, has_more: false,
          } })
        }
        if (width === 360 && endpoint === 'GET /api/catalog/products/first/offers/offer-1/revisions') {
          const params = Object.fromEntries(url.searchParams)
          offerHistoryCalls.push(params)
          if (offerHistoryCalls.length === 1) return route.fulfill({ status: 503 })
          const first = params.offset === '0'
          return route.fulfill({ json: {
            items: [first
              ? { version: 31, action: 'edit', created_at: '2026-01-02T10:00:00Z', snapshot: { sku: 'CURRENT-SKU', sku_normalized: 'DO-NOT-SHOW', status: 'draft' } }
              : { version: 1, action: 'create', snapshot: { sku: 'ORIGINAL-SKU', status: 'draft' } }],
            offset: Number(params.offset), limit: 30, has_more: first,
          } })
        }
        if (width === 768 && endpoint === 'GET /api/catalog/products/second/revisions') {
          historyCalls.push(Object.fromEntries(url.searchParams))
          return route.fulfill({ json: {
            items: [
              { version: 2, action: 'edit', snapshot: { title: 'Группа после правки' }, request_id: 'GROUP-INTERNAL-ID' },
              { version: 1, action: 'create', snapshot: { title: 'Группа до правки' } },
            ],
            offset: 0, limit: 30, has_more: false,
          } })
        }
        if (endpoint === 'GET /api/catalog/products/first/revisions') {
          const params = Object.fromEntries(url.searchParams)
          historyCalls.push(params)
          if (width !== 360) return route.fulfill({ status: 403 })
          const first = params.offset === '0'
          return route.fulfill({ json: {
            items: first ? [
              { version: 35, action: 'edit', created_at: '2026-01-02T10:00:00Z', snapshot: { title: 'Я'.repeat(250) }, request_id: 'internal-id-123' },
              { version: 34, action: 'future_action', snapshot: {} },
            ] : [{ version: 1, action: 'create', snapshot: { title: 'Первое название' } }],
            offset: Number(params.offset), limit: 30, has_more: first,
          } })
        }
        if (width === 768 && endpoint === 'GET /api/catalog/products/second/activation-preview') {
          groupPreviewCalls.push(endpoint)
          const attempt = groupPreviewCalls.length
          return route.fulfill({ json: {
            product_id: 'second', product_version: attempt === 1 ? 2 : 1,
            kind: attempt === 2 ? 'simple' : 'variable',
            ready_for_local_activation: false, marketplace_operation_performed: false,
            offers_by_status: { draft: 2, active: 0, archived: 0, deleted: 0 },
            offers_snapshot: [{ id: 'group-preview-internal', version: 1 }],
            issues: [
              { code: 'DUPLICATE_VARIANT_COMBINATION', message: 'Повтор сочетания SKU-1 и SKU-2' },
              { code: 'MISSING_AXIS_VALUE', message: 'Не выбрана ось для SKU-3' },
            ],
          } })
        }
        if (width === 360 && endpoint === 'GET /api/catalog/products/first/activation-preview') {
          activationPreviewCalls.push(endpoint)
          const version = activationPreviewCalls.length === 1 ? 2 : 1
          const ready = activationPreviewCalls.length === 3
          return route.fulfill({ json: {
            product_id: 'first', product_version: version, kind: 'simple',
            ready_for_local_activation: ready, marketplace_operation_performed: false,
            offers_by_status: { draft: ready ? 1 : 0, active: 0, archived: 0, deleted: 0 },
            offers_snapshot: ready ? [{ id: 'hidden-offer-id', version: 3 }] : [],
            issues: ready ? [] : [{ code: 'OFFER_COUNT_INVALID', message: 'Нужно ровно одно предложение-черновик' }],
          } })
        }
        if (width === 360 && endpoint === 'GET /api/catalog/products/first/preview-delete') {
          deletePreviewCalls.push(endpoint)
          const attempt = deletePreviewCalls.length
          if (attempt === 1) return route.fulfill({ status: 503 })
          return route.fulfill({ json: {
            product_id: 'first', product_version: attempt === 2 ? 2 : 1,
            offers_by_status: { draft: 1, active: 0, archived: 0, deleted: 2 },
            product_revisions: 4, offer_revisions: 3, unchecked_dependencies: ['marketplace_bindings', 'bundles'],
            marketplace_sales_checked: false, blockers: ['PRIOR_LOCAL_ACTIVATION', 'LOCAL_OFFER_DEPENDENCIES', 'DEPENDENCIES_UNVERIFIED'],
            soft_delete_allowed: true, soft_delete_effect: 'LOCAL_ONLY', hard_delete_allowed: false,
          } })
        }
        if (endpoint === 'GET /api/catalog/products/first/archive-preview') {
          archivePreviewCalls.push(endpoint)
          if (width !== 360) return route.fulfill({ status: 403 })
          if (archivePreviewCalls.length === 1) return route.fulfill({ status: 503 })
          return route.fulfill({ json: {
            product_id: 'first', product_version: archivePreviewCalls.length === 2 ? 2 : 1,
            offers_by_status: { draft: 1, active: 0, archived: 0, deleted: 2 },
            product_revisions: 4, offer_revisions: 3,
            unchecked_dependencies: ['marketplace_bindings', 'bundles'],
            marketplace_sales_checked: false,
          } })
        }
        if (width === 360 && endpoint === 'GET /api/catalog/products/new-simple/archive-preview') {
          return route.fulfill({ json: {
            product_id: 'new-simple', product_version: editorDraftVersion,
            offers_by_status: { draft: 1, active: 0, archived: 0, deleted: 0 },
            product_revisions: 3, offer_revisions: 0,
            unchecked_dependencies: ['marketplace_bindings'], marketplace_sales_checked: false,
          } })
        }
        if (width === 360 && endpoint === 'POST /api/catalog/products/new-simple/archive') {
          archiveWrites.push(request.postDataJSON())
          if (archiveWrites.length === 1) {
            editorDraftVersion = 4
            return route.fulfill({ status: 409, json: { code: 'VERSION_CONFLICT' } })
          }
          archived = true
          return route.fulfill({ json: {
            id: 'new-simple', version: 5, status: 'archived', marketplace_operation_performed: false,
          } })
        }
        if (endpoint === 'GET /api/catalog/products/archived-simple'
            || (archived && endpoint === 'GET /api/catalog/products/new-simple')) {
          const id = url.pathname.split('/').at(-1)
          restoreDetails.push(id)
          return route.fulfill({ json: {
            id, title: 'Архивный товар стенда', kind: 'simple', status: 'archived', version: restoreVersion,
            description: 'Локальный товар', brand: null, manufacturer: null,
          } })
        }
        if (/^POST \/api\/catalog\/products\/(new-simple|archived-simple)\/restore$/.test(endpoint)) {
          restoreWrites.push(request.postDataJSON())
          if (width === 360 && restoreWrites.length === 1) {
            restoreVersion += 1
            return route.fulfill({ status: 409, json: { error: { code: 'VERSION_CONFLICT' } } })
          }
          restored = true
          archived = false
          if (width === 390) return route.abort('failed') // The API committed, but its response was lost.
          if (width === 360) return route.fulfill({ json: {
            id: 'new-simple', title: 'Архивный товар стенда', kind: 'simple', status: 'draft', version: restoreVersion + 1,
          } })
        }
        if (endpoint.startsWith('GET /api/catalog/products/')) {
          const id = url.pathname.split('/').at(-1)
          detailCalls.push(id)
          if (width === 390) return route.fulfill({ status: 403 })
          if (id === 'new-simple' && created) return route.fulfill({ json: { id, status: 'draft', ...createCalls[0], ...editorChanges, version: editorDraftVersion } })
          if (width === 768 && id === 'first') await pendingDetail
          return route.fulfill({ json: {
            id, kind: width === 768 && id === 'second' ? 'variable' : 'simple', status: 'draft', version: 1, description: 'Описание ' + id, brand: 'Бренд стенда', manufacturer: null,
          } })
        }
        unexpected.push(endpoint)
        return route.fulfill({ status: 501 })
      })
      const page = await context.newPage()
      await page.goto(origin + '/dashboard')
      const link = page.getByRole('link', { name: 'Товары', exact: true })
      await expect(link).toBeVisible()
      await link.press('Enter')
      await expect(page).toHaveURL(origin + path)
      const list = page.getByRole('list', { name: 'Список товаров' })
      await expect(list).toContainText('А'.repeat(255))
      assert.equal(await page.evaluate(() => window.innerWidth), width)
      assert.equal(await page.evaluate(() => {
        const root = document.documentElement
        return Math.max(0, root.scrollWidth - root.clientWidth)
      }), 0)
      assert.equal(await list.evaluate(element => element.scrollWidth - element.clientWidth), 0)
      const detailsButton = page.getByRole('button', { name: 'Сведения о черновике: ' + 'А'.repeat(255) })
      assert.deepEqual(detailCalls, [])
      if (canOpenDraft) {
        await detailsButton.press('Enter')
        await expect(detailsButton).toHaveAttribute('aria-expanded', 'true')
        await expect(detailsButton).toBeFocused()
        assert.ok(await detailsButton.evaluate(element => element.matches(':focus-visible')))
        if (width === 360) {
          await expect(page.getByText('Описание first', { exact: true })).toBeVisible()
          await expect(page.getByText('Бренд стенда', { exact: true })).toBeVisible()
          const activation = page.getByRole('region', { name: 'Готовность к локальной активации' })
          const check = activation.getByRole('button', { name: 'Проверить готовность' })
          await expect(check).toBeVisible()
          assert.deepEqual(activationPreviewCalls, [])
          await check.press('Enter')
          await expect(activation.getByRole('status')).toContainText('Черновик изменился')
          await expect(activation.getByRole('list')).toHaveCount(0)
          await check.press('Enter')
          await expect(activation.getByRole('status')).toContainText('пока не готов')
          await expect(activation.getByRole('list')).toContainText('Нужно ровно одно предложение-черновик')
          const refreshActivation = activation.getByRole('button', { name: 'Обновить проверку готовности' })
          await refreshActivation.press('Enter')
          await expect(activation.getByRole('status')).toContainText('готов к локальной активации')
          await expect(activation.getByRole('list')).toHaveCount(0)
          await expect(activation.getByRole('button')).toHaveCount(1)
          await expect(activation).not.toContainText('hidden-offer-id')
          await expect(refreshActivation).toBeFocused()
          assert.equal(activationPreviewCalls.length, 3)
          assert.deepEqual(archiveWrites, [])
          const archive = page.getByRole('region', { name: 'Предварительная проверка архива' })
          const archiveButton = archive.getByRole('button', { name: 'Проверить перед архивированием' })
          assert.deepEqual(archivePreviewCalls, [])
          await archiveButton.press('Enter')
          await expect(activation.getByRole('status')).toHaveCount(0) // The two preview results cannot mix.
          await expect(archive.getByRole('status')).toContainText('Попробуйте ещё раз')
          await archiveButton.press('Enter')
          await expect(archive.getByRole('status')).toContainText('Черновик изменился')
          await expect(archive.getByText('Данные о продажах на площадках не проверены.')).toHaveCount(0)
          await archiveButton.press('Enter')
          await expect(archive).toContainText('1 / 0 / 0 / 2')
          await expect(archive).toContainText('Привязки к площадкам, Комплекты')
          await expect(archive).toContainText('Данные о продажах на площадках не проверены.')
          await expect(archive.getByRole('button', { name: 'Обновить проверку архива' })).toBeFocused()
          assert.equal(await archive.evaluate(node => node.scrollWidth - node.clientWidth), 0)
          assert.equal(archivePreviewCalls.length, 3)
          assert.deepEqual(deletePreviewCalls, [])
          const deletion = page.getByRole('region', { name: 'Предварительная проверка удаления' })
          const checkDelete = deletion.getByRole('button', { name: 'Проверить перед удалением' })
          await expect(checkDelete).toBeVisible()
          await checkDelete.press('Enter')
          await expect(deletion.getByRole('status')).toContainText('Попробуйте ещё раз')
          await expect(archive.getByText('Данные о продажах на площадках не проверены.')).toHaveCount(0)
          await checkDelete.press('Enter')
          await expect(deletion.getByRole('status')).toContainText('Черновик изменился')
          await expect(deletion.getByRole('list')).toHaveCount(0)
          await checkDelete.press('Enter')
          await expect(deletion).toContainText('Черновик не удалён')
          await expect(deletion).toContainText('1 / 0 / 0 / 2')
          await expect(deletion.getByRole('list')).toContainText('Черновик ранее активировался')
          await expect(deletion.getByRole('list')).toContainText('Есть локальные предложения или их история')
          await expect(deletion.getByRole('list')).toContainText('Не все зависимости проверены')
          await expect(deletion).toContainText('Привязки к площадкам, Комплекты')
          await expect(deletion).toContainText('Данные о продажах на площадках не проверены.')
          await expect(deletion.getByRole('button', { name: 'Обновить проверку удаления' })).toBeFocused()
          await expect(deletion.getByRole('button')).toHaveCount(1)
          assert.deepEqual(archiveWrites, [])
          assert.equal(deletePreviewCalls.length, 3)
          const mobileAttrs = page.getByRole('region', { name: 'Характеристики карточки' })
          assert.deepEqual(attributeCalls, [])
          await mobileAttrs.getByRole('button', { name: 'Показать характеристики' }).press('Enter')
          await expect(mobileAttrs.getByText('123456789012345678901234,56789012 кг', { exact: true })).toBeVisible()
          await expect(mobileAttrs).toBeFocused()
          assert.equal(await mobileAttrs.evaluate(node => node.scrollWidth - node.clientWidth), 0)
          assert.deepEqual(attributeCalls, [{ limit: '30', offset: '0' }])

          const offers = page.getByRole('region', { name: 'Торговые предложения черновика' })
          const offerNav = offers.getByRole('navigation', { name: 'Страницы предложений' })
          assert.deepEqual(offerCalls, []) // Expanding product metadata does not fetch offers.
          await offers.getByRole('button', { name: 'Показать SKU' }).press('Enter')
          await expect(offers.getByText('Не удалось загрузить предложения')).toBeVisible()
          await expect(offers).toBeFocused()
          await offers.getByRole('button', { name: 'Повторить' }).press('Enter')
          await expect(offers.getByRole('list', { name: 'SKU предложений' })).toContainText('SKU: SKU-' + 'Я'.repeat(124))
          const offerAttrs = offers.getByRole('region', { name: 'Характеристики ТП: SKU-' + 'Я'.repeat(124), exact: true })
          const openOfferAttrs = offerAttrs.getByRole('button', { name: 'Показать характеристики ТП', exact: true })
          await expect(openOfferAttrs).toBeVisible()
          assert.deepEqual(offerAttributeCalls, [])
          await openOfferAttrs.press('Enter')
          await expect(offerAttrs.getByText('Не удалось загрузить характеристики ТП')).toBeVisible()
          await expect(offerAttrs).toBeFocused()
          await offerAttrs.getByRole('button', { name: 'Повторить' }).press('Enter')
          await expect(offerAttrs.getByText('19,50000001 кг', { exact: true })).toBeVisible()
          await expect(offerAttrs).not.toContainText(/private-offer-attribute|123456789012345678901234/)
          await expect(mobileAttrs).not.toContainText('вес-ТП')
          assert.deepEqual(offerAttributeCalls, Array.from({ length: 2 }, () => ({ offer: 'simple', limit: '30', offset: '0' })))
          await expect(offerAttrs).toBeFocused()
          assert.equal(await offerAttrs.evaluate(node => node.scrollWidth - node.clientWidth), 0)
          const skuHistory = offers.getByRole('region', { name: 'История SKU: SKU-' + 'Я'.repeat(124) })
          const openSkuHistory = skuHistory.getByRole('button', { name: 'Показать историю SKU' })
          await expect(openSkuHistory).toBeVisible()
          assert.deepEqual(offerHistoryCalls, [])
          await openSkuHistory.press('Enter')
          await expect(skuHistory).toContainText('Не удалось загрузить историю SKU')
          await skuHistory.getByRole('button', { name: 'Повторить' }).press('Enter')
          await expect(skuHistory.getByRole('list', { name: 'Версии SKU' })).toContainText('Версия 31 · Изменение')
          await expect(skuHistory).toContainText('SKU: CURRENT-SKU')
          await expect(skuHistory).not.toContainText('DO-NOT-SHOW')
          await expect(skuHistory).toBeFocused()
          await skuHistory.getByRole('button', { name: 'Далее' }).press('Enter')
          await expect(skuHistory).toContainText('SKU: ORIGINAL-SKU')
          assert.deepEqual(offerHistoryCalls, ['0', '0', '30'].map(offset => ({ limit: '30', offset })))
          assert.equal(await page.evaluate(() => Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth)), 0)
          await offerNav.getByRole('button', { name: 'Далее' }).press('Enter')
          await expect(offers.getByText('На этой странице нет предложений')).toBeVisible()
          await expect(offers).toBeFocused()
          await expect(offerNav.getByRole('button', { name: 'Далее' })).toBeDisabled()
          await offerNav.getByRole('button', { name: 'Назад' }).press('Enter')
          await expect(offers.getByRole('list', { name: 'SKU предложений' })).toBeVisible()
          assert.deepEqual(offerCalls, ['0', '0', '30', '0'].map(offset => ({ limit: '30', offset })))
          const history = page.getByRole('region', { name: 'История черновика' })
          const versions = history.getByRole('list', { name: 'Версии черновика' })
          const historyNav = history.getByRole('navigation', { name: 'Страницы истории' })
          assert.deepEqual(historyCalls, [])
          await history.getByRole('button', { name: 'Показать историю' }).press('Enter')
          await expect(history).toBeFocused()
          await expect(versions.getByRole('listitem').nth(0)).toContainText('Версия 35 · Изменение')
          await expect(versions.getByRole('listitem').nth(1)).toHaveText('Версия 34 · Другое изменение')
          await expect(versions.locator('time')).toHaveAttribute('datetime', '2026-01-02T10:00:00Z')
          await expect(versions).toContainText('Я'.repeat(250))
          await expect(versions).not.toContainText('internal-id-123')
          await expect(offers.getByRole('list', { name: 'SKU предложений' })).toBeVisible()
          assert.equal(await page.evaluate(() => Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth)), 0)
          await historyNav.getByRole('button', { name: 'Далее' }).press('Enter')
          await expect(versions).toContainText('Версия 1 · Создание')
          await expect(versions).toContainText('Первое название')
          await expect(historyNav.getByRole('button', { name: 'Далее' })).toBeDisabled()
          await historyNav.getByRole('button', { name: 'Назад' }).press('Enter')
          await expect(versions).toContainText('Версия 35 · Изменение')
          assert.deepEqual(historyCalls, ['0', '30', '0'].map(offset => ({ limit: '30', offset })))
          assert.equal(await list.evaluate(element => element.scrollWidth - element.clientWidth), 0)
        } else if (width === 768) {
          await expect(page.getByText('Загрузка сведений…', { exact: true })).toBeVisible()
          await expect.poll(() => detailCalls.length).toBe(1)
        } else {
          await expect(page.getByText('Черновик недоступен. Обновите список.', { exact: true })).toBeVisible()
          await expect(page.getByText('Описание first', { exact: true })).toHaveCount(0)
        }
        assert.deepEqual(detailCalls, ['first'])
        await detailsButton.press('Enter')
        await expect(detailsButton).toHaveAttribute('aria-expanded', 'false')
        await expect(detailsButton).toBeFocused()
        await expect(page.getByText('Описание first', { exact: true })).toHaveCount(0)
      } else {
        await expect(detailsButton).toHaveCount(0)
      }
      await expect(page.getByRole('region', { name: 'Характеристики карточки' })).toHaveCount(0)
      await expect(page.getByRole('region', { name: 'Предварительная проверка удаления' })).toHaveCount(0)
      if (width !== 360) assert.deepEqual(deletePreviewCalls, [])
      await expect(page.getByRole('region', { name: 'Торговые предложения черновика' })).toHaveCount(0)
      await expect(page.getByRole('region', { name: 'История черновика' })).toHaveCount(0)
      if (width !== 360) {
        assert.deepEqual(historyCalls, [])
        assert.deepEqual(archivePreviewCalls, [])
      }
      if (!canOpenDraft) {
        await expect(page.getByRole('region', { name: /^Характеристики ТП:/ })).toHaveCount(0)
        assert.deepEqual(offerAttributeCalls, [])
      }
      if (width !== 360) assert.deepEqual(offerCalls, [])
      const results = page.getByRole('region', { name: 'Результаты каталога' })
      const nav = page.getByRole('navigation', { name: 'Страницы товаров' })
      await nav.getByRole('button', { name: 'Далее' }).press('Enter')
      await expect(list).toContainText('Товар со второй страницы')
      await expect(results).toBeFocused()
      if (width === 768) {
        const nextDraft = page.getByRole('button', { name: 'Сведения о черновике: Товар со второй страницы' })
        await nextDraft.press('Enter')
        await expect(page.getByText('Описание second', { exact: true })).toBeVisible()
        releaseDetail()
        await expect(page.getByText('Описание first', { exact: true })).toHaveCount(0)
        await expect(page.getByText('Описание second', { exact: true })).toBeVisible()
        const offers = page.getByRole('region', { name: 'Торговые предложения черновика' })
        assert.deepEqual(offerCalls, [])
        await expect(page.getByRole('button', { name: 'Редактировать черновик' })).toHaveCount(0)
        await expect(page.getByRole('button', { name: 'Редактировать данные группы' })).toBeVisible()
        await expect(page.getByRole('region', { name: 'История черновика' })).toBeVisible()
        assert.deepEqual(historyCalls, [])
        await offers.getByRole('button', { name: 'Показать SKU' }).press('Enter')
        await expect.poll(() => offerCalls.length).toBe(1)
        const aborted = page.waitForEvent('requestfailed', request => new URL(request.url()).pathname.endsWith('/second/offers'))
        await nextDraft.press('Enter')
        await aborted
        releaseOffers()
        await expect(offers).toHaveCount(0)
        await nextDraft.press('Enter')
        await offers.getByRole('button', { name: 'Показать SKU' }).press('Enter')
        await expect(offers.getByText('Предложения недоступны')).toBeVisible()
        await expect(offers.getByText('STALE')).toHaveCount(0)
        await nextDraft.press('Enter')
        await nextDraft.press('Enter')
        await offers.getByRole('button', { name: 'Показать SKU' }).press('Enter')
        const groupSkus = offers.getByRole('list', { name: 'SKU предложений' })
        await expect(groupSkus.getByRole('listitem')).toHaveCount(2)
        await expect(groupSkus).toContainText('SKU: GROUP-SKU-1')
        await expect(groupSkus).toContainText('SKU: GROUP-SKU-2')
        await expect(groupSkus).not.toContainText('group-offer-')
        await expect(offers).toBeFocused()
        assert.deepEqual(offerHistoryCalls, [])
        const firstOfferAttrs = offers.getByRole('region', { name: 'Характеристики ТП: GROUP-SKU-1', exact: true })
        const secondOfferAttrs = offers.getByRole('region', { name: 'Характеристики ТП: GROUP-SKU-2', exact: true })
        const firstAttrsOpen = firstOfferAttrs.getByRole('button', { name: 'Показать характеристики ТП' })
        const secondAttrsOpen = secondOfferAttrs.getByRole('button', { name: 'Показать характеристики ТП' })
        assert.deepEqual(offerAttributeCalls, [])
        await firstAttrsOpen.press('Enter')
        const offerAttrsItems = firstOfferAttrs.getByRole('listitem')
        await expect(offerAttrsItems).toHaveCount(30)
        await expect(offerAttrsItems.first()).toContainText('Шпон 0')
        await expect(firstOfferAttrs).toBeFocused()
        assert.ok(await firstOfferAttrs.evaluate(node => node.matches(':focus-visible')))
        await expect(secondAttrsOpen).toBeVisible()
        await expect(secondOfferAttrs.getByRole('list')).toHaveCount(0) // Sibling is still unopened.
        await firstOfferAttrs.getByRole('button', { name: 'Далее', exact: true }).press('Enter')
        await expect(offerAttrsItems).toHaveCount(1)
        await expect(offerAttrsItems.first().getByText('Нет', { exact: true })).toBeVisible()
        await firstOfferAttrs.getByRole('button', { name: 'Назад', exact: true }).press('Enter')
        await expect(offerAttrsItems).toHaveCount(30)
        await secondAttrsOpen.press('Enter')
        await expect(secondOfferAttrs.getByRole('status')).toContainText('У предложения пока нет сохранённых характеристик')
        await expect(offerAttrsItems).toHaveCount(30)
        await expect(firstOfferAttrs).not.toContainText(/private-group-attribute|private-group-option-/)
        assert.deepEqual(offerAttributeCalls, [
          ...['0', '30', '0'].map(offset => ({ offer: 'group-offer-1', limit: '30', offset })),
          { offer: 'group-offer-2', limit: '30', offset: '0' },
        ])
        assert.deepEqual(attributeCalls, [])
        const groupHistory = offers.getByRole('region', { name: 'История SKU: GROUP-SKU-1', exact: true })
        const siblingHistory = offers.getByRole('region', { name: 'История SKU: GROUP-SKU-2', exact: true })
        await groupHistory.getByRole('button', { name: 'Показать историю SKU' }).press('Enter')
        const skuRevisions = groupHistory.getByRole('list', { name: 'Версии SKU' })
        await expect(skuRevisions.getByRole('listitem')).toHaveCount(2)
        await expect(skuRevisions.getByRole('listitem').nth(0)).toContainText('SKU: GROUP-SKU-1')
        await expect(skuRevisions.getByRole('listitem').nth(1)).toContainText('SKU: ORIGINAL-GROUP-SKU')
        await expect(skuRevisions).not.toContainText('DO-NOT-SHOW-GROUP')
        await expect(groupHistory).toBeFocused()
        await expect(siblingHistory.getByRole('list')).toHaveCount(0)
        await expect(siblingHistory.getByRole('button', { name: 'Показать историю SKU' })).toBeVisible()
        assert.deepEqual(offerHistoryCalls, [{ limit: '30', offset: '0' }])
        assert.deepEqual(historyCalls, [])
        const productHistory = page.getByRole('region', { name: 'История черновика', exact: true })
        await productHistory.getByRole('button', { name: 'Показать историю', exact: true }).press('Enter')
        const productRevisions = productHistory.getByRole('list', { name: 'Версии черновика' })
        await expect(productRevisions.getByRole('listitem')).toHaveCount(2)
        await expect(productRevisions.getByRole('listitem').nth(0)).toContainText('Группа после правки')
        await expect(productRevisions.getByRole('listitem').nth(1)).toContainText('Группа до правки')
        await expect(productRevisions).not.toContainText(/GROUP-INTERNAL-ID|GROUP-SKU-1/)
        await expect(productHistory).toBeFocused()
        assert.deepEqual(historyCalls, [{ limit: '30', offset: '0' }])
        assert.equal(offerCalls.length, 3)
        assert.equal(offerHistoryCalls.length, 1)
        assert.deepEqual(groupPreviewCalls, [])
        const axes = page.getByRole('region', { name: 'Оси вариаций группы' })
        assert.deepEqual(axisCalls, [])
        await axes.getByRole('button', { name: 'Показать оси вариаций' }).press('Enter')
        const axisItems = axes.getByRole('listitem')
        await expect(axisItems).toHaveCount(30)
        await expect(axisItems.first()).toContainText('color-0')
        await expect(axisItems.last()).toContainText('color-29')
        await expect(axes).toBeFocused()
        assert.ok(await axes.evaluate(element => element.matches(':focus-visible')))
        await axes.getByRole('button', { name: 'Далее' }).press('Enter')
        await expect(axisItems).toHaveCount(1)
        await expect(axisItems.first()).toContainText('length-mm')
        await expect(axisItems.first()).toContainText('Число, мм')
        await expect(axisItems.first()).toContainText('Своё значение разрешено')
        await expect(axes).not.toContainText('private-axis-id')
        await expect(axes).toBeFocused()
        await axes.getByRole('button', { name: 'Назад' }).press('Enter')
        await expect(axisItems).toHaveCount(30)
        assert.deepEqual(axisCalls, ['0', '30', '0'].map(offset => ({ limit: '30', offset })))
        const attrs = page.getByRole('region', { name: 'Характеристики карточки' })
        const attrsButton = attrs.getByRole('button', { name: 'Показать характеристики' })
        assert.deepEqual(attributeCalls, [])
        await expect(attrsButton).toBeVisible()
        await attrsButton.press('Enter')
        await expect(attrs.getByText('Не удалось загрузить характеристики')).toBeVisible()
        await attrs.getByRole('button', { name: 'Повторить' }).press('Enter')
        const attrsItems = attrs.getByRole('listitem')
        await expect(attrsItems).toHaveCount(30)
        await expect(attrsItems.nth(0)).toContainText('Дуб')
        await expect(attrsItems.nth(1)).toContainText('Берёза')
        await expect(attrsItems.nth(2)).toContainText('123456789012345678901234,56789012 кг')
        await expect(attrsItems.nth(3).getByText('Нет', { exact: true })).toBeVisible()
        await expect(attrs).not.toContainText(/internal-attribute-|internal-option-|GROUP-SKU-1/)
        await expect(attrs).toBeFocused()
        assert.ok(await attrs.evaluate(node => node.matches(':focus-visible')))
        await attrs.getByRole('button', { name: 'Далее' }).press('Enter')
        await expect(attrsItems).toHaveCount(2)
        await expect(attrsItems.nth(0).locator('time')).toHaveAttribute('datetime', '2026-02-28')
        await expect(attrsItems.nth(0)).toContainText('28.02.2026')
        await expect(attrsItems.nth(1)).toContainText('#Aa1234')
        await attrs.getByRole('button', { name: 'Назад' }).press('Enter')
        await expect(attrsItems).toHaveCount(30)
        await expect(attrs).toBeFocused()
        assert.deepEqual(attributeCalls, ['0', '0', '30', '0'].map(offset => ({ limit: '30', offset })))
        assert.equal(await attrs.evaluate(node => node.scrollWidth - node.clientWidth), 0)
        const groupPreview = page.getByRole('region', { name: 'Готовность к локальной активации' })
        const checkGroup = groupPreview.getByRole('button', { name: 'Проверить готовность' })
        await expect(page.getByRole('region', { name: 'Предварительная проверка архива' })).toHaveCount(0)
        await checkGroup.press('Enter')
        await expect(groupPreview.getByRole('status')).toContainText('Черновик изменился')
        await expect(groupPreview.getByRole('list')).toHaveCount(0)
        await checkGroup.press('Enter')
        await expect(groupPreview.getByRole('status')).toContainText('Не удалось загрузить')
        await expect(groupPreview.getByRole('list')).toHaveCount(0)
        await checkGroup.press('Enter')
        await expect(groupPreview.getByRole('status')).toContainText('Черновик пока не готов')
        await expect(groupPreview.getByRole('listitem')).toHaveCount(2)
        await expect(groupPreview).toContainText('Повтор сочетания SKU-1 и SKU-2')
        await expect(groupPreview).toContainText('Не выбрана ось для SKU-3')
        await expect(groupPreview).not.toContainText('group-preview-internal')
        await expect(groupPreview.getByRole('button')).toBeFocused()
        assert.equal(groupPreviewCalls.length, 3)
        await nextDraft.press('Enter')
        assert.equal(offerCalls.length, 3)
        await expect(results).not.toBeFocused()
        // Имитируем возвращение к результатам перед продолжением основного сценария.
        await results.focus()
      }
      assert.ok(await results.evaluate(element => element.matches(':focus-visible')))
      await expect(nav.getByRole('button', { name: 'Далее' })).toBeDisabled()
      await nav.getByRole('button', { name: 'Назад' }).press('Enter')
      await expect(list).toContainText('А'.repeat(255))
      await expect(results).toBeFocused()
      const filters = page.getByRole('form', { name: 'Фильтры товаров' })
      await filters.getByLabel('Вид товара').selectOption('fixed_bundle')
      await filters.getByLabel('Статус').selectOption('archived')
      await filters.getByLabel('Название или SKU').fill('  SKU-123  ')
      await filters.getByLabel('Название или SKU').press('Enter')
      await expect(page.getByRole('heading', { name: 'Товары не найдены' })).toBeVisible()
      await expect(filters.getByLabel('Название или SKU')).toBeFocused()
      assert.deepEqual(seen, [
        { offset: '0', limit: '30', status: 'draft' },
        { offset: '30', limit: '30', status: 'draft' },
        { offset: '0', limit: '30', status: 'draft' },
        { offset: '0', limit: '30', status: 'archived', kind: 'fixed_bundle', q: 'SKU-123' },
      ])
      assert.deepEqual(detailCalls, width === 768 ? ['first', 'second', 'second', 'second'] : canOpenDraft ? ['first'] : [])
      const createButton = page.getByRole('button', { name: 'Создать простой товар' })
      await expect(page.getByRole('region', { name: 'Оси вариаций группы' })).toHaveCount(0)
      if (width !== 768) assert.deepEqual(axisCalls, [])
      if (!canOpenDraft) await expect(createButton).toHaveCount(0)
      if ([360, 390, 768].includes(width)) {
        await createButton.press('Enter')
        const form = page.getByRole('form', { name: 'Новый простой товар' })
        const title = form.getByLabel('Название товара')
        await expect(title).toBeFocused()
        const save = form.getByRole('button', { name: 'Сохранить черновик' })
        if (width === 768) {
          const previousListCalls = seen.length
          await form.getByRole('button', { name: 'Отмена', exact: true }).press('Enter')
          await expect(filters.getByLabel('Статус')).toHaveValue('archived')
          assert.equal(seen.length, previousListCalls)
          await createButton.press('Enter')
        }
        await title.fill('  Тестовый черновик  ')
        const description = form.getByLabel('Описание (необязательно)', { exact: true })
        const brand = form.getByLabel('Бренд (необязательно)', { exact: true })
        const manufacturer = form.getByLabel('Производитель (необязательно)', { exact: true })
        await expect(description).toHaveAttribute('maxlength', '32000')
        await expect(brand).toHaveAttribute('maxlength', '255')
        await expect(manufacturer).toHaveAttribute('maxlength', '255')
        assert.equal(await page.evaluate(() => Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth)), 0)
        const payload = { kind: 'simple', title: 'Тестовый черновик' }
        if (width !== 768) {
          await description.fill('  Строка 1\nСтрока 2  ')
          await brand.fill('  Марка стенда  ')
          await manufacturer.fill('  Завод стенда  ')
          Object.assign(payload, { description: 'Строка 1\nСтрока 2', brand: 'Марка стенда', manufacturer: 'Завод стенда' })
        } else {
          await brand.fill('   ')
        }
        page.once('dialog', d => d.dismiss())
        await save.press('Enter')
        assert.deepEqual(createCalls, [])
        page.once('dialog', d => d.accept())
        await save.press('Enter')
        if (width === 360) {
          await expect(page.getByText('Черновик сохранён: Тестовый черновик', { exact: true })).toBeVisible()
          await expect(list).toContainText('Тестовый черновик')
          await expect(createButton).toBeFocused()
          await list.getByRole('button', { name: 'Сведения о черновике: Тестовый черновик' }).press('Enter')
          await expect(list).toContainText('Марка стенда')
          await expect(list).toContainText('Завод стенда')
          await expect(list).toContainText(/Строка 1\s+Строка 2/)
          await list.getByRole('button', { name: 'Редактировать черновик' }).press('Enter')
          const edit = page.getByRole('form', { name: 'Редактирование черновика' })
          const editBrand = edit.getByLabel('Бренд (необязательно)', { exact: true })
          const editSave = edit.getByRole('button', { name: 'Сохранить черновик' })
          await expect(editBrand).toHaveValue('Марка стенда')
          await expect(editSave).toBeDisabled()
          const editedRow = list.getByRole('button', { name: 'Сведения о черновике: Тестовый черновик' })
          const cancelEdit = edit.getByRole('button', { name: 'Отмена', exact: true })
          await editBrand.fill('Правка, которую отменим')
          page.once('dialog', d => d.dismiss())
          await cancelEdit.press('Enter')
          await expect(editBrand).toHaveValue('Правка, которую отменим')
          const listReadsBeforeCancel = seen.length
          const detailReadsBeforeCancel = detailCalls.length
          page.once('dialog', d => d.accept())
          await cancelEdit.press('Enter')
          await expect(editedRow).toBeFocused()
          assert.ok(await editedRow.evaluate(element => element.matches(':focus-visible')))
          assert.equal(seen.length, listReadsBeforeCancel)
          assert.equal(detailCalls.length, detailReadsBeforeCancel)
          assert.deepEqual(editCalls, [])
          await page.keyboard.press('Enter')
          await list.getByRole('button', { name: 'Редактировать черновик' }).press('Enter')
          await expect(editBrand).toHaveValue('Марка стенда')
          await editBrand.fill('Моя новая марка')
          page.once('dialog', d => d.dismiss())
          await editSave.press('Enter')
          assert.deepEqual(editCalls, [])
          page.once('dialog', d => d.accept())
          await editSave.press('Enter')
          const compare = edit.getByRole('region', { name: 'Сравнение изменений' })
          await expect(compare).toContainText('Бренд с сервера')
          await expect(compare).toContainText('Моя новая марка')
          await expect(editBrand).toHaveValue('Моя новая марка')
          await expect(editSave).toBeDisabled()
          assert.deepEqual(editCalls, [{ expected_version: 1, brand: 'Моя новая марка' }])
          await compare.getByRole('button', { name: 'Продолжить с актуальной версией' }).press('Enter')
          await expect(edit.getByLabel('Описание (необязательно)', { exact: true })).toHaveValue('Актуальное описание')
          assert.equal(editCalls.length, 1)
          page.once('dialog', d => d.accept())
          await editSave.press('Enter')
          await expect(edit).toHaveCount(0)
          assert.deepEqual(editCalls, [
            { expected_version: 1, brand: 'Моя новая марка' },
            { expected_version: 2, brand: 'Моя новая марка' },
          ])
          await list.getByRole('button', { name: 'Сведения о черновике: Тестовый черновик' }).press('Enter')
          await expect(list).toContainText('Моя новая марка')
          await expect(list).toContainText('Актуальное описание')
          const detailsArchive = list.getByRole('button', { name: 'Сведения о черновике: Тестовый черновик' })
          const panel = list.getByRole('region', { name: 'Предварительная проверка архива' })
          const previewArchive = panel.getByRole('button', { name: 'Проверить перед архивированием' })
          const archiveAction = panel.getByRole('button', { name: 'В локальный архив' })
          await expect(archiveAction).toHaveCount(0)
          await previewArchive.press('Enter')
          await expect(archiveAction).toBeVisible()
          assert.deepEqual(archiveWrites, [])
          page.once('dialog', d => d.dismiss())
          await archiveAction.press('Enter')
          assert.deepEqual(archiveWrites, [])
          page.once('dialog', d => d.accept())
          await archiveAction.press('Enter')
          await expect(panel.getByRole('status')).toContainText('Черновик изменился')
          await expect(archiveAction).toHaveCount(0)
          await expect(previewArchive).toHaveAttribute('aria-disabled', 'true')
          assert.deepEqual(archiveWrites, [{ expected_version: 3 }])
          await detailsArchive.press('Enter')
          await detailsArchive.press('Enter')
          await previewArchive.press('Enter')
          page.once('dialog', d => d.accept())
          await archiveAction.press('Enter')
          await expect(page.getByText('Черновик перенесён в локальный архив: Тестовый черновик')).toBeVisible()
          await expect(list).not.toContainText('Тестовый черновик')
          await expect(results).toBeFocused()
          assert.deepEqual(archiveWrites, [{ expected_version: 3 }, { expected_version: 4 }])


        } else if (width === 390) {
          await expect(form.getByRole('alert')).toContainText('Проверьте поле «Бренд»')
          await expect(brand).toBeFocused()
          await expect(brand).toHaveAttribute('aria-invalid', 'true')
          await expect(description).toHaveValue('  Строка 1\nСтрока 2  ')
          await expect(manufacturer).toHaveValue('  Завод стенда  ')
          await brand.fill('Новая марка')
          await expect(form.getByRole('alert')).toHaveCount(0)
        } else {
          await expect(form.getByRole('alert')).toContainText('Не удалось подтвердить сохранение')
          await expect(save).toBeDisabled()
          const previousListCalls = seen.length
          await form.getByRole('button', { name: 'Вернуться к списку', exact: true }).press('Enter')
          await expect(list).toContainText('Тестовый черновик')
          await expect(results).toBeFocused()
          await expect(page.getByText('Черновик сохранён: Тестовый черновик', { exact: true })).toHaveCount(0)
          assert.deepEqual(seen.slice(previousListCalls), [{ offset: '0', limit: '30', status: 'draft' }])
        }
        assert.deepEqual(createCalls, [payload])
        if (width !== 360) assert.deepEqual(editCalls, [])
      } else {
        assert.deepEqual(createCalls, [])
      }
      if ([360, 390, 1280].includes(width)) {
        if (width === 390) {
          page.once('dialog', d => d.accept())
          await page.getByRole('button', { name: 'Отмена', exact: true }).press('Enter')
        }
        await filters.getByLabel('Статус').selectOption('archived')
        await filters.getByLabel('Название или SKU').fill('')
        await filters.getByLabel('Вид товара').selectOption('')
        await filters.getByLabel('Название или SKU').press('Enter')
        const archivedDetails = list.getByRole('button', { name: 'Сведения о товаре в архиве: Архивный товар стенда' })
        const restorePanel = list.getByRole('region', { name: 'Восстановление из архива' })
        const restore = restorePanel.getByRole('button', { name: 'Восстановить в черновики' })
        await expect(list).toContainText('Архивный товар стенда')
        await expect(list.getByRole('button', { name: /Архивная группа/ })).toHaveCount(0)
        await expect(restore).toHaveCount(0)
        assert.deepEqual(restoreDetails, [])
        assert.deepEqual(restoreWrites, [])
        if (width !== 1280) {
          await archivedDetails.press('Enter')
          await expect(restore).toBeVisible()
          await expect(list.getByRole('button', { name: 'Редактировать черновик' })).toHaveCount(0)
          await expect(list.getByRole('button', { name: 'Проверить перед архивированием' })).toHaveCount(0)
          assert.deepEqual(restoreDetails, [width === 360 ? 'new-simple' : 'archived-simple'])
          page.once('dialog', d => d.dismiss())
          await restore.press('Enter')
          assert.deepEqual(restoreWrites, [])
          page.once('dialog', d => d.accept())
          await restore.press('Enter')
          if (width === 360) {
            await expect(restorePanel.getByRole('status')).toContainText('Черновик изменился')
            await expect(restore).toHaveAttribute('aria-disabled', 'true')
            await restore.press('Enter')
            assert.deepEqual(restoreWrites, [{ expected_version: 5 }])
            await filters.getByLabel('Название или SKU').press('Enter')
            await archivedDetails.press('Enter')
            page.once('dialog', d => d.accept())
            await restore.press('Enter')
            await expect(page.getByText('Черновик восстановлен: Архивный товар стенда')).toBeVisible()
            await expect(page.getByRole('heading', { name: 'Товары не найдены' })).toBeVisible()
            await expect(results).toBeFocused()
            assert.deepEqual(restoreWrites, [{ expected_version: 5 }, { expected_version: 6 }])
          } else {
            await expect(restorePanel.getByRole('status')).toContainText('Не удалось подтвердить восстановление')
            await expect(restore).toHaveAttribute('aria-disabled', 'true')
            await restore.press('Enter')
            assert.deepEqual(restoreWrites, [{ expected_version: 5 }])
            await filters.getByLabel('Название или SKU').press('Enter')
            await expect(page.getByRole('heading', { name: 'Товары не найдены' })).toBeVisible()
          }
        } else {
          await expect(archivedDetails).toHaveCount(0)
        }
      }
      const createGroup = page.getByRole('button', { name: 'Создать группу ТП', exact: true })
      if (!canOpenDraft) await expect(createGroup).toHaveCount(0)
      if (width === 768) {
        await createGroup.press('Enter')
        const groupForm = page.getByRole('form', { name: 'Новая группа ТП' })
        const groupTitle = groupForm.getByLabel('Название товара')
        const groupSave = groupForm.getByRole('button', { name: 'Сохранить черновик' })
        await expect(groupTitle).toBeFocused()
        await expect(groupForm).toContainText('Оси и комбинации не настраиваются')
        await groupTitle.fill('  Синтетическая группа  ')
        await groupForm.getByLabel('Бренд (необязательно)').fill('  Бренд группы  ')
        page.once('dialog', d => d.dismiss())
        await groupSave.press('Enter')
        assert.deepEqual(groupCreateCalls, [])
        page.once('dialog', d => d.accept())
        await groupSave.press('Enter')
        await expect(list).toContainText('Синтетическая группа')
        await expect(createGroup).toBeFocused()
        assert.deepEqual(groupCreateCalls, [{ kind: 'variable', title: 'Синтетическая группа', brand: 'Бренд группы' }])

        const openGroup = name => list.getByRole('button', { name: 'Сведения о черновике: ' + name, exact: true })
        await openGroup('Синтетическая группа').press('Enter')
        await expect(list).toContainText('Бренд группы')
        await expect(list.getByRole('button', { name: 'Проверить готовность' })).toBeVisible()
        assert.equal(groupPreviewCalls.length, 3) // No preview fetch when opening another group.
        await list.getByRole('button', { name: 'Редактировать данные группы', exact: true }).press('Enter')
        const editGroup = page.getByRole('form', { name: 'Основные данные группы ТП' })
        const name = editGroup.getByLabel('Название товара')
        const saveGroup = editGroup.getByRole('button', { name: 'Сохранить черновик' })
        await expect(name).toHaveValue('Синтетическая группа')
        await expect(name).toBeFocused()
        await name.fill('Моя группа после правки')
        page.once('dialog', d => d.dismiss())
        await saveGroup.press('Enter')
        assert.deepEqual(groupEditCalls, [])
        page.once('dialog', d => d.accept())
        await saveGroup.press('Enter')
        await expect(editGroup.getByRole('heading', { name: 'Сравнение изменений' })).toBeFocused()
        await expect(editGroup).toContainText('Сейчас на сервере: Синтетическая группа')
        await expect(name).toHaveValue('Моя группа после правки')
        await editGroup.getByRole('button', { name: 'Продолжить с актуальной версией' }).press('Enter')
        await expect(editGroup.getByLabel('Производитель (необязательно)')).toHaveValue('Изготовитель с сервера')
        assert.equal(groupEditCalls.length, 1)
        page.once('dialog', d => d.accept())
        await saveGroup.press('Enter')
        await expect(openGroup('Моя группа после правки')).toBeVisible()
        assert.deepEqual(groupEditCalls, [
          { expected_version: 1, title: 'Моя группа после правки' },
          { expected_version: 2, title: 'Моя группа после правки' },
        ])
        await openGroup('Моя группа после правки').press('Enter')
        await expect(list).toContainText('Изготовитель с сервера')
        await expect(list).toContainText('Группа торговых предложений · Черновик')
        assert.equal(offerCalls.length, 3) // Only the earlier explicit group-offer scenario.
        assert.deepEqual(emptyAxisCalls, [])
        const emptyAxes = page.getByRole('region', { name: 'Оси вариаций группы' })
        await emptyAxes.getByRole('button', { name: 'Показать оси вариаций' }).press('Enter')
        await expect(emptyAxes.getByRole('status')).toHaveText('Для группы явно не выбраны оси вариаций')
        await expect(emptyAxes).toBeFocused()
        assert.deepEqual(emptyAxisCalls, [{ limit: '30', offset: '0' }])
        assert.deepEqual(emptyAttributeCalls, [])
        const emptyAttrs = page.getByRole('region', { name: 'Характеристики карточки' })
        await emptyAttrs.getByRole('button', { name: 'Показать характеристики' }).press('Enter')
        await expect(emptyAttrs.getByRole('status')).toHaveText('У карточки пока нет сохранённых характеристик')
        await expect(emptyAttrs).toBeFocused()
        assert.deepEqual(emptyAttributeCalls, [{ limit: '30', offset: '0' }])


        for (const [kind, label, editor, note] of [
          ['fixed_bundle', 'Фиксированный комплект', 'Основные данные комплекта', 'Состав комплекта не настраивается'],
          ['variable_bundle', 'Вариативный комплект', 'Основные данные вариативного комплекта', 'Слоты, допустимые предложения и комбинации не настраиваются'],
        ]) {
          const createName = label.toLowerCase()
          const priorWrites = bundleCreateCalls.length
          const createBundle = page.getByRole('button', { name: `Создать ${createName}`, exact: true })
          await createBundle.press('Enter')
          const newBundle = page.getByRole('form', { name: `Новый ${createName}` })
          await expect(newBundle).toContainText(note)
          let bundleTitle = newBundle.getByLabel('Название товара')
          await expect(bundleTitle).toBeFocused()
          const title = `${label} стенда`
          const changedTitle = `${label} после правки`
          await bundleTitle.fill(title)
          page.once('dialog', d => d.dismiss())
          await newBundle.getByRole('button', { name: 'Сохранить черновик' }).press('Enter')
          assert.equal(bundleCreateCalls.length, priorWrites)
          page.once('dialog', d => d.accept())
          await newBundle.getByRole('button', { name: 'Сохранить черновик' }).press('Enter')
          await expect(createBundle).toBeFocused()
          assert.equal(bundleCreateCalls.length, priorWrites + 1)
          assert.deepEqual(bundleCreateCalls.at(-1), { kind, title })

          await openGroup(title).press('Enter')
          await expect(page.getByRole('region', { name: 'Готовность к локальной активации' })).toHaveCount(0)
          await expect(page.getByRole('region', { name: 'Торговые предложения черновика' })).toHaveCount(0)
          const editName = kind === 'fixed_bundle' ? 'комплекта' : 'вариативного комплекта'
          await list.getByRole('button', { name: `Редактировать данные ${editName}`, exact: true }).press('Enter')
          const editBundle = page.getByRole('form', { name: editor })
          bundleTitle = editBundle.getByLabel('Название товара')
          await expect(bundleTitle).toHaveValue(title)
          await bundleTitle.fill(changedTitle)
          page.once('dialog', d => d.accept())
          await editBundle.getByRole('button', { name: 'Сохранить черновик' }).press('Enter')
          await expect(openGroup(changedTitle)).toBeVisible()
          await expect(list).toContainText(`${label} · Черновик`)
          assert.equal(bundleEditCalls.length, priorWrites + 1)
          assert.deepEqual(bundleEditCalls.at(-1), [`new-${kind}`, { expected_version: 1, title: changedTitle }])

          await openGroup(changedTitle).press('Enter')
          const bundleHistory = list.getByRole('region', { name: 'История черновика' })
          const historyButton = bundleHistory.getByRole('button', { name: 'Показать историю', exact: true })
          await expect(historyButton).toBeVisible()
          assert.equal(bundleHistoryCalls.length, priorWrites)
          await historyButton.press('Enter')
          const versions = bundleHistory.getByRole('list', { name: 'Версии черновика' }).getByRole('listitem')
          await expect(versions).toHaveCount(2)
          await expect(versions.nth(0)).toContainText(changedTitle)
          await expect(versions.nth(1)).toContainText(title)
          await expect(bundleHistory).toBeFocused()
          assert.equal(bundleHistoryCalls.length, priorWrites + 1)
          assert.deepEqual(bundleHistoryCalls.at(-1), [`new-${kind}`, { limit: '30', offset: '0' }])

        }
        assert.equal(await page.evaluate(() => Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth)), 0)
      }
      if (width === 390) {
        const writesBefore = createCalls.length + editCalls.length
        const draftTab = await context.newPage()
        await draftTab.goto(origin + path)
        await draftTab.getByRole('button', { name: 'Создать простой товар' }).click()
        const initialForm = draftTab.getByRole('form', { name: 'Новый простой товар' })
        const draftTitle = initialForm.getByLabel('Название товара')
        await draftTitle.click()
        await draftTitle.fill('Текст черновика не сохранён')

        async function requestTabClose() {
          const outcome = draftTab.waitForEvent('dialog', { timeout: 5000 }).catch(error => {
            if (draftTab.isClosed()) return null
            throw error
          })
          const [, dialog] = await Promise.all([draftTab.close({ runBeforeUnload: true }), outcome])
          return dialog
        }
        const warning = await requestTabClose()
        assert.ok(warning, 'Dirty draft was closed without the native warning')
        assert.equal(warning.type(), 'beforeunload')
        await warning.dismiss()
        await expect(draftTitle).toHaveValue('Текст черновика не сохранён')

        // Returning to the original value removes the native warning.
        await draftTitle.fill('')
        const cleanWarning = await requestTabClose()
        if (cleanWarning) await cleanWarning.accept()
        assert.equal(cleanWarning, null, 'A clean draft must not warn before closing')
        assert.equal(createCalls.length + editCalls.length, writesBefore)
      }
      assert.deepEqual(unexpected, [])
    } finally {
      await context.close()
    }
  }

  for (const scenario of ['no-capability', 'demo', 'staff', 'server-revoked', 'profile-retry', 'list-retry', 'keep-manual-focus']) {
    const context = await browser.newContext()
    try {
      let profileCalls = 0
      let listCalls = 0
      let finishPage
      const pendingPage = new Promise(resolve => { finishPage = resolve })
      await context.route('**/*', async route => {
        const request = route.request()
        const url = new URL(request.url())
        if (url.origin !== origin) return route.abort()
        if (!url.pathname.startsWith('/api/')) return route.continue()
        switch (request.method() + ' ' + url.pathname) {
          case 'POST /api/auth/refresh':
            return route.fulfill({ json: {
              access_token: 'local-fixture',
              user: { id: 'test-user', roles: scenario === 'staff' ? ['admin'] : ['user'] },
            } })
          case 'GET /api/dashboard/profile/': {
            profileCalls += 1
            if (scenario === 'profile-retry' && profileCalls === 1) return route.fulfill({ status: 503 })
            const allowed = !['no-capability', 'demo', 'staff'].includes(scenario)
            return route.fulfill({ json: {
              tokens: [], capabilities: { catalog_list: allowed },
              ...(scenario === 'demo' ? { meta: { demo: true, read_only: true } } : {}),
            } })
          }
          case 'GET /api/catalog/products':
            listCalls += 1
            if (scenario === 'server-revoked') return route.fulfill({ status: 403 })
            if (scenario === 'list-retry' && listCalls === 1) return route.fulfill({ status: 503 })
            if (scenario === 'keep-manual-focus') {
              const first = url.searchParams.get('offset') === '0'
              if (!first) await pendingPage
              return route.fulfill({ json: {
                items: [{ id: first ? 'first' : 'second', title: first ? 'Первая страница' : 'Вторая страница', kind: 'simple', status: 'draft' }],
                offset: first ? 0 : 30, limit: 30, has_more: first,
              } })
            }
            return route.fulfill({ json: { items: [], offset: 0, limit: 30, has_more: false } })
          default:
            throw new Error('Unexpected fixture request: ' + request.method() + ' ' + url.pathname)
        }
      })
      const page = await context.newPage()
      await page.goto(origin + path)
      if (scenario === 'keep-manual-focus') {
        const next = page.getByRole('button', { name: 'Далее' })
        const search = page.getByLabel('Название или SKU')
        await expect(next).toBeEnabled()
        await next.press('Enter')
        await expect(next).toBeDisabled()
        await search.focus()
        finishPage()
        await expect(page.getByRole('list', { name: 'Список товаров' })).toContainText('Вторая страница')
        await expect(search).toBeFocused()
      } else if (scenario.endsWith('-retry')) {
        await expect(page.getByRole('heading', { name: scenario === 'profile-retry'
          ? 'Не удалось проверить доступ к каталогу' : 'Не удалось загрузить товары' })).toBeVisible()
        await page.getByRole('button', { name: 'Повторить' }).press('Enter')
        await expect(page.getByRole('heading', { name: 'Товары не найдены' })).toBeVisible()
        assert.equal(profileCalls, 2)
        assert.equal(listCalls, scenario === 'list-retry' ? 2 : 1)
      } else {
        await expect(page.getByRole('heading', { name: 'Нет доступа к списку товаров' })).toBeVisible()
        await expect(page.getByRole('form', { name: 'Фильтры товаров' })).toHaveCount(0)
        if (scenario !== 'server-revoked') {
          await expect(page.getByRole('link', { name: 'Товары', exact: true })).toHaveCount(0)
        }
        assert.equal(listCalls, scenario === 'server-revoked' ? 1 : 0)
      }
    } finally {
      await context.close()
    }
  }
  for (const width of [360, 768]) {
    const context = await browser.newContext({ viewport: { width, height: 900 }, reducedMotion: 'reduce' })
    try {
      const fixture = { id: 'editor-card', kind: 'variable', status: 'draft', version: 3,
        title: 'Черновик для характеристик', description: null, brand: null, manufacturer: null }
      const definitions = [
        { id: 'measure', slug: 'Высота', type: 'number', unit: 'см' },
        { id: 'available', slug: 'Разборный', type: 'boolean' },
        { id: 'finish', slug: 'Отделка', type: 'enum', multiple: true },
        { id: 'shade', slug: 'Цвет', type: 'color', allow_custom: true },
        { id: 'date', slug: 'Дата', type: 'date' },
        { id: 'label', slug: 'Метка', type: 'string' },
      ].map(item => ({ unit: null, multiple: false, required: false, allow_custom: false, ...item }))
      const options = [{ id: 'oak', code: 'oak', label: 'Дуб' }, { id: 'ash', code: 'ash', label: 'Ясень' }]
      const values = { measure: ['2.125'], available: [true], finish: [{ option_id: 'oak' }], shade: [], date: [], label: [] }
      const writes = []
      const unexpected = []
      let definitionCalls = 0
      let optionCalls = 0
      let forceConflict = false
      let failComparison = false
      let changeDuringComparison = false
      let detailReads = 0
      let valueReads = 0
      await context.route('**/*', async route => {
        const request = route.request()
        const url = new URL(request.url())
        if (url.origin !== origin) return route.abort()
        if (!url.pathname.startsWith('/api/')) return route.continue()
        const endpoint = request.method() + ' ' + url.pathname
        const offset = Number(url.searchParams.get('offset')) || 0
        const limit = Number(url.searchParams.get('limit')) || 30
        const page = (items, has_more = false) => route.fulfill({ json: { items, offset, limit, has_more } })
        if (endpoint === 'POST /api/auth/refresh') {
          return route.fulfill({ json: { access_token: 'local-fixture', user: { id: 'seller', roles: ['user'] } } })
        }
        if (endpoint === 'GET /api/dashboard/profile/') {
          return route.fulfill({ json: { tokens: [], capabilities: { catalog_list: true, catalog_write: true } } })
        }
        if (endpoint.startsWith('GET /api/dashboard/')) return route.fulfill({ json: { stats: {} } })
        if (endpoint === 'GET /api/catalog/products') return page([fixture])
        if (endpoint === 'GET /api/catalog/products/editor-card') {
          detailReads++
          if (failComparison) {
            failComparison = false
            return route.fulfill({ status: 503 })
          }
          return route.fulfill({ json: fixture })
        }
        if (endpoint === 'GET /api/catalog/attributes') {
          definitionCalls++
          return page(offset === 0 ? definitions.slice(0, 2) : definitions.slice(2), offset === 0)
        }
        if (endpoint === 'GET /api/catalog/attributes/finish/options') {
          optionCalls++
          return page(offset === 0 ? options.slice(0, 1) : options.slice(1), offset === 0)
        }
        if (endpoint === 'GET /api/catalog/attributes/shade/options') return page([])
        if (endpoint === 'GET /api/catalog/products/editor-card/attributes') {
          valueReads++
          if (changeDuringComparison) {
            changeDuringComparison = false
            fixture.version++
          }
          return page(definitions.flatMap(definition => values[definition.id].map((value, position) => ({
            attribute_id: definition.id, slug: definition.slug, type: definition.type,
            unit: definition.unit, multiple: definition.multiple, position,
            value: definition.type === 'enum' ? options.find(o => o.id === value.option_id) : value,
          }))))
        }
        if (endpoint.startsWith('PUT /api/catalog/products/editor-card/attributes/')) {
          const key = url.pathname.split('/').at(-1)
          const data = request.postDataJSON()
          writes.push([key, data])
          if (forceConflict || fixture.version !== data.expected_version) {
            forceConflict = false
            fixture.version += 1
            return route.fulfill({ status: 409, json: { error: { code: 'VERSION_CONFLICT' } } })
          }
          values[key] = data.values
          fixture.version++
          return route.fulfill({ json: fixture })
        }
        unexpected.push(endpoint)
        return route.fulfill({ status: 500 })
      })
      const page = await context.newPage()
      await page.goto(origin + path)
      const details = page.getByRole('button', { name: 'Сведения о черновике: Черновик для характеристик' })
      await details.press('Enter')
      const editor = page.getByRole('region', { name: 'Редактирование характеристик карточки' })
      const choose = editor.getByLabel('Характеристика', { exact: true })
      const save = editor.getByRole('button', { name: 'Сохранить характеристику' })
      const row = index => editor.getByLabel('Значение ' + index, { exact: true })
      const addValue = editor.getByRole('button', { name: 'Добавить значение' })
      async function pressEnabled(button) {
        await expect(button).toBeEnabled()
        await button.press('Enter')
      }
      assert.equal(definitionCalls, 0)
      await editor.getByRole('button', { name: 'Изменить характеристику' }).press('Enter')
      await choose.selectOption('measure')
      await expect(row(1)).toHaveValue('2.125')
      await row(1).fill('9007199254740993,12345678')
      await save.press('Enter')
      await expect(editor.getByRole('status')).toContainText('Характеристика сохранена.')
      assert.deepEqual(writes[0], ['measure', { expected_version: 3, values: ['9007199254740993.12345678'] }])
      await save.press('Enter')
      await expect(editor.getByRole('status')).toContainText('Значения не изменились.')
      assert.equal(writes.length, 1)
      await choose.selectOption('available')
      await row(1).selectOption({ label: 'Нет' })
      await save.press('Enter')
      await expect(editor.getByRole('status')).toContainText('Характеристика сохранена.')
      assert.deepEqual(writes[1], ['available', { expected_version: 4, values: [false] }])
      await pressEnabled(editor.getByRole('button', { name: 'Ещё характеристики' }))
      await choose.selectOption('finish')
      await expect(row(1)).toHaveValue('option:oak')
      await pressEnabled(editor.getByRole('button', { name: 'Ещё варианты' }))
      await pressEnabled(addValue)
      await row(2).selectOption({ label: 'Ясень' })
      await save.press('Enter')
      await expect(editor.getByRole('status')).toContainText('Характеристика сохранена.')
      assert.deepEqual(writes[2], ['finish', { expected_version: 5, values: [{ option_id: 'oak' }, { option_id: 'ash' }] }])
      assert.equal(definitionCalls, 2)
      assert.equal(optionCalls, 2)
      forceConflict = true
      await editor.getByRole('button', { name: 'Удалить значение 1', exact: true }).press('Enter')
      await save.press('Enter')
      await expect(editor.getByRole('alert')).toContainText('Черновик изменился')
      await expect(save).toBeDisabled()
      await expect(row(1)).toHaveValue('option:ash')
      assert.equal(writes.length, 4)
      const compare = editor.getByRole('button', { name: 'Сверить с сервером' })
      const comparison = editor.getByRole('group', { name: 'Сверка значений' })
      const readsBeforeComparison = [detailReads, valueReads]
      if (width === 360) failComparison = true
      else changeDuringComparison = true
      await compare.press('Enter', { timeout: 5000 })
      await expect(editor.getByRole('alert')).toContainText('Не удалось сверить')
      await expect(comparison).toHaveCount(0)
      await expect(row(1)).toHaveValue('option:ash')
      await expect(save).toBeDisabled()
      assert.equal(writes.length, 4)
      await compare.press('Enter', { timeout: 5000 })
      await expect(comparison.getByText('Ваши значения')).toBeVisible()
      await expect(comparison.getByText('Сохранено на сервере')).toBeVisible()
      await expect(comparison.getByText('Дуб', { exact: true })).toHaveCount(1)
      await expect(comparison.getByText('Ясень', { exact: true })).toHaveCount(2)
      await expect(row(1)).toHaveValue('option:ash')
      await expect(save).toBeDisabled()
      assert.deepEqual([detailReads, valueReads], [
        readsBeforeComparison[0] + (width === 360 ? 3 : 4),
        readsBeforeComparison[1] + (width === 360 ? 1 : 2),
      ])
      assert.equal(writes.length, 4)
      await details.press('Enter')
      await details.press('Enter')
      await editor.getByRole('button', { name: 'Изменить характеристику' }).press('Enter')
      await pressEnabled(editor.getByRole('button', { name: 'Ещё характеристики' }))
      await choose.selectOption('finish')
      // The persisted variant on a later page is not silently discarded.
      await expect(row(2)).toHaveValue('option:ash')
      await editor.getByRole('button', { name: 'Удалить значение 2', exact: true }).press('Enter')
      await editor.getByRole('button', { name: 'Удалить значение 1', exact: true }).press('Enter')
      await save.press('Enter')
      await expect(editor.getByRole('status')).toContainText('Характеристика сохранена.')
      const reopenedVersion = width === 360 ? 7 : 8
      assert.deepEqual(writes[4], ['finish', { expected_version: reopenedVersion, values: [] }])
      for (const [index, attribute, typed, stored] of [
        [5, 'shade', '#a1B2c3', '#A1B2C3'], [6, 'date', '2028-02-29', '2028-02-29'], [7, 'label', 'Хлопок', 'Хлопок'],
      ]) {
        await choose.selectOption(attribute)
        await pressEnabled(addValue)
        await row(1).fill(typed)
        await save.press('Enter')
        await expect(editor.getByRole('status')).toContainText('Характеристика сохранена.')
        assert.deepEqual(writes[index], [attribute, { expected_version: reopenedVersion + index - 4, values: [stored] }])
      }
      assert.equal(writes.length, 8)
      assert.deepEqual(unexpected, [])
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
    } finally {
      await context.close()
    }
  }
  console.log('14 catalog browser scenarios passed (isolated API fixtures; includes versioned product attribute editing and read-only conflict comparison).')
} finally {
  try { await browser?.close() } finally { await server.close() }
}
