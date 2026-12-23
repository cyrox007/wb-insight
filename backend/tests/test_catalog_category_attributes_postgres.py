"""Правила категорий: PostgreSQL и публичный HTTP-контракт."""
import asyncio
from uuid import UUID, uuid4
from decimal import Decimal
from datetime import datetime, timezone

from sqlalchemy import delete, event, func, select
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
from services import catalog_variant_axes_service as axis_service
from settings import config
from models.users_model import User
from app import create_app
from schemas.catalog_categories import CategoryAttributeImpact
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


async def confirmed_body(group, path, body):
    preview = _ok(await group.client.post(path+"/preview", headers=group.headers(), json=body))
    return body | {"preview_token": preview["preview_token"]}, preview


async def set_rule(group, category, name, values, required=False, remove=False):
    path = rule_path(group, category, name)
    body = {"expected_version": category["version"], "values": values, "required": required, "remove": remove}
    body, preview = await confirmed_body(group, path, body)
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
    wrong = body | {"values":[{"option_id":str(group.options["foreign"].id)}], "preview_token":"0"*64}
    assert (await group.client.put(path, headers=group.headers(), json=wrong)).status_code == 422
    for user, code in ((group.other,404),(group.reader,403)):
        assert (await group.client.put(path, headers=group.headers(user), json=body | {"preview_token":"0"*64})).status_code == code
    assert (await group.client.put(path, headers=group.headers(), json=body)).status_code == 422
    commands = [(await confirmed_body(group,path,body | {"values":[{"option_id":str(group.options[key].id)}]}))[0]
                for key in ("s","m")]
    replies = await asyncio.gather(*(group.client.put(path, headers=group.headers(), json=command) for command in commands))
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
                                  json={"expected_version":category["version"],"values":[],"preview_token":"0"*64})).status_code == 404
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

    body,_=await confirmed_body(group,path,{"expected_version":saved["category_version"],"required":True,"values":[True]})
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession,"execute",execute)
        patch.setattr(AsyncSession,"flush",flush)
        response=await group.client.put(path,headers=group.headers(),json=body)
        assert response.status_code==422 and triggered,response.text
    assert _ok(await group.client.get(path,headers=group.headers()))==rule_before
    assert await _full_snapshot(group)==before
    assert (await group.client.put(path,headers=group.headers(),json=body)).status_code==200


@pytest.mark.parametrize("operation",["rule","move","assign","product","offer","archive","axes","delete","create_offer"])
@pytest.mark.parametrize("rule_first",[True,False])
async def test_concurrent_rule_writes_serialize(group,monkeypatch,operation,rule_first):
    cat=await _create(group,"cat")
    parent=await _create(group,"parent")
    async with group.sessions() as db,db.begin():
        (await db.get(CatalogProduct,group.product.id)).status="draft"
        for offer in group.offers[:4]:
            (await db.get(CatalogOffer,offer.id)).status="draft"
    # Архивирование требует пустой категории; конкурирующее назначение начинается без связи.
    if operation not in ("archive","assign"):
        assigned=await assign(group,[cat])
        version=assigned["product_version"]
    else:
        version=group.product.version
    path=rule_path(group,cat,"flag")
    body,_=await confirmed_body(group,path,{"expected_version":cat["version"],"values":[False]})
    alternate=None
    axes_body,axes_preview=None,None
    if operation=="rule":
        alternate,_=await confirmed_body(group,path,{"expected_version":cat["version"],"values":[True]})
    if operation=="axes":
        axes_body=group.body(["size","color"])
        axes_preview=_ok(await group.preview(axes_body))
        assert axes_preview["can_apply"]
    entered, attempted, release=asyncio.Event(),asyncio.Event(),asyncio.Event()
    original_lock=service._lock_seller
    original_category=category_service._lock_seller
    original_draft=draft_service._require_active_seller
    original_axes=axis_service._require_active_seller
    blocked_pid=None

    async def gated(original,session,owner_id,*args,**kwargs):
        nonlocal blocked_pid
        if not kwargs.get("lock",True):
            return await original(session,owner_id,*args,**kwargs)
        if entered.is_set():
            blocked_pid=await session.scalar(select(func.pg_backend_pid()))
            attempted.set()
            return await original(session,owner_id,*args,**kwargs)
        await original(session,owner_id,*args,**kwargs)
        entered.set()
        await asyncio.wait_for(release.wait(),5)

    async def apply_lock(session,owner_id):
        return await gated(original_lock,session,owner_id)

    async def category_lock(session,owner_id):
        return await gated(original_category,session,owner_id)

    async def draft_lock(session,owner_id,*args,**kwargs):
        return await gated(original_draft,session,owner_id,*args,**kwargs)

    async def axes_lock(session,owner_id,*args,**kwargs):
        return await gated(original_axes,session,owner_id,*args,**kwargs)

    monkeypatch.setattr(service,"_lock_seller",apply_lock)
    monkeypatch.setattr(category_service,"_lock_seller",category_lock)
    monkeypatch.setattr(draft_service,"_require_active_seller",draft_lock)
    monkeypatch.setattr(axis_service,"_require_active_seller",axes_lock)

    async def apply_rule():
        return await group.client.put(path,headers=group.headers(),json=body)

    async def second():
        product=f"/catalog/products/{group.product.id}"
        if operation=="rule":
            return await group.client.put(path,headers=group.headers(),json=alternate)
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
        if operation=="axes":
            return await group.confirm(axes_body,axes_preview)
        if operation=="delete":
            return await group.client.post(product+"/soft-delete",headers=group.headers(),json={"expected_version":version})
        if operation=="create_offer":
            return await group.client.post(product+"/offers",headers=group.headers(),json={"sku":"Новый SKU"})
        return await group.client.put(product+f"/offers/{group.offers[0].id}/attributes/{group.attrs['flag'].id}",
                                     headers=group.headers(),json={"expected_version":group.offers[0].version,
                                     "expected_product_version":version,"values":[True]})
    first=asyncio.create_task((apply_rule if rule_first else second)())
    await asyncio.wait_for(entered.wait(),5)
    rival=asyncio.create_task((second if rule_first else apply_rule)())
    try:
        await asyncio.wait_for(attempted.wait(),5)
        # Не предполагаем, что ожидание возникло: наблюдаем реальный блокирующий PID PostgreSQL.
        async with group.sessions() as probe:
            async with asyncio.timeout(3):
                while not await probe.scalar(select(func.cardinality(func.pg_blocking_pids(blocked_pid)))):
                    assert not rival.done()
                    await asyncio.sleep(.01)
        assert not rival.done()
    finally:
        release.set()
    a,b=await asyncio.wait_for(asyncio.gather(first,rival),10)
    if rule_first:
        assert a.status_code==200,a.text
        expected=409 if operation in ("rule","move","archive") else (201 if operation=="create_offer" else 200)
        assert b.status_code==expected,b.text
        assert _ok(await group.client.get(path,headers=group.headers()))["values"]==[False]
    else:
        assert a.status_code==(201 if operation=="create_offer" else 200),a.text
        assert b.status_code==(404 if operation=="archive" else 409),b.text
        unchanged=_ok(await group.client.get(path,headers=group.headers()))
        assert unchanged["values"]==([True] if operation=="rule" else [])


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


async def test_resolution_read_tariff_acl_and_readonly(group,monkeypatch):
    monkeypatch.setattr(config,"CATALOG_READ_ENABLED",True)
    async with group.sessions() as db,db.begin():
        product=CatalogProduct(user_id=group.reader.id,kind="simple",title="Товар читателя")
        other_product=CatalogProduct(user_id=group.reader.id,kind="simple",title="Другой товар")
        attr=CatalogAttributeDefinition(user_id=group.reader.id,slug="flag-reader",type="boolean")
        category=CatalogCategory(user_id=group.reader.id,name="Категория",slug="read-category")
        db.add_all([product,other_product,attr,category])
        await db.flush()
        offer=CatalogOffer(user_id=group.reader.id,product_id=product.id,sku="Читатель-1")
        foreign_offer=CatalogOffer(user_id=group.reader.id,product_id=other_product.id,sku="Читатель-2")
        db.add_all([offer,foreign_offer,CatalogProductCategory(user_id=group.reader.id,product_id=product.id,category_id=category.id),
                    CatalogCategoryAttributeRule(user_id=group.reader.id,category_id=category.id,attribute_id=attr.id),
                    CatalogCategoryAttributeValue(user_id=group.reader.id,category_id=category.id,attribute_id=attr.id,
                        value_type="boolean",value_boolean=False)])
        await db.flush()
    path=f"/catalog/products/{product.id}/category-attributes/{attr.id}"
    header=group.headers(group.reader)
    statements=[]
    def record(conn,cursor,statement,parameters,context,executemany):
        statements.append(statement)
    engine=group.sessions.kw["bind"].sync_engine
    event.listen(engine,"before_cursor_execute",record)
    try:
        result=_ok(await group.client.get(path,headers=header))
    finally:
        event.remove(engine,"before_cursor_execute",record)
    writes={tuple(sql.lstrip().upper().split()[:3]) for sql in statements
            if sql.lstrip().upper().startswith(("INSERT","UPDATE","DELETE"))}
    assert writes<={("INSERT","INTO","AUDIT_EVENTS"),("INSERT","INTO","OPERATION_LOG_EVENTS")}
    assert "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY" in statements
    assert result["source"]=="category" and result["values"]==[False]
    item=_ok(await group.client.get(path,headers=header,params={"offer_id":str(offer.id)}))
    assert item["offer_id"]==str(offer.id) and item["values"]==[False]
    assert (await group.client.get(path,headers=header,params={"offer_id":str(foreign_offer.id)})).status_code==404
    assert (await group.client.get(path,headers=header,params={"offer_id":str(group.offers[0].id)})).status_code==404
    assert (await group.client.get(path,headers=group.headers(group.other))).status_code==404
    assert (await group.client.get(path)).status_code==401
    writer=f"/catalog/categories/{category.id}/attributes/{attr.id}"
    payload={"expected_version":category.version,"values":[True]}
    assert (await group.client.post(writer+"/preview",headers=header,json=payload)).status_code==403
    assert (await group.client.put(writer,headers=header,json=payload|{"preview_token":"0"*64})).status_code==403
    monkeypatch.setattr(config,"CATALOG_READ_ENABLED",False)
    assert (await group.client.get(path,headers=header)).status_code==403
    monkeypatch.setattr(config,"CATALOG_READ_ENABLED",True)
    monkeypatch.setattr(config,"CATALOG_DRAFT_WRITE_ENABLED",False)
    assert _ok(await group.client.get(path,headers=header))==result
    async with group.sessions() as db,db.begin():
        (await db.get(User,group.reader.id)).is_active=False
    assert (await group.client.get(path,headers=header)).status_code==401
    async with group.sessions() as db,db.begin():
        (await db.get(User,group.reader.id)).is_active=True
    async with group.sessions() as db,db.begin():
        assert (await db.get(CatalogProduct,product.id)).version==product.version
        assert (await db.get(CatalogOffer,offer.id)).version==offer.version
        row=await db.get(CatalogCategoryAttributeValue,(group.reader.id,category.id,attr.id,0))
        assert row.value_boolean is False
        (await db.get(CatalogOffer,offer.id)).deleted_at=datetime.now(timezone.utc)
    assert (await group.client.get(path,headers=header,params={"offer_id":str(offer.id)})).status_code==404
    async with group.sessions() as db,db.begin():
        (await db.get(CatalogProduct,product.id)).deleted_at=datetime.now(timezone.utc)
    assert (await group.client.get(path,headers=header)).status_code==404


async def test_numeric_api_and_postgresql_precision_contract(group):
    async with group.sessions() as db,db.begin():
        definition=CatalogAttributeDefinition(user_id=group.owner.id,slug="number-r04",type="number")
        db.add(definition)
        await db.flush()
    group.attrs["number-r04"]=definition
    category=await _create(group,"number")
    path=rule_path(group,category,"number-r04")
    for value in ("0","-1","1.12345678","-999999999999999999999999.99999999","1.23000000"):
        saved=await set_rule(group,category,"number-r04",[value])
        category["version"]=saved["category_version"]
        assert _ok(await group.client.get(path,headers=group.headers()))["values"]==[value]
    for value in ("1.123456789","1e-8","1E+3","1000000000000000000000000","NaN","Infinity",
                  "1.",".1","1,1","1.000000000",1.25,True):
        response=await group.client.post(path+"/preview",headers=group.headers(),
            json={"expected_version":category["version"],"values":[value]})
        assert response.status_code==422,(value,response.text)
    async with group.sessions() as db:
        for value in (Decimal("1.123456789"),Decimal("1e24"),Decimal("NaN")):
            with pytest.raises(IntegrityError):
                async with db.begin_nested():
                    row=await db.get(CatalogCategoryAttributeValue,(group.owner.id,UUID(category["id"]),definition.id,0))
                    row.value_number=value
                    await db.flush()
        assert (await db.get(CatalogCategoryAttributeValue,
            (group.owner.id,UUID(category["id"]),definition.id,0))).value_number==Decimal("1.23000000")
    assert _ok(await group.client.get(path,headers=group.headers()))["values"]==["1.23000000"]


async def test_fixed_statistics_empty_and_axis_diagnostic(group):
    category=await _create(group,"axis")
    path=rule_path(group,category,"flag")
    empty=_ok(await group.client.post(path+"/preview",headers=group.headers(),
        json={"expected_version":category["version"],"required":True,"values":[False]}))
    keys={"default_conflict","missing_required","offer_policy_conflict"}
    zeros={key:{"introduced":0,"resolved":0} for key in keys}
    assert empty["product_sample_statistics"]==zeros and empty["offer_sample_statistics"]==zeros
    schema=CategoryAttributeImpact.model_json_schema()
    properties=schema["$defs"]["CategoryAttributeSampleStatistics"]["properties"]
    assert set(properties)==keys
    openapi=create_app().openapi()
    components=openapi["components"]["schemas"]
    assert set(components["CategoryAttributeSampleStatistics"]["properties"])==keys
    assert "preview_token" in components["CategoryAttributeApplyCommand"]["required"]
    await assign(group,[category])
    # Выбранная ось обязательна на конкретном ТП, но не на карточке без контекста ТП.
    assert (await resolve(group,"color",group.offers[0]))["missing_required"] is False
    for required in (True,False):
        async with group.sessions() as db,db.begin():
            (await db.get(CatalogAttributeDefinition,group.attrs["color"].id)).required=required
            await db.execute(delete(CatalogOfferAttributeValue).where(
                CatalogOfferAttributeValue.user_id==group.owner.id,
                CatalogOfferAttributeValue.offer_id==group.offers[0].id,
                CatalogOfferAttributeValue.attribute_id==group.attrs["color"].id))
        item=await resolve(group,"color",group.offers[0])
        assert item["selected_axis"] and item["required"] is required and item["missing_required"]
        card=await resolve(group,"color")
        assert card["selected_axis"] and card["required"] is required and not card["missing_required"]
    assert (await resolve(group,"flag",group.offers[0]))["missing_required"]
    assert (await resolve(group,"flag"))["missing_required"]


async def test_preview_token_covers_objects_outside_samples(group):
    category=await _create(group,"sample")
    await assign(group,[category])
    hot=UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
    offer_id=UUID("ffffffff-ffff-ffff-ffff-fffffffffffe")
    async with group.sessions() as db,db.begin():
        products=[CatalogProduct(user_id=group.owner.id,kind="simple",title=f"Тест {i}") for i in range(100)]
        db.add_all([*products,CatalogProduct(id=hot,user_id=group.owner.id,kind="simple",title="За выборкой")])
        await db.flush()
        db.add_all([CatalogProductCategory(user_id=group.owner.id,product_id=p.id,category_id=UUID(category["id"])) for p in products])
        db.add(CatalogProductCategory(user_id=group.owner.id,product_id=hot,category_id=UUID(category["id"])))
        db.add_all([CatalogOffer(user_id=group.owner.id,product_id=p.id,sku=f"TEST-{i}") for i,p in enumerate(products)])
        db.add(CatalogOffer(id=offer_id,user_id=group.owner.id,product_id=hot,sku="TEST-LAST"))
    path=rule_path(group,category,"flag")
    command={"expected_version":category["version"],"values":[False]}
    confirmed,preview=await confirmed_body(group,path,command)
    assert preview["truncated"] and preview["offers_truncated"]
    assert all(row["before"]["product_id"]!=str(hot) for row in preview["items"])
    assert all(row["before"]["offer_id"]!=str(offer_id) for row in preview["offer_items"])
    response=await group.client.put(f"/catalog/products/{hot}/attributes/{group.attrs['flag'].id}",
                                     headers=group.headers(),json={"expected_version":1,"values":[True]})
    assert response.status_code==200,response.text
    stale=await group.client.put(path,headers=group.headers(),json=confirmed)
    assert stale.status_code==409,stale.text
    assert not _ok(await group.client.get(path,headers=group.headers()))["exists"]
    latest,updated=await confirmed_body(group,path,command)
    assert updated["preview_token"]!=preview["preview_token"]
    # Обе ограниченные выборки могут остаться прежними: токен защищает весь потенциальный scope.
    assert updated["items"]==preview["items"] and updated["offer_items"]==preview["offer_items"]
    changed=await group.client.put(f"/catalog/products/{hot}/offers/{offer_id}/attributes/{group.attrs['flag'].id}",
                                    headers=group.headers(),json={"expected_version":1,"expected_product_version":2,"values":[False]})
    assert changed.status_code==200,changed.text
    assert (await group.client.put(path,headers=group.headers(),json=latest)).status_code==409
    final,_=await confirmed_body(group,path,command)
    assert (await group.client.put(path,headers=group.headers(),json=final)).status_code==200


async def test_other_seller_not_blocked_by_category_writer(group):
    await _create(group,"independent")
    async with group.sessions() as first,first.begin():
        await category_service._lock_seller(first,group.owner.id)
        response=await asyncio.wait_for(group.client.post("/catalog/categories",headers=group.headers(group.other),
            json={"name":"Независимая","slug":"independent"}),3)
        assert response.status_code==201,response.text


async def test_preview_token_related_branches_but_not_unrelated_rule(group):
    target=await _create(group,"target")
    related=await _create(group,"related")
    unrelated=await _create(group,"unrelated")
    await assign(group,[target,related])
    path=rule_path(group,target,"flag")
    body={"expected_version":target["version"],"values":[False]}
    first,preview=await confirmed_body(group,path,body)
    await set_rule(group,unrelated,"flag",[True])
    same,_=await confirmed_body(group,path,body)
    assert same["preview_token"]==first["preview_token"]
    await set_rule(group,related,"flag",[True])
    stale=await group.client.put(path,headers=group.headers(),json=first)
    assert stale.status_code==409,stale.text
    result=_ok(await group.client.get(path,headers=group.headers()))
    assert not result["exists"] and result["category_version"]==target["version"]
    latest,updated=await confirmed_body(group,path,body)
    assert updated["preview_token"]!=preview["preview_token"]
    assert (await group.client.put(path,headers=group.headers(),json=latest)).status_code==200
