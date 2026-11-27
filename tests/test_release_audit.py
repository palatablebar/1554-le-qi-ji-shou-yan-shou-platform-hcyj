from copy import deepcopy

import pytest

from instrumentdesk.pipeline import execute, open_fixture, preview
from instrumentdesk.release_audit.service import (
    build_release_audit,
    inclusion_probability,
    protect_shop_check_capacity,
    stable_draw,
    weighted_return_rate,
)
from instrumentdesk.authentication_window.contracts import Job, Plan
from instrumentdesk.entry import app


def ticket(key, shop, *, outcome=None, state='观察', hits=(), result_day=95, as_of=96):
    return {
        'key': key, 'shop': shop, 'state': state, 'rule_hits': hits,
        'outcome': outcome, 'result_day': result_day, 'observed': True,
    }


def test_inclusion_probability_and_shop_mix_weights():
    assert inclusion_probability(8, 1) == pytest.approx(1 / 8)
    rows = [
        {'shop': '大店', 'outcome': 1, 'population': 8, 'sample_size': 1},
        {'shop': '小店', 'outcome': 0, 'population': 2, 'sample_size': 1},
    ]
    # HT/Hájek weights are 8 and 2, recovering the population rate.
    assert weighted_return_rate(rows) == pytest.approx(0.8)
    assert weighted_return_rate([(1, 1 / 4), (0, 1 / 2)]) == pytest.approx(2 / 3)


def test_stable_draw_is_order_independent():
    keys = [f'K{i:02d}' for i in range(20)]
    first = stable_draw(keys, 3, seed='shift-1')
    second = stable_draw(list(reversed(keys)), 3, seed='shift-1')
    assert first == second and len(set(first)) == 3


def test_missing_shop_and_immature_outcome_hold_publication():
    report = build_release_audit(
        [ticket('a1', '甲店', outcome=1), ticket('b1', '乙店', outcome=None)],
        shops=['甲店', '乙店', '丙店'], as_of=96,
    )
    assert report['published'] is False
    codes = {(gap['shop'], gap['code']) for gap in report['gaps']}
    assert ('丙店', 'NO_ELIGIBLE_RELEASE') in codes
    assert ('乙店', 'OUTCOME_MISSING') in codes
    assert report['estimate'] is None
    assert report['publication']['发布结果'] == '暂缓发布'


def test_mature_shop_audits_publish_weighted_rate():
    report = build_release_audit(
        [ticket('a1', '甲店', outcome=1), ticket('a2', '甲店', outcome=0),
         ticket('b1', '乙店', outcome=0)],
        shops=['甲店', '乙店'], sample_size=1, seed='x', as_of=96,
    )
    assert report['published'] is True
    assert report['gaps'] == []
    assert 0 <= report['estimate'] <= 1
    drawn_keys = {key for keys in report['draws'].values() for key in keys}
    assert {row['key'] for row in report['roster']} == drawn_keys


def test_late_outcomes_preserve_pipeline_draw_roster():
    dataset = open_fixture()
    before = execute(dataset['records'])['release_audit']
    chosen = {shop: list(keys) for shop, keys in before['draws'].items()}

    records = deepcopy(dataset['records'])
    outcomes = {}
    for keys in chosen.values():
        for key in keys:
            outcomes[key] = 1
    for row in records:
        if row.get('key') in outcomes:
            row['outcome'] = outcomes[row['key']]
            row['result_day'] = 95
            row['observed'] = True

    after = execute(records)['release_audit']
    assert after['draws'] == chosen
    # Every cohort is accounted for; the temporary zone has no release draw.
    assert after['published'] is False
    assert after['estimate'] is None
    assert ('临时接管区', 'NO_ELIGIBLE_RELEASE') in {
        (gap['shop'], gap['code']) for gap in after['gaps']
    }


def test_ordinary_review_demoted_to_protect_shop_slot():
    jobs = (
        Job('double', '甲店', .9, None, None, 1, '已分派', 'X', '', .9, ('A', 'B')),
        Job('ordinary', '甲店', .8, None, None, 1, '已分派', 'Y', '', .8, ('A',)),
        Job('release', '乙店', .1, None, None, 1, '观察', 'Z', '', .1, ()),
    )
    plan = Plan(jobs, capacity=2, balance=0, used_by_group=(('甲店', 2),))
    protected = protect_shop_check_capacity(plan, ['乙店'])
    by_key = {job.key: job for job in protected.jobs}
    assert by_key['double'].state == '已分派'
    assert by_key['ordinary'].state == '候补'
    assert protected.balance == 1


def test_preset_page_and_api_expose_roster_gaps_and_result():
    report = preview()
    audit = report['release_audit']
    assert audit['roster'] and audit['gaps']
    stage = report['sections'][4]
    assert stage['release_audit'] is audit
    categories = {row.get('核对类别') for row in stage['records']}
    assert {'抽签名单', '缺口', '发布结果'} <= categories

    client = app.test_client()
    response = client.get('/api/instrumentdesk/release-audit')
    assert response.status_code == 200
    body = response.get_json()
    assert body['roster'] and body['gaps'] and body['publication']
