import { defineStore } from 'pinia'
import { apiBaseURL } from '@/API'

const READ_PATHS = Object.freeze({
    meta: '/demo/meta',
    overview: '/dashboard/',
    charts: '/dashboard/charts',
    prices: '/dashboard/prices/',
    stocks: '/dashboard/stocks/',
    finance: '/dashboard/finance/',
    ads: '/dashboard/ads/',
    expenses: '/dashboard/expenses/',
    economy: '/dashboard/unity/',
    profile: '/dashboard/profile/',
})

async function demoRequest(path, options = {}) {
    let response
    try {
        response = await fetch(apiBaseURL + path, {
            credentials: 'omit',
            cache: 'no-store',
            redirect: 'error',
            ...options,
        })
    } catch {
        throw new Error('Не удалось подключиться к демонстрации.')
    }
    const unavailable = () => Object.assign(new Error('Демонстрация пока недоступна.'), {
        status: response.status,
    })
    // Прокси может вернуть HTML или пустое тело: статус 401 важен даже без JSON.
    if (!response.ok) throw unavailable()
    const payload = await response.json().catch(() => null)
    if (payload?.status !== 'success') throw unavailable()
    return payload
}

export const useDemoStore = defineStore('showcaseDemo', {
    state: () => ({
        accessToken: null,
        expiresAt: 0,
        metadata: null,
        generation: 0,
    }),
    actions: {
        async start() {
            this.end()
            const generation = this.generation
            const payload = await demoRequest('/demo/start', { method: 'POST' })
            if (this.generation !== generation) return null
            if (!payload.meta?.demo || !payload.meta?.read_only ||
                !payload.access_token || payload.expires_in !== 1800) {
                throw new Error('Не удалось открыть демонстрационную сессию.')
            }
            this.accessToken = payload.access_token
            this.expiresAt = Date.now() + payload.expires_in * 1000
            this.metadata = payload.meta
            return this.metadata
        },
        async read(name, params = {}) {
            if (!Object.hasOwn(READ_PATHS, name)) {
                throw new Error('Этот раздел недоступен в демо.')
            }
            if (!this.accessToken || Date.now() >= this.expiresAt) {
                this.end()
                throw new Error('Демонстрационная сессия истекла. Откройте демо ещё раз.')
            }
            const query = new URLSearchParams(params).toString()
            const generation = this.generation
            try {
                const path = READ_PATHS[name] + (query ? '?' + query : '')
                const payload = await demoRequest(path, {
                    headers: { Authorization: 'Bearer ' + this.accessToken },
                })
                return this.generation === generation ? payload : null
            } catch (error) {
                if (this.generation !== generation) return null
                if (error.status === 401) this.end()
                throw error
            }
        },
        end() {
            this.generation += 1
            this.accessToken = null
            this.expiresAt = 0
            this.metadata = null
        },
    },
})
