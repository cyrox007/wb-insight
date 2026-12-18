import $api from '..'

export default class CatalogServices {
    static list(params, signal) {
        return $api.get('/catalog/products', { params, signal })
    }

    static createDraft(data, signal) {
        return $api.post('/catalog/products', data, { signal, timeout: 15000 })
    }

    static detail(id, signal) {
        return $api.get('/catalog/products/' + encodeURIComponent(id), { signal })
    }
}
