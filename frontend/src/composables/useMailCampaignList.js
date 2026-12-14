import { computed, ref } from 'vue'

// Список и журнал используют общие параметры выбранной кампании и редактора.
export function useMailCampaignList({ CP_Mail, setMessage, audiencePreview, scheduleAt }) {
	const campaigns = ref([])
	const campaignTotal = ref(0)
	const campaignOffset = ref(0)
	const campaignLimit = 20
	const campaignStatus = ref('')
	const selected = ref(null)
	const messages = ref([])
	const messageTotal = ref(0)
	const messageOffset = ref(0)
	const messageLimit = 50
	const messageStatus = ref('')
	const loading = ref(false)
	const error = ref('')

	const campaignPage = computed(() => Math.floor(campaignOffset.value / campaignLimit) + 1)
	const campaignPages = computed(() => Math.max(1, Math.ceil(campaignTotal.value / campaignLimit)))
	const messagePage = computed(() => Math.floor(messageOffset.value / messageLimit) + 1)
	const messagePages = computed(() => Math.max(1, Math.ceil(messageTotal.value / messageLimit)))

	async function loadCampaigns() {
		loading.value = true
		error.value = ''
		try {
			const params = { limit: campaignLimit, offset: campaignOffset.value }
			if (campaignStatus.value) params.status = campaignStatus.value
			const { data } = await CP_Mail.getCampaigns(params)
			if (data?.status !== 'success' || !Array.isArray(data?.campaigns)) throw new Error('Некорректный ответ API')
			campaigns.value = data.campaigns
			campaignTotal.value = Number(data.total || 0)
			if (selected.value) {
				selected.value = campaigns.value.find((item) => item.id === selected.value.id) || selected.value
			}
		} catch (e) {
			error.value = e.response?.data?.error?.message || e.message || 'Не удалось загрузить рассылки.'
		} finally {
			loading.value = false
		}
	}

	async function applyCampaignFilter() {
		campaignOffset.value = 0
		await loadCampaigns()
	}

	async function campaignPageDelta(delta) {
		const next = campaignOffset.value + delta * campaignLimit
		if (next < 0 || next >= campaignTotal.value) return
		campaignOffset.value = next
		await loadCampaigns()
	}

	async function loadMessages() {
		if (!selected.value) return
		try {
			const params = { limit: messageLimit, offset: messageOffset.value }
			if (messageStatus.value) params.status = messageStatus.value
			const { data } = await CP_Mail.getMessages(selected.value.id, params)
			if (data?.status !== 'success' || !Array.isArray(data?.messages)) throw new Error('Некорректный ответ API')
			messages.value = data.messages
			messageTotal.value = Number(data.total || 0)
		} catch (e) {
			setMessage(e.response?.data?.error?.message || 'Не удалось загрузить журнал доставки.', true)
		}
	}

	async function openCampaign(campaign) {
		selected.value = campaign
		audiencePreview.value = null
		messages.value = []
		messageOffset.value = 0
		messageStatus.value = ''
		scheduleAt.value = ''
		try {
			const { data: detail } = await CP_Mail.getCampaign(campaign.id)
			if (detail?.campaign) selected.value = detail.campaign
			await loadMessages()
		} catch (e) {
			setMessage(e.response?.data?.error?.message || 'Не удалось открыть рассылку.', true)
		}
	}

	async function applyMessageFilter() {
		messageOffset.value = 0
		await loadMessages()
	}

	async function messagePageDelta(delta) {
		const next = messageOffset.value + delta * messageLimit
		if (next < 0 || next >= messageTotal.value) return
		messageOffset.value = next
		await loadMessages()
	}

	async function previewSelectedAudience() {
		if (!selected.value) return
		try {
			const { data } = await CP_Mail.previewCampaign(selected.value.id)
			audiencePreview.value = data
		} catch (e) {
			setMessage(e.response?.data?.error?.message || 'Не удалось рассчитать аудиторию.', true)
		}
	}

	return {
		campaigns, campaignTotal, campaignOffset, campaignStatus, selected, messages, messageTotal, messageOffset, messageStatus, loading, error, campaignPage, campaignPages, messagePage, messagePages, loadCampaigns, applyCampaignFilter, campaignPageDelta, loadMessages, openCampaign, applyMessageFilter, messagePageDelta, previewSelectedAudience,
	}
}
