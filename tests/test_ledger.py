"""Offline provider controls, no account or production histories."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Event
from uuid import uuid4

import pytest

from vacancy_pipeline.ai.base import AIRequest, AIResponse, AIError
from vacancy_pipeline.ai.profiles import Settings, GEMINI
from vacancy_pipeline.ai.usage import Ledger
from vacancy_pipeline.ai.costs import Tariff
from vacancy_pipeline.config import select_ai


FREE = {"billing":"free", "as_of":"2020-01-01"}
PAID = {"billing":"paid", "input":"1", "output":"1", "unit":1000, "as_of":"2020-01-01"}


def configure(cfg, paid=False, **options):
    values = dict(default_profile="gemini", tariffs={GEMINI: PAID if paid else FREE},
                  quota_groups={"gemini":dict(provider="gemini", rpd=10)})
    if paid:
        values["budgets"] = dict(allow_paid_requests=True, max_cost_per_run=".10",
                                 max_cost_per_day=".10", margin_percent=0)
    cfg.ai = Settings.model_validate(values | options)
    return Ledger(cfg)


def req(cfg, run="test"):
    route = cfg.ai.route(cfg.codex, 1, "1A")
    return AIRequest(1, uuid4().hex, "instruction", {}, {}, [{}], {}, route.model, "low", 10, Event(),
                     run_id=run, operation="1A", route=route, max_output_tokens=30)


def rows(ledger):
    with ledger.transaction() as db:
        return db.execute("SELECT * FROM attempts ORDER BY at").fetchall()


@pytest.mark.parametrize("name,cap,window", [
    ("rpm",1,60), ("tpm",40,60), ("rpd",1,86400), ("tpd",40,86400),
    ("max_requests_per_hour",1,3600), ("max_tokens_per_hour",40,3600)])
def test_windows(setup,name,cap,window):
    configure(setup, quota_groups={"gemini":dict(provider="gemini", rpd=10, day_window="rolling") | {name:cap}})
    clock = [0,1700000000]
    ledger = Ledger(setup,lambda:clock[1],lambda:clock[0])
    assert not ledger.reserve(req(setup),10)
    clock[1] += 90000
    select_ai(setup,"hybrid")
    assert ledger.reserve(req(setup,"other"),10).until == 1700000000+window
    clock[0] += window
    assert not ledger.reserve(req(setup),10)


def test_concurrent_money(setup):
    ledger = configure(setup,True)
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(lambda _: Ledger(setup).reserve(req(setup),10), range(8)))
    assert results.count(None)==2
    assert all(r is None or r.reason=="budget_exhausted" for r in results)
    assert len(rows(ledger))==2
    from contextlib import closing
    with closing(sqlite3.connect(ledger.backup())) as db:
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0]==2


@pytest.mark.parametrize("kind",["timeout","cancelled",None])
def test_uncertain(setup,kind):
    ledger = configure(setup,True)
    request = req(setup)
    assert ledger.reserve(request,10) is None
    ledger.sent(request.request_id)
    ledger.finish(request, AIResponse(),AIError(kind,"failure") if kind else None)
    ledger.finish(request, AIResponse(usage={"input_tokens":1,"output_tokens":1}))
    assert rows(ledger)[0]["state"]=="unknown"
    assert Decimal(rows(ledger)[0]["amount"])==Decimal(".04")
    assert Ledger(setup).reserve(req(setup,"other"),50).reason=="budget_exhausted"
    ledger.reconcile(request.request_id,"0.01")
    assert not ledger.reserve(req(setup,"other"),50)


def test_price_subsets_and_excess(setup):
    rate = Tariff.model_validate(PAID|dict(cached="0.1",reasoning="2",cache_write="3"))
    assert rate.price(dict(input_tokens=10,output_tokens=5,cached_input_tokens=4,cache_write_tokens=1,
                           reasoning_output_tokens=3,total_tokens=15))==Decimal("0.0164")
    ledger = configure(setup,True)
    request = req(setup)
    ledger.reserve(request,10)
    ledger.sent(request.request_id)
    result=ledger.finish(request,AIResponse(usage=dict(input_tokens=10,output_tokens=100)))
    assert result["overrun"] and result["state"]=="estimated"
    assert ledger.reserve(req(setup),10).reason=="budget_exhausted"
