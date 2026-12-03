"""Motor de alertas com banco: novo, dedup, cooldown, auto-resolução e restauração."""

import asyncio

import pytest
from sqlalchemy import select

from app.database.models import Alert, AlertTransition
from app.database.session import dispose_db, sessionmaker
from app.services.alert_engine import COOLDOWN, AlertEngine
from app.services.alert_rules import Context, Observation, Rule


class Switch:
    """Regra controlada pelo teste: assets -> (fire, clear); None = fonte indisponível."""

    def __init__(self):
        self.state: dict[str, tuple[bool, bool]] | None = {}
        self.evidence = {"valor": 1}

    def observe(self, ctx):
        if self.state is None:
            return None
        return [Observation(a, f, c, "high", f"{a} resumo", dict(self.evidence)) for a, (f, c) in self.state.items()]


def make_engine(switch, fire_after=0, clear_after=0):
    rule = Rule("teste", "system", "Regra de teste", "high", fire_after, clear_after, "limites", switch.observe)
    return AlertEngine([rule])


def ctx(now):
    return Context(now=now, system=None, agent_ok=True, docker=None, services=None)


def run(coro_fn):
    try:
        return asyncio.run(coro_fn())
    finally:
        asyncio.run(dispose_db())


async def alerts():
    async with sessionmaker()() as db:
        return list((await db.execute(select(Alert).order_by(Alert.id))).scalars())


async def transitions(alert_id):
    async with sessionmaker()() as db:
        rows = (await db.execute(select(AlertTransition).where(AlertTransition.alert_id == alert_id)
                                 .order_by(AlertTransition.id))).scalars()
        return [(t.actor, t.from_state, t.to_state) for t in rows]


@pytest.fixture
def db(client):
    return client  # o fixture client cria o banco limpo


def test_fire_creates_one_alert_and_dedups(db):
    sw = Switch()
    eng = make_engine(sw)

    async def scenario():
        sw.state = {"web": (True, False)}
        await eng.evaluate(ctx(0))
        await eng.evaluate(ctx(10))
        await eng.evaluate(ctx(20))
        return await alerts()

    [a] = run(scenario)
    assert (a.dedup_key, a.state, a.severity, a.category, a.asset, a.occurrences) == ("teste:web", "open", "high", "system", "web", 1)
    assert a.title == "Regra de teste" and a.description == "web resumo"
    assert run(lambda: transitions(a.id)) == [("sistema", None, "open")]


def test_window_prevents_single_sample_alert(db):
    sw = Switch()
    eng = make_engine(sw, fire_after=60)

    async def scenario():
        sw.state = {"host": (True, False)}
        await eng.evaluate(ctx(0))
        sw.state = {"host": (False, True)}
        await eng.evaluate(ctx(10))
        sw.state = {"host": (True, False)}
        await eng.evaluate(ctx(50))
        await eng.evaluate(ctx(100))
        return await alerts()

    assert run(scenario) == []


def test_clear_resolves_automatically(db):
    sw = Switch()
    eng = make_engine(sw)

    async def scenario():
        sw.state = {"web": (True, False)}
        await eng.evaluate(ctx(0))
        sw.state = {"web": (False, True)}
        await eng.evaluate(ctx(10))
        return await alerts()

    [a] = run(scenario)
    assert a.state == "resolved" and a.resolved_by == "sistema" and a.resolved_at is not None
    assert run(lambda: transitions(a.id)) == [("sistema", None, "open"), ("sistema", "open", "resolved")]


def test_fire_within_cooldown_reopens_same_alert(db):
    sw = Switch()
    eng = make_engine(sw)

    async def scenario():
        sw.state = {"web": (True, False)}
        await eng.evaluate(ctx(0))
        sw.state = {"web": (False, True)}
        await eng.evaluate(ctx(10))
        sw.state = {"web": (True, False)}
        await eng.evaluate(ctx(20))
        return await alerts()

    [a] = run(scenario)
    assert a.state == "open" and a.occurrences == 2 and a.resolved_at is None
    assert run(lambda: transitions(a.id))[-1] == ("sistema", "resolved", "open")


def test_fire_after_cooldown_creates_new_alert(db):
    sw = Switch()
    eng = make_engine(sw)

    async def scenario():
        sw.state = {"web": (True, False)}
        await eng.evaluate(ctx(0))
        sw.state = {"web": (False, True)}
        await eng.evaluate(ctx(10))
        async with sessionmaker()() as s:  # resolvido há mais tempo que o cooldown
            a = (await s.execute(select(Alert))).scalar_one()
            a.resolved_at -= COOLDOWN + 1
            await s.commit()
        sw.state = {"web": (True, False)}
        await eng.evaluate(ctx(20))
        return await alerts()

    first, second = run(scenario)
    assert first.state == "resolved" and second.state == "open"


def test_unavailable_source_never_resolves(db):
    sw = Switch()
    eng = make_engine(sw)

    async def scenario():
        sw.state = {"web": (True, False)}
        await eng.evaluate(ctx(0))
        sw.state = None
        await eng.evaluate(ctx(10))
        await eng.evaluate(ctx(1000))
        return await alerts()

    assert run(scenario)[0].state == "open"


def test_vanished_asset_resolves(db):
    sw = Switch()
    eng = make_engine(sw)

    async def scenario():
        sw.state = {"web": (True, False), "db": (False, True)}
        await eng.evaluate(ctx(0))
        sw.state = {"db": (False, True)}
        await eng.evaluate(ctx(10))
        return await alerts()

    [a] = run(scenario)
    assert a.asset == "web" and a.state == "resolved"


def test_restore_after_restart_does_not_duplicate_and_can_clear(db):
    sw = Switch()

    async def scenario():
        first = make_engine(sw)
        sw.state = {"web": (True, False)}
        await first.evaluate(ctx(0))
        second = make_engine(sw)  # API reiniciou: trackers zerados
        await second.restore()
        await second.evaluate(ctx(10))
        sw.state = {"web": (False, True)}
        await second.evaluate(ctx(20))
        return await alerts()

    [a] = run(scenario)
    assert a.state == "resolved" and a.occurrences == 1


def test_touch_updates_evidence_at_most_every_minute(db):
    sw = Switch()
    eng = make_engine(sw)

    async def scenario():
        sw.state = {"web": (True, False)}
        await eng.evaluate(ctx(0))
        sw.evidence = {"valor": 2}
        await eng.evaluate(ctx(30))
        mid = (await alerts())[0].evidence
        await eng.evaluate(ctx(61))
        return mid, (await alerts())[0].evidence

    mid, end = run(scenario)
    assert '"valor": 1' in mid and '"valor": 2' in end


def test_summary_counts_active_alerts(db):
    sw = Switch()
    eng = make_engine(sw)

    async def scenario():
        sw.state = {"a": (True, False), "b": (True, False), "c": (False, True)}
        await eng.evaluate(ctx(0))
        return await eng.summary()

    assert run(scenario) == {"active": 2, "by_severity": {"high": 2}, "by_category": {"system": 2}}


def test_condition_active_reflects_last_observation(db):
    sw = Switch()
    eng = make_engine(sw)

    async def scenario():
        sw.state = {"web": (True, False)}
        await eng.evaluate(ctx(0))
        before = eng.condition_active("teste:web")
        sw.state = {"web": (False, False)}  # zona de histerese
        await eng.evaluate(ctx(10))
        return before, eng.condition_active("teste:web"), eng.condition_active("teste:outro")

    assert run(scenario) == (True, False, False)


def test_refresh_summary_reports_changes(db):
    sw = Switch()
    eng = make_engine(sw)

    async def scenario():
        first = await eng.refresh_summary()
        sw.state = {"a": (True, False)}
        await eng.evaluate(ctx(0))
        return first, await eng.refresh_summary(), await eng.refresh_summary(), eng.cached_summary["active"]

    assert run(scenario) == (False, True, False, 1)
