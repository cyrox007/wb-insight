"""Снимок предпросмотра и архивные предупреждения на настоящей PostgreSQL."""
import asyncio

import pytest
from sqlalchemy import delete

from models.catalog import (
    CatalogAttributeDefinition, CatalogAttributeOption, CatalogOffer,
    CatalogOfferAttributeValue, CatalogProduct, CatalogProductVariantAxis,
)
from services import catalog_variant_axes_service as axes_service
from test_catalog_variant_axes_postgres import _ok, group, pytestmark


@pytest.mark.parametrize("dependency", ["product", "offer", "membership", "axes", "definition", "option", "value", "policy"])
async def test_axis_preview_observes_one_snapshot_without_blocking_writer(group, monkeypatch, dependency):
    proposal = group.body(["size", "color"])
    initial = _ok(await group.preview(proposal))
    original = axes_service._axis_context
    changed = False

    async def write_dependent_row():
        async with group.sessions() as db, db.begin():
            size, first = group.attrs["size"], group.offers[0]
            if dependency == "product":
                (await db.get(CatalogProduct, group.product.id)).version += 1
            elif dependency == "offer":
                (await db.get(CatalogOffer, first.id)).version += 1
            elif dependency == "membership":
                db.add(CatalogOffer(user_id=group.owner.id, product_id=group.product.id, sku="S08-NEW"))
            elif dependency == "axes":
                await db.execute(delete(CatalogProductVariantAxis).where(
                    CatalogProductVariantAxis.product_id == group.product.id,
                    CatalogProductVariantAxis.attribute_id == size.id,
                ))
            elif dependency == "definition":
                (await db.get(CatalogAttributeDefinition, size.id)).required = False
            elif dependency == "policy":
                (await db.get(CatalogAttributeDefinition, size.id)).allow_offer_override = False
            elif dependency == "option":
                (await db.get(CatalogAttributeOption, group.options["red"].id)).label = "Иное имя варианта"
            else:
                value = await db.get(CatalogOfferAttributeValue, (group.owner.id, first.id, size.id, 0))
                value.option_id = group.options["m"].id

    async def interleaved(*args, **kwargs):
        nonlocal changed
        if not changed:
            changed = True
            # Независимый коммит в середине HTTP-снимка должен завершиться без ожидания читателя.
            await asyncio.wait_for(write_dependent_row(), timeout=5)
        return await original(*args, **kwargs)

    monkeypatch.setattr(axes_service, "_axis_context", interleaved)
    observed = _ok(await group.preview(proposal))
    assert changed and observed == initial
    current = _ok(await group.preview(proposal))
    assert current["preview_token"] != initial["preview_token"]
    assert (await group.confirm(proposal, initial)).status_code == 409


async def test_archive_missing_and_duplicate_warnings_do_not_touch_archive(group):
    archived = group.offers[-1]
    ids = {key: attr.id for key, attr in group.attrs.items()}
    reorder = group.body(["size", "color"])
    missing = _ok(await group.preview(reorder))
    assert missing["can_apply"]
    assert [row["offer_id"] for row in missing["archived_offers"]] == [str(archived.id)]
    assert {issue["attribute_id"] for issue in missing["warnings"] if issue["code"] == "MISSING_AXIS_VALUE"
            and not issue["blocking"] and str(archived.id) in issue["offer_ids"]} == {str(ids["size"]), str(ids["color"])}

    async with group.sessions() as db, db.begin():
        db.add_all([
            CatalogOfferAttributeValue(user_id=group.owner.id, offer_id=archived.id, attribute_id=ids[key],
                                       position=0, multiple=False, value_type=group.attrs[key].type,
                                       option_id=group.options[option].id)
            for key, option in (("color", "red"), ("size", "s"))
        ])
    current = _ok(await group.preview(reorder))
    assert current["can_apply"]
    assert any(not item["blocking"] and item["code"] == "DUPLICATE_VARIANT_COMBINATION"
               and set(item["offer_ids"]) == {str(archived.id), str(group.offers[0].id)}
               for item in current["warnings"])
    assert current["preview_token"] == missing["preview_token"]
    before = await group.snapshot()
    _ok(await group.confirm(reorder, current))
    after = await group.snapshot()
    assert [row for row in before[1] if row.id == archived.id] == [row for row in after[1] if row.id == archived.id]
    assert [row for row in before[3] if row.offer_id == archived.id] == [row for row in after[3] if row.offer_id == archived.id]
    assert before[5] == after[5]

    async with group.sessions() as db, db.begin():
        (await db.get(CatalogAttributeDefinition, ids["size"])).allow_offer_override = False
    material = [(offer, "material", str(n)) for n, offer in enumerate(group.offers[:4])]
    replacement = _ok(await group.preview(group.body(["color", "material"], material)))
    assert any(item["code"] == "OFFER_OVERRIDE_POLICY_CONFLICT" and not item["blocking"]
               and item["offer_ids"] == [str(archived.id)] for item in replacement["warnings"])
    assert any(item["code"] == "MISSING_AXIS_VALUE" and not item["blocking"]
               and item["offer_ids"] == [str(archived.id)] for item in replacement["warnings"])
