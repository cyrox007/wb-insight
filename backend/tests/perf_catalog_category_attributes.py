"""Воспроизводимый профиль правил категорий на одноразовой PostgreSQL.

Запускать отдельно от быстрых тестов. Обе реализации используют одну и ту же
синтетическую базу; изменяющие вызовы откатываются после измерения.
"""
import argparse
import asyncio
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
from statistics import median
from time import perf_counter
import tracemalloc
from uuid import UUID

from sqlalchemy import event, insert, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import create_app  # Импорт существующего приложения регистрирует ORM-модели.
from models.catalog import (
    CatalogAttributeDefinition, CatalogCategory, CatalogCategoryAttributeRule, CatalogCategoryAttributeValue,
    CatalogOffer, CatalogProduct, CatalogProductCategory,
)
from models.users_model import User
from schemas import catalog_categories as schemas
from services import catalog_category_attribute_service as service
from services.catalog_draft_common import CatalogDraftError
from settings import config

PROFILES = {"small": (100, 1000), "medium": (1000, 10000), "large": (10000, 100000)}
OWNER = UUID('13c80a7b-8b78-4f3e-bbec-414141414141')
ATTR = UUID(int=100)
SAMPLES = 20
BATCH = 2000


def category(index):
    return UUID(int=1000 + index)


def product(index):
    return UUID(int=100000 + index)


def offer(index):
    return UUID(int=1000000 + index)


async def batch_insert(db, model, records):
    pending=[]
    for row in records:
        pending.append(row)
        if len(pending)==BATCH:
            await db.execute(insert(model),pending)
            pending=[]
    if pending:
        await db.execute(insert(model),pending)


def assignment(index, count):
    if index % 4 == 0:
        return 11
    if index % 4 == 1:
        return 12
    return 13 + index % (count - 13)


async def seed(sessions, name):
    count, products = PROFILES[name]
    async with sessions() as db,db.begin():
        assert await db.get(User,OWNER) is None, "Профиль требует чистую одноразовую БД"
        db.add(User(id=OWNER,email="pim-profile@example.invalid",phone="10000000001",
                    entity_type="individual",full_name="Синтетический продавец",hashed_password="fixture"))
        await db.flush()
        await batch_insert(db,CatalogCategory,(
            dict(id=category(i),user_id=OWNER,name=f"Категория {i}",slug=f"cat-{i}",sort_order=i,
                 parent_id=category(i-1) if 1<=i<=11 else category(0) if i==12 else None)
            for i in range(count)
        ))
        await batch_insert(db,CatalogAttributeDefinition,(
            dict(id=UUID(int=100+j),user_id=OWNER,slug=f"flag-{j}",type="boolean",allow_offer_override=True)
            for j in range(5)
        ))
        await batch_insert(db,CatalogCategoryAttributeRule,(
            dict(user_id=OWNER,category_id=category(i),attribute_id=UUID(int=100+j),required=False)
            for i in range(count) for j in range(5)
        ))
        await batch_insert(db,CatalogCategoryAttributeValue,(
            dict(user_id=OWNER,category_id=category(i),attribute_id=UUID(int=100+j),
                 value_type="boolean",value_boolean=bool(i%2))
            for i in range(count) for j in range(5)
        ))
        await batch_insert(db,CatalogProduct,(
            dict(id=product(i),user_id=OWNER,kind="variable",title=f"Товар {i}")
            for i in range(products)
        ))
        await batch_insert(db,CatalogProductCategory,(
            dict(user_id=OWNER,product_id=product(i),category_id=category(assignment(i,count)))
            for i in range(products)
        ))
        await db.execute(insert(CatalogProductCategory),dict(user_id=OWNER,product_id=product(0),category_id=category(12)))
        await batch_insert(db,CatalogOffer,(
            dict(id=offer(i),user_id=OWNER,product_id=product(i//3),sku=f"PROFILE-{i}")
            for i in range(products*3)
        ))
    async with sessions() as db:
        # Статистика планировщика одинаковая для всех измерений на базе.
        await db.execute(text("ANALYZE"))
        await db.commit()
    print(f"Профиль {name}: категории={count}, товары={products}, ТП={products*3}, правила={count*5}",flush=True)


def normalized(value):
    if isinstance(value,dict):
        return {key:normalized(val) for key,val in value.items() if key!="preview_token"}
    if isinstance(value,(list,tuple)):
        return [normalized(row) for row in value]
    return value


def digest(value):
    return hashlib.sha256(json.dumps(normalized(value),default=str,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def summary(values):
    ordered=sorted(values)
    return dict(p50=round(median(values),3),p95=round(ordered[math.ceil(.95*len(values))-1],3),max=round(ordered[-1],3))


async def prepared(sessions, *, changed):
    command=schemas.CategoryAttributeCommand(expected_version=1,required=changed,values=[changed])
    async with sessions() as db,db.begin():
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        preview=await service.preview_category_attribute(db,OWNER,category(0),ATTR,command)
    apply_command=getattr(schemas,"CategoryAttributeApplyCommand",None)
    if apply_command is not None:
        return apply_command(**command.model_dump(),preview_token=preview["preview_token"])
    return command


async def operation(db, name, changed, noop, large_index=None):
    if name in ("product","depth","conflict","offer","outside_cap"):
        if name=="outside_cap":
            i=large_index
        else:
            i={"product":1,"depth":4,"conflict":0,"offer":1}[name]
        return await service.read_product_category_attribute(
            db,OWNER,product(i),ATTR,offer(i*3) if name=="offer" else None,
        )
    if name=="preview":
        return await service.preview_category_attribute(db,OWNER,category(0),ATTR,
            schemas.CategoryAttributeCommand(expected_version=1,required=True,values=[True]))
    return await service.apply_category_attribute(db,OWNER,category(0),ATTR,noop if name=="noop" else changed)


async def once(sessions, name, changed, noop, *, capture=False, memory=False, large_index=None, barrier=None):
    statements=[]
    objects=Counter()
    lock_begun=None
    lock_acquired=None
    async with sessions() as db:
        connection=await db.connection()
        sync=connection.sync_connection
        def before(conn,cursor,statement,parameters,context,executemany):
            nonlocal lock_begun
            statements.append((statement,parameters))
            if "FOR UPDATE" in statement.upper() and "FROM USERS" in statement.upper():
                lock_begun=perf_counter()
        def after(conn,cursor,statement,parameters,context,executemany):
            nonlocal lock_acquired
            if "FOR UPDATE" in statement.upper() and "FROM USERS" in statement.upper():
                lock_acquired=perf_counter()
        def loaded(session,instance):
            objects[type(instance).__name__]+=1
        event.listen(sync,"before_cursor_execute",before)
        event.listen(sync,"after_cursor_execute",after)
        event.listen(db.sync_session,"loaded_as_persistent",loaded)
        if barrier is not None:
            await barrier.wait()
        if memory:
            tracemalloc.start()
        started=perf_counter()
        try:
            if name not in ("apply","noop"):
                await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            result=await operation(db,name,changed,noop,large_index)
        except CatalogDraftError as exc:
            result={"error":exc.code}
        finally:
            # Ни один измерительный apply не меняет исходный набор и его версии.
            await db.rollback()
            ended=perf_counter()
            peak=tracemalloc.get_traced_memory()[1] if memory else None
            if memory:
                tracemalloc.stop()
            event.remove(sync,"before_cursor_execute",before)
            event.remove(sync,"after_cursor_execute",after)
            event.remove(db.sync_session,"loaded_as_persistent",loaded)
    data=dict(ms=(ended-started)*1000,sql=len(statements),orm_rows=sum(objects.values()),orm_by_model=dict(objects),
              response_bytes=len(json.dumps(result,default=str,ensure_ascii=False).encode()),digest=digest(result),
              dml=sum(statement.lstrip().upper().startswith(("INSERT","UPDATE","DELETE")) for statement,_ in statements),
              lock_wait_ms=(lock_acquired-lock_begun)*1000 if lock_acquired is not None else None,
              lock_held_ms=(ended-lock_acquired)*1000 if lock_acquired is not None else None,
              peak_kib=round(peak/1024,3) if peak is not None else None,
              error=result.get("error"))
    if capture:
        return data,statements
    return data


async def explain(sessions, statements):
    plans=[]
    selected=[]
    for sql,params in statements:
        upper=sql.lstrip().upper()
        if not upper.startswith(("SELECT","WITH")):
            continue
        if not any(table in sql for table in ("catalog_categories","catalog_category_attribute_","catalog_product_categories","catalog_offers")):
            continue
        if sql not in {row[0] for row in selected}:
            selected.append((sql,params))
    async with sessions() as db:
        conn=await db.connection()
        for sql,params in selected:
            result=await conn.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS) "+sql,params)
            plans.append(dict(sql=sql,plan=[line[0] for line in result.all()]))
        await db.rollback()
    return plans


async def measure(sessions, name, label, output):
    changed=await prepared(sessions,changed=True)
    noop=await prepared(sessions,changed=False)
    names=("product","offer","depth","conflict","preview","apply","noop")
    result={"profile":name,"implementation":label,"samples":SAMPLES,"operations":{},"plans":{}}
    for op in names:
        warm=await once(sessions,op,changed,noop)
        assert not warm["error"],(op,warm["error"])
        runs=[await once(sessions,op,changed,noop) for _ in range(SAMPLES)]
        assert all(not row["error"] and row["digest"]==warm["digest"] for row in runs),(op,runs)
        if op in ("product","offer","depth","conflict","preview","noop"):
            assert all(row["dml"]==0 for row in runs),(op,runs)
        memory,statements=await once(sessions,op,changed,noop,capture=True,memory=True)
        record=dict(timing_ms=summary([row["ms"] for row in runs]),sql=sorted({row["sql"] for row in runs}),
                    orm_rows=memory["orm_rows"],orm_by_model=memory["orm_by_model"],response_bytes=memory["response_bytes"],
                    python_peak_kib=memory["peak_kib"],dml=sorted({row["dml"] for row in runs}),
                    digest=warm["digest"])
        if op in ("apply","noop"):
            record["lock_wait_ms"]=summary([row["lock_wait_ms"] for row in runs])
            record["lock_held_ms"]=summary([row["lock_held_ms"] for row in runs])
        if op in ("product","preview"):
            result["plans"][op]=await explain(sessions,statements)
        result["operations"][op]=record
        print(label,name,op,record,flush=True)
    # Реальные независимые сессии, один seller row lock, без искусственной задержки.
    batches=[]
    for _ in range(5):
        barrier=asyncio.Barrier(4)
        start=perf_counter()
        rows=await asyncio.gather(*(once(sessions,"apply",changed,noop,barrier=barrier) for _ in range(4)))
        assert all(not row["error"] for row in rows),rows
        batches.append(dict(throughput=4/(perf_counter()-start),rows=rows))
    concurrent=[row for batch in batches for row in batch["rows"]]
    result["concurrent"]=dict(operations=len(concurrent),timing_ms=summary([row["ms"] for row in concurrent]),
        lock_wait_ms=summary([row["lock_wait_ms"] for row in concurrent]),
        lock_held_ms=summary([row["lock_held_ms"] for row in concurrent]),throughput_per_second=summary([b["throughput"] for b in batches]),
        sql=sorted({row["sql"] for row in concurrent}))
    if name=="large":
        # Профиль 10k превышает действующий бизнес-лимит 1000; только синтетический контроль.
        idx=next(i for i in range(PROFILES[name][1]-1,0,-1) if assignment(i,PROFILES[name][0])>1000)
        result["outside_cap"]=await once(sessions,"outside_cap",changed,noop,large_index=idx)
    print(label,name,"concurrent",result["concurrent"],flush=True)
    Path(output).write_text(json.dumps(result,ensure_ascii=False,indent=2,default=str),encoding="utf-8")


def compare(before_path, after_path, output):
    before=json.loads(Path(before_path).read_text())
    after=json.loads(Path(after_path).read_text())
    assert before["profile"]==after["profile"] and before["samples"]==after["samples"]
    for key in before["operations"]:
        b,a=before["operations"][key],after["operations"][key]
        assert b["digest"]==a["digest"], (key,b["digest"],a["digest"])
        print(before["profile"],key,"до",b["timing_ms"],"после",a["timing_ms"],
              "SQL",b["sql"],a["sql"],"ORM",b["orm_rows"],a["orm_rows"],
              "KiB",b["python_peak_kib"],a["python_peak_kib"],flush=True)
    if before["profile"]=="large":
        assert before["outside_cap"]["error"]=="INVALID_CATEGORY_TREE",before["outside_cap"]
        assert after["outside_cap"]["error"] is None,after["outside_cap"]
    Path(output).write_text(json.dumps(dict(baseline=before,candidate=after),ensure_ascii=False,indent=2),encoding="utf-8")


async def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("seed","measure","compare"))
    parser.add_argument("--profile",choices=PROFILES)
    parser.add_argument("--label")
    parser.add_argument("--output")
    parser.add_argument("--before")
    parser.add_argument("--after")
    args=parser.parse_args()
    if args.action=="compare":
        compare(args.before,args.after,args.output)
        return
    url=make_url(config.database_url(async_mode=True))
    assert url.host=="127.0.0.1" and url.database.endswith("_profile_test"),"Нужна одноразовая БД профиля"
    engine=create_async_engine(url,pool_size=10,max_overflow=0)
    sessions=async_sessionmaker(bind=engine,expire_on_commit=False,autoflush=False)
    try:
        if args.action=="seed":
            await seed(sessions,args.profile)
        else:
            await measure(sessions,args.profile,args.label,args.output)
    finally:
        await engine.dispose()


if __name__=="__main__":
    asyncio.run(main())
