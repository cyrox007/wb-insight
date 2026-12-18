import $api from '..'

export default class CatalogServices {
    static list(params, signal) {
        return $api.get('/catalog/products', { params, signal })
    }
}
