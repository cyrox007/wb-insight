import { reactive, ref } from 'vue'

// Состояние и операции себестоимости принадлежат одному экземпляру профиля.
export function useProfileCosts({ SellerInputsService, notify, inputDate }) {
  const costProducts = ref([])
  const isCostsLoading = ref(false)
  const isCostSaving = ref(false)
  const costForm = reactive({
    nm_id: '',
    seller_sku: '',
    product_name: '',
    cost_price: '',
    effective_from: '',
    comment: '',
  })
  const costFileInput = ref(null)

  function resetCostForm() {
    costForm.nm_id = ''
    costForm.seller_sku = ''
    costForm.product_name = ''
    costForm.cost_price = ''
    costForm.effective_from = inputDate(new Date())
    costForm.comment = ''
  }

  async function loadCosts() {
    isCostsLoading.value = true
    try {
      const end = new Date()
      const start = new Date(end)
      start.setDate(start.getDate() - 89)
      const response = await SellerInputsService.getCostProducts({
        start_date: inputDate(start),
        end_date: inputDate(end),
        limit: 200,
        offset: 0,
      })
      const result = response.data
      if (result.status === 'error') throw new Error(result.error?.message || 'Не удалось загрузить товары')
      costProducts.value = result.data?.items || []
    } catch (error) {
      notify.error(error.response?.data?.error?.message || error.message || 'Не удалось загрузить себестоимость')
    } finally {
      isCostsLoading.value = false
    }
  }

  function editCost(item) {
    costForm.nm_id = String(item.nm_id || '')
    costForm.seller_sku = item.seller_sku || ''
    costForm.product_name = item.product_name || ''
    costForm.cost_price = item.cost_price || ''
    costForm.effective_from = item.cost_effective_from || inputDate(new Date())
    costForm.comment = ''
    document.querySelector('.cost-form')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  async function saveCost() {
    const nmId = Number(costForm.nm_id)
    const cost = Number(costForm.cost_price)
    if (!Number.isInteger(nmId) || nmId <= 0) {
      notify.error('Укажите корректный nmId Wildberries')
      return
    }
    if (!Number.isFinite(cost) || cost < 0) {
      notify.error('Себестоимость не может быть отрицательной')
      return
    }
    if (!costForm.effective_from) {
      notify.error('Укажите дату, с которой действует себестоимость')
      return
    }

    isCostSaving.value = true
    try {
      const response = await SellerInputsService.saveCostPrices([{
        nm_id: nmId,
        seller_sku: costForm.seller_sku || null,
        product_name: costForm.product_name || null,
        cost_price: cost,
        effective_from: costForm.effective_from,
        comment: costForm.comment || null,
        currency: 'RUB',
      }])
      if (response.data.status === 'error') {
        notify.error(response.data.error?.message || 'Не удалось сохранить себестоимость')
        return
      }
      notify.success('Себестоимость сохранена с указанной даты')
      resetCostForm()
      await loadCosts()
    } catch (error) {
      notify.error(error.response?.data?.error?.message || 'Не удалось сохранить себестоимость')
    } finally {
      isCostSaving.value = false
    }
  }

  async function deleteCost(item) {
    if (!confirm(`Удалить всю историю себестоимости для nmId ${item.nm_id}?`)) return
    try {
      const response = await SellerInputsService.deleteCostPrice(item.nm_id)
      if (response.data.status === 'error') {
        notify.error(response.data.error?.message || 'Не удалось удалить себестоимость')
        return
      }
      notify.success('История себестоимости удалена')
      await loadCosts()
    } catch (error) {
      notify.error(error.response?.data?.error?.message || 'Не удалось удалить себестоимость')
    }
  }

  function chooseCostFile() {
    costFileInput.value?.click()
  }

  async function uploadCosts(event) {
    const file = event.target.files?.[0]
    if (!file) return
    isCostSaving.value = true
    try {
      const response = await SellerInputsService.uploadCostPrices(file)
      if (response.data.status === 'error') {
        notify.error(response.data.error?.message || 'Не удалось загрузить CSV')
        return
      }
      notify.success(`Загружено строк: ${response.data.data?.uploaded_count || 0}`)
      await loadCosts()
    } catch (error) {
      notify.error(error.response?.data?.error?.message || 'Не удалось загрузить CSV')
    } finally {
      isCostSaving.value = false
      event.target.value = ''
    }
  }

  return {
    costProducts, isCostsLoading, isCostSaving, costForm, costFileInput, resetCostForm, loadCosts, editCost, saveCost, deleteCost, chooseCostFile, uploadCosts,
  }
}
