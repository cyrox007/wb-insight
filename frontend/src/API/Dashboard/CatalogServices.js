import $api from '..'

const offerPath = (productId, offerId) => '/catalog/products/' + encodeURIComponent(productId)
    + '/offers/' + encodeURIComponent(offerId)

export default class CatalogServices {
    static list(params, signal) {
        return $api.get('/catalog/products', { params, signal })
    }

    static createDraft(data, signal) {
        return $api.post('/catalog/products', data, { signal, timeout: 15000 })
    }

    static updateDraft(id, data, signal) {
        return $api.patch('/catalog/products/' + encodeURIComponent(id), data, { signal, timeout: 15000 })
    }

    static listProductAttributes(id, params, signal) {
        return $api.get('/catalog/products/' + encodeURIComponent(id) + '/attributes', { params, signal })
    }

    static listAttributeDefinitions(params, signal) {
        return $api.get('/catalog/attributes', { params, signal })
    }

    static listAttributeOptions(attributeId, params, signal) {
        return $api.get('/catalog/attributes/' + encodeURIComponent(attributeId) + '/options', { params, signal })
    }

    static setProductAttribute(productId, attributeId, data, signal) {
        const path = '/catalog/products/' + encodeURIComponent(productId) + '/attributes/' + encodeURIComponent(attributeId)
        return $api.put(path, data, { signal, timeout: 15000 })
    }

    static listOfferAttributes(productId, offerId, params, signal) {
        return $api.get(offerPath(productId, offerId) + '/attributes', { params, signal })
    }

    static listEffectiveOfferAttributes(productId, offerId, params, signal) {
        return $api.get(offerPath(productId, offerId) + '/effective-attributes', { params, signal })
    }

    static setOfferAttribute(productId, offerId, attributeId, data, signal) {
        return $api.put(offerPath(productId, offerId) + '/attributes/' + encodeURIComponent(attributeId),
            data, { signal, timeout: 15000 })
    }

    static listVariantAxes(id, params, signal) {
        return $api.get('/catalog/products/' + encodeURIComponent(id) + '/variant-axes', { params, signal })
    }

    static listOffers(id, params, signal) {
        return $api.get('/catalog/products/' + encodeURIComponent(id) + '/offers', { params, signal })
    }

    static listRevisions(id, params, signal) {
        return $api.get('/catalog/products/' + encodeURIComponent(id) + '/revisions', { params, signal })
    }

    static listOfferRevisions(productId, offerId, params, signal) {
        const path = '/catalog/products/' + encodeURIComponent(productId)
            + '/offers/' + encodeURIComponent(offerId) + '/revisions'
        return $api.get(path, { params, signal })
    }

    static activationPreview(id, signal) {
        return $api.get('/catalog/products/' + encodeURIComponent(id) + '/activation-preview', { signal })
    }

    static archivePreview(id, signal) {
        return $api.get('/catalog/products/' + encodeURIComponent(id) + '/archive-preview', { signal })
    }

    static deletePreview(id, signal) {
        return $api.get('/catalog/products/' + encodeURIComponent(id) + '/preview-delete', { signal })
    }

    static archiveDraft(id, data, signal) {
        return $api.post('/catalog/products/' + encodeURIComponent(id) + '/archive', data, { signal, timeout: 15000 })
    }

    static restoreDraft(id, data, signal) {
        return $api.post('/catalog/products/' + encodeURIComponent(id) + '/restore', data, { signal, timeout: 15000 })
    }

    static detail(id, signal) {
        return $api.get('/catalog/products/' + encodeURIComponent(id), { signal })
    }
}
