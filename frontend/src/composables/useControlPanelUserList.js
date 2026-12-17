import { computed, reactive, ref } from 'vue'

export function useControlPanelUserList({ CP_Users, timers = window }) {
	const isLoading = ref(false)
	const loadError = ref('')
	const users = ref([])
	const total = ref(0)
	const limit = ref(50)
	const offset = ref(0)

	const filters = reactive({
		search: '',
		active: '',
		verified: '',
		staff: '',
		entity_type: '',
		role: '',
	})

	const sorting = reactive({
		by: 'created_at',
		order: 'desc',
	})

	let filterTimer = null
	let loadGeneration = 0


	const hasFilters = computed(() =>
		Object.values(filters).some(value => String(value).trim() !== '')
	)
	const currentPage = computed(() => Math.floor(offset.value / limit.value) + 1)
	const pageCount = computed(() => Math.max(1, Math.ceil(total.value / limit.value)))
	const canGoBack = computed(() => offset.value > 0)
	const canGoForward = computed(() => offset.value + users.value.length < total.value)
	const visibleRange = computed(() => {
		if (!total.value || !users.value.length) return '0'
		const start = offset.value + 1
		const end = offset.value + users.value.length
		return `${start}–${end} из ${total.value}`
	})


	function requestParams() {
		const params = {
			limit: limit.value,
			offset: offset.value,
			sort_by: sorting.by,
			sort_order: sorting.order,
		}
		const search = filters.search.trim()
		if (search) params.search = search
		if (filters.active !== '') params.active = filters.active === 'true'
		if (filters.verified !== '') params.verified = filters.verified === 'true'
		if (filters.staff !== '') params.staff = filters.staff === 'true'
		if (filters.entity_type) params.entity_type = filters.entity_type
		if (filters.role) params.role = filters.role
		return params
	}

	async function loadUsers() {
		const generation = ++loadGeneration
		isLoading.value = true
		loadError.value = ''
		try {
			const response = await CP_Users.getUserList(requestParams())
			if (generation !== loadGeneration) return
			if (response.data?.status !== 'success' || !Array.isArray(response.data?.user_list)) {
				throw new Error('Некорректный ответ API пользователей')
			}
			users.value = response.data.user_list
			total.value = Number(response.data?.total ?? users.value.length)
			limit.value = Number(response.data?.limit ?? limit.value)
			offset.value = Number(response.data?.offset ?? offset.value)
		} catch (error) {
			if (generation !== loadGeneration) return
			console.error('Ошибка загрузки пользователей:', error)
			users.value = []
			total.value = 0
			loadError.value =
				error.response?.data?.error?.message ||
				'Не удалось загрузить список пользователей. Проверьте API панели управления.'
		} finally {
			if (generation === loadGeneration) isLoading.value = false
		}
	}

	function scheduleFilterReload() {
		if (filterTimer) timers.clearTimeout(filterTimer)
		filterTimer = timers.setTimeout(async () => {
			offset.value = 0
			await loadUsers()
		}, 300)
	}

	function resetFilters() {
		filters.search = ''
		filters.active = ''
		filters.verified = ''
		filters.staff = ''
		filters.entity_type = ''
		filters.role = ''
	}

	function toggleSort(field) {
		if (filterTimer) timers.clearTimeout(filterTimer)
		if (sorting.by === field) {
			sorting.order = sorting.order === 'asc' ? 'desc' : 'asc'
		} else {
			sorting.by = field
			sorting.order = field === 'created_at' ? 'desc' : 'asc'
		}
		offset.value = 0
		loadUsers()
	}

	function sortIndicator(field) {
		if (sorting.by !== field) return '↕'
		return sorting.order === 'asc' ? '↑' : '↓'
	}

	async function previousPage() {
		if (!canGoBack.value || isLoading.value) return
		offset.value = Math.max(0, offset.value - limit.value)
		await loadUsers()
	}

	async function nextPage() {
		if (!canGoForward.value || isLoading.value) return
		offset.value += limit.value
		await loadUsers()
	}

	function cancelFilterReload() {
		if (filterTimer) timers.clearTimeout(filterTimer)
	}

	return {
		isLoading,
		loadError,
		users,
		total,
		limit,
		offset,
		filters,
		sorting,
		hasFilters,
		currentPage,
		pageCount,
		canGoBack,
		canGoForward,
		visibleRange,
		loadUsers,
		scheduleFilterReload,
		resetFilters,
		toggleSort,
		sortIndicator,
		previousPage,
		nextPage,
		cancelFilterReload,
	}
}
