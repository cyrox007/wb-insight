"""Правила категорий: PostgreSQL и публичный HTTP-контракт."""
import asyncio
from uuid import UUID, uuid4

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.dml import Delete
from sqlalchemy.exc import IntegrityError
import pytest

from models.catalog import (
    CatalogCategory, CatalogCategoryAttributeRule, CatalogCategoryAttributeValue, CatalogOfferAttributeValue,
    CatalogProduct, CatalogOffer, CatalogProductCategory, CatalogProductAttributeValue, CatalogAttributeDefinition,
)
from services import catalog_category_attribute_service as service, catalog_category_service as category_service
from services import catalog_draft_service as draft_service
from services.catalog_draft_common import CatalogDraftError
from test_catalog_categories_postgres import _create
from test_catalog_variant_axes_postgres import group, _ok, pytestmark


def rule_path(group, category, name):
    return f"/catalog/categories/{category['id']}/attributes/{group.attrs[name].id}"


async def assign(group, categories, primary=None):
    response = await group.client.put(f"/catalog/products/{group.product.id}/categories", headers=group.headers(), json={
        "expected_version": group.product.version, "category_ids": [category["id"] for category in categories],
        "primary_id": primary,
    })
    assert response.status_code == 200, response.text
    return response.json()


async def resolve(group, name, offer=None):
    path = f"/catalog/products/{group.product.id}/category-attributes/{group.attrs[name].id}"
    return _ok(await group.client.get(path, headers=group.headers(), params={"offer_id": str(offer.id)} if offer else {}))


async def set_rule(group, category, name, values, required=False, remove=False):
    path = rule_path(group, category, name)
    body = {"expected_version": category["version"], "values": values, "required": required, "remove": remove}
    preview = _ok(await group.client.post(path+"/preview", headers=group.headers(), json=body))
    response = await group.client.put(path, headers=group.headers(), json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["impact"] == preview
    return result


async def test_defaults_ancestor_explicit_and_no_op(group):
    root, child = await _create(group, "root"), None
    child = await _create(group, "child", root["id"])
    await assign(group, [child])
    before = await group.snapshot()
    path = rule_path(group, root, "flag")
    initial = _ok(await group.client.get(path, headers=group.headers()))
    assert not initial["exists"]
    body = {"expected_version":root["version"], "values":[False], "required":True}
    preview = _ok(await group.client.post(path+"/preview", headers=group.headers(), json=body))
    assert preview["affected_products"] == 1 and preview["items"][0]["after"]["values"] == [False]
    assert _ok(await group.client.get(path, headers=group.headers())) == initial
    result = await set_rule(group, root, "flag", [False], required=True)
    assert (await resolve(group, "flag"))["values"] == [False]
    noop = await set_rule(group, root | {"version": result["category_version"]}, "flag", [False], required=True)
    assert not noop["impact"]["changed"] and noop["category_version"] == result["category_version"]
    child_rule = await set_rule(group, child, "flag", [True])
    assert (await resolve(group, "flag"))["values"] == [True]
    masked = await set_rule(group, child | {"version":child_rule["category_version"]}, "flag", [])
    effective = await resolve(group, "flag")
    assert effective["source"] == "none" and effective["required"] and effective["missing_required"]
    await set_rule(group, child | {"version":masked["category_version"]}, "flag", [], remove=True)
    assert (await resolve(group, "flag"))["values"] == [False]
    assert await group.snapshot() == before


async def test_multicategory_conflict_not_silently_resolved_and_explicit_wins(group):
    first, second = await _create(group, "first"), await _create(group, "second")
    await assign(group, [first, second], primary=first["id"])
    before = await group.snapshot()
    f = await set_rule(group, first, "material", ["10"])
    s = await set_rule(group, second, "material", ["20"])
    value = await resolve(group, "material")
    assert value["default_conflict"] and value["source"] == "product" and value["values"] == ["0"]
    await set_rule(group, first | {"version":f["category_version"]}, "flag", [False])
    await set_rule(group, second | {"version":s["category_version"]}, "flag", [True])
    conflict = await resolve(group, "flag")
    assert conflict["default_conflict"] and conflict["source"] == "none" and not conflict["values"]
    assert await group.snapshot() == before


async def test_offer_override_and_axis_not_inherited(group):
    category = await _create(group, "root")
    await assign(group, [category])
    before = await group.snapshot()
    r = await set_rule(group, category, "color", ["#123456"])
    axis = await resolve(group, "color")
    assert axis["selected_axis"] and axis["source"] == "axis" and not axis["values"]
    offer = await resolve(group, "color", group.offers[0])
    assert offer["source"] == "offer" and offer["values"] != ["#123456"]
    await set_rule(group, category | {"version":r["category_version"]}, "material", ["17"])
    assert (await resolve(group, "material", group.offers[0]))["source"] == "product"
    assert await group.snapshot() == before
    async with group.sessions() as db, db.begin():
        db.add(CatalogOfferAttributeValue(user_id=group.owner.id, offer_id=group.offers[0].id,
                                         attribute_id=group.attrs["material"].id, value_type="number", value_number=3))
    explicit = await resolve(group, "material", group.offers[0])
    assert explicit["source"] == "offer" and explicit["values"] == ["3"] and not explicit["offer_policy_conflict"]


async def test_acl_validation_concurrency_and_database_contract(group):
    cat = await _create(group, "own")
    path = rule_path(group, cat, "size")
    body = {"expected_version":cat["version"],"values":[{"option_id":str(group.options["s"].id)}]}
    wrong = body | {"values":[{"option_id":str(group.options["foreign"].id)}]}
    assert (await group.client.put(path, headers=group.headers(), json=wrong)).status_code == 422
    for user, code in ((group.other,404),(group.reader,403)):
        assert (await group.client.put(path, headers=group.headers(user), json=body)).status_code == code
    replies = await asyncio.gather(*(group.client.put(path, headers=group.headers(), json=body | {
        "values":[{"option_id":str(group.options[key].id)}],
    }) for key in ("s","m")))
    assert sorted(reply.status_code for reply in replies) == [200,409]
    saved = _ok(await group.client.get(path, headers=group.headers()))
    assert saved["category_version"] == cat["version"] + 1
    async with group.sessions() as db:
        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                db.add(CatalogCategoryAttributeValue(user_id=group.owner.id, category_id=UUID(cat["id"]),
                    attribute_id=group.attrs["size"].id, position=1, value_type="enum", option_id=group.options["foreign"].id))
                await db.flush()


async def test_nonempty_category_rules_prevent_destructive_downgrade(group):
    from pathlib import Path
    from importlib.util import module_from_spec, spec_from_file_location
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    category = await _create(group, "retained")
    await set_rule(group, category, "flag", [False])
    path = Path(__file__).resolve().parents[1] / "alembic/versions/a267cf4107e6_category_attribute_defaults.py"
    spec = spec_from_file_location("category_defaults_migration", path)
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)

    def downgrade(connection):
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()

    from sqlalchemy.exc import DBAPIError
    async with group.sessions() as db:
        with pytest.raises(DBAPIError, match="откат схемы остановлен"):
            async with db.begin_nested():
                connection = await db.connection()
                await connection.run_sync(downgrade)
        assert await db.get(CatalogCategoryAttributeRule, (group.owner.id, UUID(category["id"]), group.attrs["flag"].id)) is not None
    assert _ok(await group.client.get(rule_path(group, category, "flag"), headers=group.headers()))["values"] == [False]


async def _full_snapshot(group):
    async with group.sessions() as db:
        assignments = (await db.execute(select(*CatalogProductCategory.__table__.columns).where(
            CatalogProductCategory.user_id == group.owner.id).order_by(CatalogProductCategory.product_id, CatalogProductCategory.category_id))).all()
        explicit = (await db.execute(select(*CatalogProductAttributeValue.__table__.columns).where(
            CatalogProductAttributeValue.user_id == group.owner.id).order_by(
            CatalogProductAttributeValue.product_id, CatalogProductAttributeValue.attribute_id, CatalogProductAttributeValue.position))).all()
    return await group.snapshot(), assignments, explicit


async def test_multiple_rules_equivalent_order_and_noop(group):
    first, second = await _create(group, "first"), await _create(group, "second")
    await assign(group, [second, first], primary=second["id"])
    before = await _full_snapshot(group)
    a = await set_rule(group, first, "multiple", ["Б", "А"])
    b = await set_rule(group, second, "multiple", ["А", "Б"])
    current = await resolve(group, "multiple")
    expected = ["Б", "А"] if first["id"] < second["id"] else ["А", "Б"]
    assert current["values"] == expected and not current["default_conflict"]
    noop = await set_rule(group, first | {"version":a["category_version"]}, "multiple", ["А","Б"])
    assert noop["values"] == ["Б","А"] and noop["category_version"] == a["category_version"]
    assert not noop["impact"]["changed"]
    await set_rule(group, second | {"version":b["category_version"]}, "multiple", ["А","В"])
    assert (await resolve(group, "multiple"))["default_conflict"]
    assert await _full_snapshot(group) == before


async def test_exact_types_and_foreign_definition(group):
    async with group.sessions() as db, db.begin():
        date = CatalogAttributeDefinition(user_id=group.owner.id, slug="date-test", type="date")
        number = CatalogAttributeDefinition(user_id=group.owner.id, slug="number-test", type="number", multiple=True)
        db.add_all([date, number])
        await db.flush()
    group.attrs.update(date=date, number=number)
    category = await _create(group, "root")
    await assign(group, [category])
    before = await _full_snapshot(group)
    for name, value in (("date",["2026-12-22"]), ("number",["999999999999999999999999.12345678","0"]),
                        ("multiple",["строка","0"]), ("flag",[False]), ("color",["#aBc123"]),
                        ("size",[{"option_id":str(group.options["s"].id)}])):
        response = await set_rule(group, category, name, value)
        category["version"] = response["category_version"]
        if name not in ("color","size"):
            assert (await resolve(group, name))["values"] == value
        else:
            assert (await resolve(group, name))["selected_axis"]
    assert (await group.client.put(rule_path(group, category, "foreign"), headers=group.headers(),
                                  json={"expected_version":category["version"],"values":[]})).status_code == 404
    assert await _full_snapshot(group) == before


async def test_move_changes_inheritance_archive_retains_rule(group):
    a,b = await _create(group,"a"), await _create(group,"b")
    child = await _create(group,"child",a["id"])
    await assign(group,[child])
    a_rule = await set_rule(group,a,"flag",[False],required=True)
    b_rule = await set_rule(group,b,"flag",[True])
    assert (await resolve(group,"flag"))["values"] == [False]
    moved = await group.client.put(f"/catalog/categories/{child['id']}/move",headers=group.headers(),
                                  json={"expected_version":child["version"],"parent_id":b["id"],"sort_order":0})
    assert moved.status_code == 200
    assert (await resolve(group,"flag"))["values"] == [True]
    archived = await group.client.post(f"/catalog/categories/{a['id']}/archive",headers=group.headers(),
                                      json={"expected_version":a_rule["category_version"]})
    assert archived.status_code == 200
    assert _ok(await group.client.get(rule_path(group,a,"flag"), headers=group.headers()))["values"] == [False]
    assert (await resolve(group,"flag"))["values"] == [True]


async def test_offer_impact_matches_diagnostic_and_preserves_everything(group):
    cat = await _create(group,"cat")
    await assign(group,[cat])
    async with group.sessions() as db, db.begin():
        db.add_all([CatalogOfferAttributeValue(user_id=group.owner.id,offer_id=offer.id,attribute_id=group.attrs["flag"].id,
                                              value_type="boolean",value_boolean=value)
                    for offer,value in zip(group.offers[:2],[True,False])])
        (await db.get(CatalogAttributeDefinition,group.attrs["flag"].id)).allow_offer_override=False
    before = await _full_snapshot(group)
    baseline = {str(offer.id):await resolve(group,"flag",offer) for offer in group.offers[:4]}
    result = await set_rule(group,cat,"flag",[False],required=True)
    impact=result["impact"]
    assert impact["affected_offers"] == 4 and len(impact["offer_items"]) == 4 and not impact["offers_truncated"]
    for row in impact["offer_items"]:
        key=row["before"]["offer_id"]
        assert row["before"] == baseline[key]
        actual=next(offer for offer in group.offers if str(offer.id)==key)
        assert row["after"] == await resolve(group,"flag",actual)
        if actual in group.offers[:2]:
            assert row["after"]["source"]=="offer" and row["after"]["offer_policy_conflict"]
        else:
            assert row["after"]["source"]=="category"
    assert impact["offer_sample_statistics"]["missing_required"]["resolved"] == 2
    axis = await set_rule(group,cat|{"version":result["category_version"]},"color",["#123456"])
    assert all(row["before"]==row["after"]|{"category_ids":row["before"]["category_ids"]} for row in axis["impact"]["offer_items"])
    assert await _full_snapshot(group)==before


@pytest.mark.parametrize("stage",["delete","rule","values","version"])
async def test_rule_rollback_all_stages(group,monkeypatch,stage):
    cat=await _create(group,"cat")
    await assign(group,[cat])
    saved=await set_rule(group,cat,"flag",[False])
    before=await _full_snapshot(group)
    path=rule_path(group,cat,"flag")
    rule_before=_ok(await group.client.get(path,headers=group.headers()))
    original_execute, original_flush=AsyncSession.execute,AsyncSession.flush
    triggered=False

    async def execute(session,statement,*args,**kwargs):
        nonlocal triggered
        result=await original_execute(session,statement,*args,**kwargs)
        if stage=="delete" and isinstance(statement,Delete) and statement.table.name=="catalog_category_attribute_values":
            triggered=True
            raise CatalogDraftError("INVALID_ATTRIBUTE_VALUE","Контрольный откат")
        return result

    async def flush(session,*args,**kwargs):
        nonlocal triggered
        new=tuple(session.new)
        dirty=tuple(session.dirty)
        result=await original_flush(session,*args,**kwargs)
        rule=any(isinstance(row,CatalogCategoryAttributeRule) for row in (*new,*dirty))
        values=any(isinstance(row,CatalogCategoryAttributeValue) for row in new)
        version=any(isinstance(row,CatalogCategory) for row in dirty)
        if (stage=="rule" and rule) or (stage=="values" and values) or (stage=="version" and version):
            triggered=True
            raise CatalogDraftError("INVALID_ATTRIBUTE_VALUE","Контрольный откат")
        return result

    body={"expected_version":saved["category_version"],"required":True,"values":[True]}
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession,"execute",execute)
        patch.setattr(AsyncSession,"flush",flush)
        response=await group.client.put(path,headers=group.headers(),json=body)
        assert response.status_code==422 and triggered,response.text
    assert _ok(await group.client.get(path,headers=group.headers()))==rule_before
    assert await _full_snapshot(group)==before
    assert (await group.client.put(path,headers=group.headers(),json=body)).status_code==200


@pytest.mark.parametrize("operation",["rule","move","assign","product","offer","archive"])
async def test_concurrent_rule_writes_serialize(group,monkeypatch,operation):
    cat=await _create(group,"cat")
    parent=await _create(group,"parent")
    async with group.sessions() as db,db.begin():
        (await db.get(CatalogProduct,group.product.id)).status="draft"
        (await db.get(CatalogOffer,group.offers[0].id)).status="draft"
    # Archive requires empty category. Assignment race starts from no assignment.
    if operation not in ("archive","assign"):
        assigned=await assign(group,[cat])
        version=assigned["product_version"]
    else:
        version=group.product.version
    path=rule_path(group,cat,"flag")
    body={"expected_version":cat["version"],"values":[False]}
    entered, attempted, release=asyncio.Event(),asyncio.Event(),asyncio.Event()
    original_lock=service._lock_seller
    original_category=category_service._lock_seller
    original_draft=draft_service._require_active_seller

    async def gated(session,owner_id):
        if entered.is_set():
            attempted.set()
            return await original_lock(session,owner_id)
        await original_lock(session,owner_id)
        entered.set()
        await asyncio.wait_for(release.wait(),5)

    async def category_lock(session,owner_id):
        attempted.set()
        return await original_category(session,owner_id)

    async def draft_lock(session,owner_id,*args,**kwargs):
        if kwargs.get("lock",True):
            attempted.set()
        return await original_draft(session,owner_id,*args,**kwargs)

    monkeypatch.setattr(service,"_lock_seller",gated)
    monkeypatch.setattr(category_service,"_lock_seller",category_lock)
    monkeypatch.setattr(draft_service,"_require_active_seller",draft_lock)

    async def second():
        product=f"/catalog/products/{group.product.id}"
        if operation=="rule":
            return await group.client.put(path,headers=group.headers(),json=body|{"values":[True]})
        if operation=="move":
            return await group.client.put(f"/catalog/categories/{cat['id']}/move",headers=group.headers(),json={
                "expected_version":cat["version"],"parent_id":parent["id"],"sort_order":0})
        if operation=="archive":
            return await group.client.post(f"/catalog/categories/{cat['id']}/archive",headers=group.headers(),
                                           json={"expected_version":cat["version"]})
        if operation=="assign":
            return await group.client.put(product+"/categories",headers=group.headers(),
                                          json={"expected_version":version,"category_ids":[cat["id"]]})
        if operation=="product":
            return await group.client.put(product+f"/attributes/{group.attrs['flag'].id}",headers=group.headers(),
                                          json={"expected_version":version,"values":[True]})
        return await group.client.put(product+f"/offers/{group.offers[0].id}/attributes/{group.attrs['flag'].id}",
                                     headers=group.headers(),json={"expected_version":group.offers[0].version,
                                     "expected_product_version":version,"values":[True]})
    first=asyncio.create_task(group.client.put(path,headers=group.headers(),json=body))
    await asyncio.wait_for(entered.wait(),5)
    rival=asyncio.create_task(second())
    try:
        await asyncio.wait_for(attempted.wait(),5)
        assert not rival.done()
    finally:
        release.set()
    a,b=await asyncio.wait_for(asyncio.gather(first,rival),10)
    assert a.status_code==200,a.text
    assert b.status_code==(409 if operation in ("rule","move","archive") else 200),b.text
    assert _ok(await group.client.get(path,headers=group.headers()))["values"]==[False]


async def test_readonly_preview_keeps_one_snapshot_during_writer(group,monkeypatch):
    cat=await _create(group,"cat")
    await assign(group,[cat])
    path=rule_path(group,cat,"flag")
    body={"expected_version":cat["version"],"values":[False]}
    initial=_ok(await group.client.post(path+"/preview",headers=group.headers(),json=body))
    original=service._impact
    written=False
    async def interleaved(*args,**kwargs):
        nonlocal written
        if not written:
            written=True
            async def write():
                async with group.sessions() as db,db.begin():
                    offer=await db.get(CatalogOffer,group.offers[0].id)
                    offer.version+=1
                    db.add(CatalogOfferAttributeValue(user_id=group.owner.id,offer_id=offer.id,
                        attribute_id=group.attrs["flag"].id,value_type="boolean",value_boolean=True))
            await asyncio.wait_for(write(),5)
        return await original(*args,**kwargs)
    monkeypatch.setattr(service,"_impact",interleaved)
    observed=_ok(await group.client.post(path+"/preview",headers=group.headers(),json=body))
    assert written and observed==initial
    current=_ok(await group.client.post(path+"/preview",headers=group.headers(),json=body))
    assert current!=initial
    item=next(row for row in current["offer_items"] if row["after"]["offer_id"]==str(group.offers[0].id))
    assert item["after"]["offer_version"]==group.offers[0].version+1 and item["after"]["values"]==[True]


async def test_impact_query_profile(group):
    cat=await _create(group,"cat")
    path=rule_path(group,cat,"flag")+"/preview"
    body={"expected_version":cat["version"],"values":[False]}
    measurements=[]

    async def measure(expected_products,expected_offers):
        statements=[]
        def record(conn,cursor,statement,parameters,context,executemany):
            statements.append(statement)
        engine=group.sessions.kw["bind"].sync_engine
        event.listen(engine,"before_cursor_execute",record)
        try:
            result=_ok(await group.client.post(path,headers=group.headers(),json=body))
        finally:
            event.remove(engine,"before_cursor_execute",record)
        assert result["affected_products"]==expected_products and result["affected_offers"]==expected_offers
        assert len(result["items"])==min(expected_products,100)
        assert len(result["offer_items"])==min(expected_offers,100)
        assert result["truncated"]==(expected_products>100) and result["offers_truncated"]==(expected_offers>100)
        assert result==_ok(await group.client.post(path,headers=group.headers(),json=body))
        # Независимый HTTP-аудит записывает этапы авторизации; данные каталога read-only.
        writes = [statement for statement in statements if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]
        write_targets = {tuple(statement.lstrip().upper().split()[:3]) for statement in writes}
        allowed_audit = {("INSERT", "INTO", "OPERATION_LOG_EVENTS"), ("INSERT", "INTO", "AUDIT_EVENTS")}
        assert write_targets <= allowed_audit, write_targets
        assert any(statement.lstrip().upper() == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY" for statement in statements)
        reads = sum(statement.lstrip().upper().startswith("SELECT") for statement in statements)
        measurements.append((expected_products, expected_offers, len(statements), reads, len(writes)))

    await measure(0,0)
    await assign(group,[cat])
    await measure(1,4)
    async with group.sessions() as db,db.begin():
        products=[CatalogProduct(user_id=group.owner.id,kind="simple",title=f"fixture-{i}") for i in range(99)]
        db.add_all(products)
        await db.flush()
        db.add_all([CatalogProductCategory(user_id=group.owner.id,product_id=p.id,category_id=UUID(cat["id"])) for p in products])
    await measure(100,4)
    async with group.sessions() as db,db.begin():
        extra=CatalogProduct(user_id=group.owner.id,kind="simple",title="extra")
        db.add(extra)
        await db.flush()
        db.add(CatalogProductCategory(user_id=group.owner.id,product_id=extra.id,category_id=UUID(cat["id"])))
        db.add_all([CatalogOffer(user_id=group.owner.id,product_id=extra.id,sku=f"profile-{i}") for i in range(150)])
    await measure(101,154)
    print("CATEGORY IMPACT SQL:",measurements)
    assert len({reads for _, _, _, reads, _ in measurements}) == 1
