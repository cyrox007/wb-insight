import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { chromium, expect } from 'playwright/test'
import { preview } from 'vite'

const server = await preview({ configFile: false, preview: { host: '127.0.0.1', port: 0 } })
const origin = 'http://127.0.0.1:' + server.httpServer.address().port
const browser = await chromium.launch({ executablePath: process.env.WB_QA_BROWSER || undefined })
const evidence = process.env.WB_OFFER_EVIDENCE
const base = '/api/catalog/products/card'
const definitions = [
  ['material', 'string', false], ['density', 'number', true], ['active', 'boolean', true],
  ['made', 'date', true], ['shade', 'color', true], ['surface', 'enum', true],
  ['packages', 'string', true], ['size', 'enum', true], ['former', 'string', false],
].map(([id, type, allow_offer_override]) => ({
  id, slug: id, type, allow_offer_override, allow_custom: type === 'color', required: id === 'surface',
  multiple: id === 'packages', unit: id === 'density' ? 'г/м²' : null,
}))
const axisOption = { id: 'm', label: 'M' }
const surface = { id: 'oak', label: 'Дуб' }

try {
  for (const width of [360, 390, 768, 1024, 1280, 1440]) {
    const context = await browser.newContext({ viewport: { width, height: 900 }, reducedMotion: 'reduce' })
    try {
      const fixture = { id: 'card', title: 'Группа для проверки', kind: 'variable', status: 'draft', version: 5 }
      const offers = [1, 2].map(n => ({ id: 'sku' + n, sku: 'SKU-' + n, product_id: 'card', status: 'draft', version: 2 }))
      const inherited = { material: ['Хлопок'], density: ['180'], packages: ['А', 'Б'] }
      const explicit = { sku1: { density: ['220'], former: ['Историческое'], size: [axisOption] }, sku2: {} }
      if (width === 768) delete explicit.sku1.density
      const reads = []
      const catalogEndpoints = []
      const puts = []
      const unexpected = []
      let conflict = ''
      let failRead = false
      let failEffective = false
      let holdExplicit = null
      let duringRead = false
      let mutateDuringPrepare = false
      let mutateDuringSelection = false
      let failWrite = false
      let hold = null
      const summary = (values, id, type) => values.map((value, position) => {
        const d = definitions.find(row => row.id === id)
        return { attribute_id: id, slug: d.slug, type: d.type, unit: d.unit, multiple: d.multiple, position, value, ...type }
      })
      const rows = (state, type) => Object.entries(state).flatMap(([id, values]) => summary(values, id, type))
      await context.route('**/*', async route => {
        const request = route.request()
        const url = new URL(request.url())
        if (url.origin !== origin) return route.abort()
        if (!url.pathname.startsWith('/api/')) return route.continue()
        const endpoint = request.method() + ' ' + url.pathname
        if (url.pathname.startsWith('/api/catalog/')) catalogEndpoints.push(endpoint)
        const page = list => {
          const limit = Number(url.searchParams.get('limit'))
          const offset = Number(url.searchParams.get('offset'))
          return route.fulfill({ json: { items: list.slice(offset, offset + limit), limit, offset, has_more: list.length > offset + limit } })
        }
        if (endpoint === 'POST /api/auth/refresh') return route.fulfill({ json: {
          access_token: 'fixture', user: { id: 'seller', roles: ['user'], full_name: 'Тестовый продавец' },
        } })
        if (endpoint === 'GET /api/dashboard/profile/') {
          return route.fulfill({ json: { tokens: [], capabilities: { catalog_list: true, catalog_write: true } } })
        }
        if (endpoint.startsWith('GET /api/dashboard/')) return route.fulfill({ json: { stats: {} } })
        if (endpoint === 'GET /api/catalog/products') return page([fixture])
        if (endpoint === 'GET ' + base) {
          if (failRead) {
            failRead = false
            return route.fulfill({ status: 503 })
          }
          return route.fulfill({ json: fixture })
        }
        if (endpoint === 'GET ' + base + '/offers') return page(offers)
        if (endpoint === 'GET ' + base + '/variant-axes') {
          if (mutateDuringPrepare) { fixture.version++; mutateDuringPrepare = false }
          return page([{ attribute_id: 'size' }])
        }
        if (endpoint === 'GET ' + base + '/attributes') {
          if (mutateDuringSelection) { offers[0].version++; mutateDuringSelection = false }
          return page(rows(inherited))
        }
        if (endpoint === 'GET /api/catalog/attributes') return page(definitions)
        if (endpoint.endsWith('/surface/options')) return page([surface])
        if (endpoint.endsWith('/shade/options')) return page([])
        if (endpoint.startsWith('GET ' + base + '/offers/')) {
          const [id, resource] = url.pathname.substring(base.length + '/offers/'.length).split('/')
          reads.push([id, resource])
          if (resource === 'attributes') {
            if (duringRead) {
              duringRead = false
              fixture.version++
            }
            const result = rows(explicit[id])
            if (holdExplicit && id === 'sku1') {
              const pending = holdExplicit
              holdExplicit = null
              await pending
              if (request.failure()) return
            }
            return page(result).catch(() => {})
          }
          if (resource === 'effective-attributes') {
            if (failEffective && id === 'sku1') {
              failEffective = false
              return route.fulfill({ status: 503 })
            }
            const result = Object.keys({ ...inherited, ...explicit[id] }).flatMap(key => {
              const own = Object.hasOwn(explicit[id], key)
              const values = own ? explicit[id][key] : inherited[key]
              const allowed = key !== 'size' && definitions.find(row => row.id === key).allow_offer_override
              return summary(values, key, {
                source: own ? 'offer' : 'product', allow_offer_override: allowed, policy_conflict: key === 'former',
              })
            })
            if (hold && id === 'sku1') await hold
            if (request.failure()) return
            return page(result).catch(() => {})
          }
        }
        if (endpoint.startsWith('PUT ' + base + '/offers/')) {
          const [id, , attr] = url.pathname.substring(base.length + '/offers/'.length).split('/')
          const offered = offers.find(row => row.id === id)
          const data = request.postDataJSON()
          puts.push({ id, attr, ...data })
          if (failWrite) { failWrite = false; return route.abort('failed') }
          if (conflict === 'product') { fixture.version++; conflict = '' }
          if (conflict === 'offer') { offered.version++; conflict = '' }
          if (data.expected_version !== offered.version || data.expected_product_version !== fixture.version) {
            return route.fulfill({ status: 409, json: { error: { code: 'VERSION_CONFLICT' } } })
          }
          if (attr === 'surface' && !data.values.length) {
            return route.fulfill({ status: 422, json: { error: { message: 'Обязательная характеристика останется незаполненной' } } })
          }
          if (data.values.length) explicit[id][attr] = data.values.map(value => value.option_id ? surface : value)
          else delete explicit[id][attr]
          offered.version++
          return route.fulfill({ json: offered })
        }
        unexpected.push(endpoint)
        return route.abort()
      })
      const browserPage = await context.newPage()
      await browserPage.goto(origin + '/dashboard/catalog')
      await browserPage.getByRole('button', { name: /Сведения о черновике: Группа для проверки/ }).press('Enter')
      assert.equal(reads.length, 0)
      await browserPage.getByRole('button', { name: 'Показать SKU' }).press('Enter')
      const opener = n => browserPage.getByRole('button', { name: 'Итоговые характеристики: SKU-' + n })
      await expect(opener(1)).toBeVisible()
      assert.equal(reads.length, 0)
      await opener(1).press('Enter')
      const effective = n => browserPage.getByRole('region', { name: 'Итоговые характеристики ТП: SKU-' + n })
      await expect(effective(1)).toContainText(width === 768 ? '180 г/м²' : '220 г/м²')
      await expect(effective(1)).toContainText('Конфликт политики')
      await expect(effective(1)).toContainText('Наследуется от товара')
      const editor = browserPage.getByRole('region', { name: 'Редактирование характеристик ТП: SKU-1' })
      await editor.getByRole('button', { name: 'Изменить характеристику ТП' }).press('Enter')
      const attribute = editor.getByRole('combobox', { name: 'Характеристика', exact: true })
      const pick = async id => { await attribute.selectOption(id); await expect(editor.getByRole('group', { name: 'Индивидуальные значения ТП' })).toBeVisible() }
      const submit = () => editor.getByRole('button', { name: 'Сохранить характеристику' }).click()
      const reset = () => editor.getByRole('button', { name: 'Вернуть значение товара' }).click()
      const row = (n = 1) => editor.getByLabel('Значение ' + n, { exact: true })
      await pick('density')
      await expect(editor).toContainText('Значение товара: 180')
      await expect(attribute.locator('option[value="size"]')).toHaveCount(0)
      await expect(attribute.locator('option[value="material"]')).toHaveCount(0)
      await submit()
      assert.equal(puts.length, 0)
      if (evidence) {
        await mkdir(evidence, { recursive: true })
        await browserPage.locator('#offer-effective-sku1').screenshot({ path: evidence + '/WB-TP-' + width + '.png' })
      }
      assert.equal(await browserPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
      if (width === 390) {
        await row().fill('123456789012345678901234.12500001')
        await submit()
        await expect(effective(1)).toContainText('123456789012345678901234,12500001')
        assert.deepEqual(puts[0], { id: 'sku1', attr: 'density', expected_version: 2, expected_product_version: 5, values: ['123456789012345678901234.12500001'] })
        await reset()
        await expect(effective(1)).toContainText('180 г/м²')
        await pick('density')
        await editor.getByRole('button', { name: 'Добавить значение' }).click()
        await row().fill('0')
        await submit()
        await expect(effective(1).getByText('0 г/м²', { exact: true })).toBeVisible()
        for (const [id, value] of [['active', false], ['made', '2028-02-29'], ['shade', '#aabbcc'], ['surface', 'option:oak'], ['packages', 'X']]) {
          await pick(id)
          await editor.getByRole('button', { name: 'Добавить значение' }).click()
          if (id === 'active') await row().selectOption({ label: 'Нет' })
          else if (id === 'surface') await row().selectOption(value)
          else await row().fill(value)
          await submit()
          await expect(editor).toContainText('Характеристика сохранена.')
        }
        await reset()
        await expect(effective(1)).toContainText('Наследуется от товара')
        await pick('packages')
        await editor.getByRole('button', { name: 'Добавить значение' }).click()
        await row().fill('X')
        await editor.getByRole('button', { name: 'Добавить значение' }).click()
        await row(2).fill('Y')
        await editor.getByRole('button', { name: 'Поднять значение 2' }).click()
        // Нажатие завершает событие UI, а не асинхронный PUT.
        const beforeReorder = puts.length
        const [reorderResponse] = await Promise.all([
          browserPage.waitForResponse(response => response.request().method() === 'PUT' &&
            new URL(response.url()).pathname === base + '/offers/sku1/attributes/packages'),
          submit(),
        ])
        assert.equal(reorderResponse.status(), 200)
        assert.equal(puts.length, beforeReorder + 1)
        assert.deepEqual(puts.at(-1).values, ['Y', 'X'])
        await expect(editor).toContainText('Характеристика сохранена.')
        await pick('surface')
        await reset()
        await expect(editor).toContainText('Обязательная характеристика останется незаполненной')
        await pick('former')
        await expect(editor).toContainText('можно только вернуть значение товара')
        await reset()
        await expect(effective(1)).not.toContainText('Конфликт политики')
        await pick('density')
        await row().fill('222')
        conflict = 'product'
        await submit()
        await expect(editor).toContainText('Черновик изменился.')
        await expect(editor.getByRole('button', { name: 'Сохранить характеристику' })).toBeDisabled()
        let count = puts.length
        failRead = true
        await editor.getByRole('button', { name: 'Сверить с сервером' }).click()
        await expect(editor).toContainText('Не удалось сверить значения.')
        duringRead = true
        await editor.getByRole('button', { name: 'Сверить с сервером' }).click()
        await expect(editor).toContainText('Не удалось сверить значения.')
        await editor.getByRole('button', { name: 'Сверить с сервером' }).click()
        await expect(editor.getByRole('group', { name: 'Сверка значений' })).toContainText('222')
        await expect(editor.getByRole('group', { name: 'Сверка значений' })).toContainText('Итоговые значения на сервере')
        assert.equal(puts.length, count)
        browserPage.once('dialog', dialog => dialog.accept())
        await editor.getByRole('button', { name: 'Закрыть редактор характеристики' }).click()
        await editor.getByRole('button', { name: 'Изменить характеристику ТП' }).click()
        await pick('density')
        await row().fill('333')
        conflict = 'offer'
        await submit()
        await expect(editor).toContainText('Черновик изменился.')
        count = puts.length
        await editor.getByRole('button', { name: 'Сверить с сервером' }).click()
        await expect(editor.getByRole('group', { name: 'Сверка значений' })).toContainText('333')
        assert.equal(puts.length, count)
        browserPage.once('dialog', dialog => dialog.accept())
        await browserPage.getByRole('button', { name: 'Закрыть итоговые характеристики' }).click()
        await expect(opener(1)).toBeFocused()
        let release
        hold = new Promise(resolve => { release = resolve })
        const beforeSlow = reads.length
        await opener(1).click()
        await expect.poll(() => reads.length).toBe(beforeSlow + 1)
        const cancelled = browserPage.waitForEvent('requestfailed', request => request.url().includes('sku1/effective-attributes'))
        await opener(2).click()
        await cancelled
        release()
        await expect(effective(2)).toContainText('180 г/м²')
        await expect(effective(2)).not.toContainText('333')
        assert.equal(explicit.sku2.density, undefined)
      }
      if (width === 768) {
        const reloadEditor = editor.getByRole('button', { name: 'Повторить загрузку редактора' })
        const explicitList = browserPage.getByRole('region', { name: 'Характеристики ТП: SKU-1', exact: true })
        const showExplicit = explicitList.getByRole('button', { name: 'Показать характеристики ТП', exact: true })
        const catalogueList = 'GET /api/catalog/products'
        const mismatch = 'Данные товара или ТП изменились во время чтения.'
        const selected = editor.getByRole('group', { name: 'Индивидуальные значения ТП' })
        const readCount = (from, offer, resource) => reads.slice(from).filter(
          ([id, kind]) => id === offer && kind === resource,
        ).length
        const assertOnlyCurrentOffer = (from, httpFrom) => {
          assert(reads.slice(from).every(([id]) => id === 'sku1'), 'Перезагрузка затронула соседние ТП')
          assert(!catalogEndpoints.slice(httpFrom).includes(catalogueList), 'Перезагрузка запросила весь каталог')
          assert.equal(puts.length, 0, 'Чтение не должно сохранять изменения')
        }

        // Изменение родительского значения в другой сессии. Переход на выбранную
        // характеристику выявляет устаревшую версию; неоткрытый список остаётся ленивым.
        await pick('active')
        inherited.density = ['190']
        fixture.version++
        await attribute.selectOption('density')
        await expect(editor).toContainText(mismatch)
        const beforeFailed = reads.length
        failRead = true
        await reloadEditor.click()
        await expect(editor).toContainText('Не удалось подготовить редактор ТП.')
        assert.equal(readCount(beforeFailed, 'sku1', 'effective-attributes'), 0)
        assert.equal(puts.length, 0)

        let readFrom = reads.length
        let httpFrom = catalogEndpoints.length
        await reloadEditor.click()
        await expect(editor).toContainText('Значение товара: 190')
        await expect(effective(1)).toContainText('190 г/м²')
        await expect(effective(1)).not.toContainText('180 г/м²')
        await expect(attribute).toHaveValue('density')
        await expect(attribute).toBeFocused()
        await expect(showExplicit).toBeVisible()
        assert.equal(readCount(readFrom, 'sku1', 'attributes'), 1, 'Только редактор читает сохранённые значения')
        assert.equal(readCount(readFrom, 'sku1', 'effective-attributes'), 1)
        assertOnlyCurrentOffer(readFrom, httpFrom)

        // Первый запрос явных значений уже ушёл. Пока он в работе, на сервере
        // записано новое значение и версия; повторное чтение должно отменить старое.
        let releaseExplicit
        holdExplicit = new Promise(resolve => { releaseExplicit = resolve })
        const beforeExplicit = reads.length
        await showExplicit.click()
        await expect.poll(() => readCount(beforeExplicit, 'sku1', 'attributes')).toBe(1)
        explicit.sku1.density = ['231']
        offers[0].version++
        await attribute.selectOption('active')
        await expect(editor).toContainText(mismatch)
        const cancelledExplicit = browserPage.waitForEvent('requestfailed', request => request.url().includes('sku1/attributes'))
        readFrom = reads.length
        httpFrom = catalogEndpoints.length
        try {
          await reloadEditor.click()
          await cancelledExplicit
        } finally {
          releaseExplicit()
        }
        await expect(selected).toBeVisible()
        await expect(effective(1)).toContainText('231 г/м²')
        await expect(explicitList).toContainText('231 г/м²')
        assert.equal(readCount(readFrom, 'sku1', 'attributes'), 2, 'Редактор и ранее открытый список перечитали значения')
        assertOnlyCurrentOffer(readFrom, httpFrom)
        await pick('density')
        await expect(row()).toHaveValue('231')

        // Неподтверждённое обновление списка не выдаёт старую строку за свежую.
        explicit.sku1.density = ['238']
        offers[0].version++
        await attribute.selectOption('active')
        await expect(editor).toContainText(mismatch)
        failEffective = true
        await reloadEditor.click()
        await expect(selected).toBeVisible()
        await expect(effective(1)).toContainText('Не удалось прочитать итоговые характеристики')
        await expect(effective(1)).not.toContainText('231 г/м²')
        await expect(explicitList).toContainText('238 г/м²')
        await effective(1).getByRole('button', { name: 'Повторить', exact: true }).click()
        await expect(effective(1)).toContainText('238 г/м²')
        assert.equal(puts.length, 0)

        // Повторная загрузка нужна и при ошибке прочтения без смены версий:
        // это явное чтение, оно не делает PUT и не грузит соседние ТП.
        await pick('density')
        await editor.getByRole('button', { name: 'Закрыть редактор характеристики' }).click()
        failRead = true
        await editor.getByRole('button', { name: 'Изменить характеристику ТП' }).click()
        await expect(editor).toContainText('Не удалось подготовить редактор ТП.')
        readFrom = reads.length
        httpFrom = catalogEndpoints.length
        await reloadEditor.click()
        await expect.poll(() => readCount(readFrom, 'sku1', 'effective-attributes')).toBe(1)
        await expect(effective(1)).toContainText('238 г/м²')
        assertOnlyCurrentOffer(readFrom, httpFrom)

        // Держим именно обновление итогов после повторной загрузки редактора;
        // после быстрого перехода к другому SKU первый запрос отменяется.
        await pick('density')
        explicit.sku1.density = ['244']
        offers[0].version++
        await attribute.selectOption('active')
        await expect(editor).toContainText(mismatch)
        let releaseEffective
        hold = new Promise(resolve => { releaseEffective = resolve })
        readFrom = reads.length
        httpFrom = catalogEndpoints.length
        try {
          await reloadEditor.click()
          await expect.poll(() => readCount(readFrom, 'sku1', 'effective-attributes')).toBe(1)
          await expect(selected).toBeVisible()
          assertOnlyCurrentOffer(readFrom, httpFrom)
          const cancelledEffective = browserPage.waitForEvent(
            'requestfailed', request => request.url().includes('sku1/effective-attributes'),
          )
          await opener(2).click()
          await cancelledEffective
        } finally {
          hold = null
          releaseEffective()
        }
        await expect(effective(1)).toHaveCount(0)
        await expect(effective(2)).toContainText('190 г/м²')
        await expect(effective(2)).not.toContainText('244')
        assert.equal(puts.length, 0)
      }
      if ([390, 1280].includes(width)) {
        const go = path => browserPage.evaluate(path => document.querySelector('#app').__vue_app__.config.globalProperties.$router.push(path), path)
        const profile = '/dashboard/profile'
        const catalog = '/dashboard/catalog'
        const close = () => editor.getByRole('button', { name: 'Закрыть редактор характеристики' }).click()
        if (width === 1280) await close()
        await go(profile)
        await go(catalog)
        await go(profile)
        await browserPage.evaluate(() => history.back())
        await expect(browserPage).toHaveURL(origin + catalog)
        await browserPage.getByRole('button', { name: /Сведения о черновике: Группа для проверки/ }).click()
        await browserPage.getByRole('button', { name: 'Показать SKU' }).click()
        await opener(1).click()
        const open = () => editor.getByRole('button', { name: 'Изменить характеристику ТП' }).click()
        const reloadEditor = () => editor.getByRole('button', { name: 'Повторить загрузку редактора' }).click()
        const before = puts.length
        mutateDuringPrepare = true
        await open()
        await expect(editor).toContainText('Данные товара или ТП изменились во время чтения.')
        await expect(attribute).toBeDisabled()
        await expect(editor.getByRole('button', { name: 'Сохранить характеристику' })).toHaveCount(0)
        await reloadEditor()
        mutateDuringSelection = true
        await attribute.selectOption('density')
        await expect(editor).toContainText('Данные товара или ТП изменились во время чтения.')
        await expect(editor).not.toContainText('Значение товара:')
        assert.equal(puts.length, before)
        await reloadEditor()
        await expect(editor).toContainText('Значение товара: 180')
        await row().fill('251')
        const cancelNavigation = async action => {
          const prompt = browserPage.waitForEvent('dialog')
          const leaving = action()
          const dialog = await prompt
          assert.match(dialog.message(), /несохранённые изменения ТП/)
          await dialog.dismiss()
          await leaving
          await expect(browserPage).toHaveURL(origin + catalog)
          await expect(row()).toHaveValue('251')
        }
        await cancelNavigation(() => go(profile))
        await cancelNavigation(() => browserPage.evaluate(() => history.back()))
        await cancelNavigation(() => browserPage.evaluate(() => history.forward()))
        await cancelNavigation(() => opener(2).click())

        const unloadIsBlocked = () => browserPage.evaluate(() =>
          !window.dispatchEvent(new Event('beforeunload', { cancelable: true })))
        assert.equal(await unloadIsBlocked(), true)

        // Ревизия соседнего SKU не меняет версию редактируемого предложения или товара.
        offers[1].version++
        await submit()
        await expect(editor).toContainText('Характеристика сохранена.')
        assert.equal(puts.length, before + 1)
        assert.equal(await unloadIsBlocked(), false)
        await submit()
        assert.equal(puts.length, before + 1)

        await row().fill('252')
        failWrite = true
        await submit()
        await expect(editor).toContainText('Не удалось подтвердить сохранение.')
        await expect(row()).toHaveValue('252')
        await expect(editor.getByRole('button', { name: 'Сохранить характеристику' })).toBeDisabled()
        assert.equal(await unloadIsBlocked(), true)
        assert.equal(puts.length, before + 2)
      }
      assert.deepEqual(unexpected, [])
      console.log(width + ' px: просмотр/редактирование ТП; без переполнения и лишних сетевых запросов')
    } finally {
      await context.close()
    }
  }
} finally {
  await browser.close()
  server.httpServer.close()
}
