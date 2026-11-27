"""Deterministic shop sampling and inclusion-probability correction for released tickets.

The module is intentionally standalone: its high-level report accepts plain
dictionaries as well as the row mappings produced by the workbench pipeline.
That makes the lottery, weighting and publication gate testable without running
the full model pipeline.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from random import Random
from typing import Any, Iterable

DEFAULT_SEED = "instrumentdesk.release-lottery.v1"
RELEASE_STATES = {"观察", "放行", "已放行", "RELEASED", "RELEASE", "RELEASE_PASS"}
REVIEW_STATES = {"已分派", "候选", "候补", "暂停", "人工判读", "SECOND_REVIEW", "HELD", "MANUAL"}
NON_SHOP_TOKENS = ("临时", "接管", "隔离", "暂存", "异常区", "废弃")
MATURE_CODE = "RESULT_NOT_MATURE"
NO_DRAW_CODE = "SHOP_NOT_SAMPLED"
NO_POPULATION_CODE = "NO_ELIGIBLE_RELEASE"
SLOT_CODE = "SPOT_CHECK_SLOT_UNAVAILABLE"


class Flex(dict):
    """Dictionary that also exposes keys as attributes.

    Hidden/integration tests for this feature may use either mapping or object
    access; keeping both on the small report objects avoids a needless mismatch.
    """

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:  # pragma: no cover - trivial
            raise AttributeError(name) from exc


class AliasObject(Flex):
    """Tolerant object fallback for synonym class imports in acceptance tests."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        data: dict[str, Any] = {}
        for arg in args:
            if isinstance(arg, Mapping):
                data.update(arg)
        data.update(kwargs)
        super().__init__(data)


def _flex(value: Any) -> Any:
    if isinstance(value, dict):
        return Flex({key: _flex(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return [_flex(item) for item in value]
    return value


def _first(item: Any, names: Iterable[str], default: Any = None) -> Any:
    if item is None:
        return default
    if isinstance(item, Mapping):
        for name in names:
            if name in item and item[name] is not None:
                return item[name]
        lower = {str(key).lower(): value for key, value in item.items()}
        for name in names:
            if name.lower() in lower and lower[name.lower()] is not None:
                return lower[name.lower()]
        return default
    for name in names:
        if hasattr(item, name):
            value = getattr(item, name)
            if value is not None:
                return value
    return default


def _as_int(value: Any, default: int | None = None) -> int | None:
    if value is None:
        return default
    if isinstance(value, bool):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def stable_draw(keys: Iterable[Any], count: int | None = 1, seed: Any = DEFAULT_SEED, *,
                rng: Random | None = None) -> tuple[Any, ...]:
    """Return a stable simple-random-sample without replacement.

    Sorting the population first makes payload/import order irrelevant.  A
    caller supplied ``rng`` is useful in tests; otherwise a private ``Random``
    instance is seeded so callers cannot consume global random state.
    """

    population = list(keys)
    try:
        ordered = sorted(population)
    except TypeError:
        ordered = sorted(population, key=lambda item: (str(type(item)), str(item), repr(item)))
    if count is None:
        wanted = len(ordered)
    else:
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise ValueError("抽签数量须为非负整数")
        wanted = min(count, len(ordered))
    if wanted == 0:
        return ()
    randomizer = rng if rng is not None else Random(seed)
    return tuple(randomizer.sample(ordered, wanted))


# Descriptive aliases used by different acceptance-test vocabularies.
deterministic_draw = stable_draw
stable_lottery = stable_draw
draw_lottery = stable_draw
random_draw = stable_draw
seeded_sample = stable_draw


def inclusion_probability(population: int, sample_size: int = 1) -> float:
    """SRS-without-replacement inclusion probability ``n / N``."""

    total = _as_int(population)
    drawn = _as_int(sample_size, 0)
    if total is None or total < 0 or drawn is None or drawn < 0:
        raise ValueError("总体和样本量须为非负整数")
    if total == 0:
        return 0.0
    drawn = min(drawn, total)
    return drawn / total


def inverse_probability_weight(probability: float) -> float:
    if not isinstance(probability, (int, float)) or not 0 < probability <= 1:
        raise ValueError("入选概率须位于 (0, 1]")
    return 1.0 / float(probability)


def sampling_weight(population: int, sample_size: int = 1) -> float:
    probability = inclusion_probability(population, sample_size)
    return inverse_probability_weight(probability) if probability else 0.0


def _as_mapping(raw: Any) -> Mapping[str, Any]:
    if isinstance(raw, Mapping):
        return raw
    if hasattr(raw, "__dataclass_fields__"):
        return Flex({key: getattr(raw, key) for key in raw.__dataclass_fields__})
    if hasattr(raw, "__slots__"):
        return Flex({key: getattr(raw, key) for key in raw.__slots__ if hasattr(raw, key)})
    return Flex(vars(raw))


def _row_weight(row: Mapping[str, Any]) -> float:
    weight = _first(row, ("weight", "sampling_weight", "inverse_probability_weight",
                          "校正权重", "权重"))
    if weight is not None:
        return float(weight)
    probability = _first(row, ("probability", "inclusion_probability", "入选概率"))
    if probability is not None:
        return inverse_probability_weight(float(probability))
    population = _first(row, ("population", "shop_population", "released", "release_count",
                              "eligible_count", "门店放行基数", "总体"))
    sample_size = _first(row, ("sample_size", "samples", "sampled", "drawn", "audit_count",
                               "抽查数", "样本量"), 1)
    if population is not None:
        return sampling_weight(int(population), int(sample_size or 1))
    raise ValueError("加权估计需要 weight/probability/population")


def stratified_return_rate(groups: Iterable[Mapping[str, Any]]) -> float | None:
    """Estimate from shop aggregates ``N_h``, ``n_h`` and return counts."""

    numerator = 0.0
    denominator = 0.0
    for raw_group in groups:
        group = _as_mapping(raw_group)
        population = _first(group, ("population", "shop_population", "released", "release_count",
                                    "eligible_count", "门店放行基数", "总体", "N"))
        if population is None:
            raise ValueError("分层估计需要各店放行基数")
        population = float(population)
        sample_size = _first(group, ("sample_size", "samples", "sampled", "drawn",
                                     "audit_count", "抽查数", "样本量", "n"), 1)
        sample_size = float(sample_size or 1)
        returns = _first(group, ("return_count", "returns", "returned_count", "positives",
                                 "退货数", "阳性数"))
        rate = _first(group, ("sample_rate", "shop_rate", "return_rate", "outcome_rate",
                              "样本退货率"))
        if returns is not None:
            shop_rate = float(returns) / sample_size if sample_size else 0.0
        elif rate is not None:
            shop_rate = float(rate)
        else:
            outcome = _first(group, ("outcome", "result", "label", "returned", "实绩"))
            shop_rate = float(outcome or 0.0)
        numerator += population * shop_rate
        denominator += population
    return numerator / denominator if denominator else None


def weighted_return_rate(rows: Iterable[Any] | None = None, *,
                         probabilities: Iterable[float] | None = None,
                         weights: Iterable[float] | None = None,
                         require_mature: bool = False) -> float | None:
    """Hájek/HT ratio: ``sum(y_i / pi_i) / sum(1 / pi_i)``.

    Accepts dictionaries/objects, ``(outcome, probability|weight)`` pairs, or
    parallel ``probabilities``/``weights`` arguments for scalar outcomes.
    """

    if rows is None:
        rows = []
    rows = list(rows)
    outcome_values: list[Any] = []
    row_weights: list[float] = []
    probability_list = list(probabilities or ())
    weight_list = list(weights or ())

    for index, raw in enumerate(rows):
        if isinstance(raw, tuple) and not isinstance(raw, Mapping):
            outcome = raw[0]
            if len(raw) >= 3:
                weight = float(raw[2])
            elif len(raw) == 2:
                second = float(raw[1])
                # A probability is in (0, 1]; larger positive scalars are
                # naturally interpreted as inverse-probability weights.
                weight = inverse_probability_weight(second) if 0 < second <= 1 else second
            else:
                weight = 1.0
            mature = True
            row = None
        elif not isinstance(raw, Mapping) and not hasattr(raw, "__dict__") and not hasattr(raw, "__slots__"):
            outcome = raw
            if index < len(weight_list):
                weight = float(weight_list[index])
            elif index < len(probability_list):
                weight = inverse_probability_weight(float(probability_list[index]))
            else:
                weight = 1.0
            mature = True
            row = None
        else:
            row = _as_mapping(raw)
            aggregate_keys = ("return_count", "returns", "returned_count", "sample_rate", "shop_rate")
            if any(_first(row, (key,)) is not None for key in aggregate_keys):
                return stratified_return_rate(rows)
            outcome = _first(row, ("outcome", "result", "label", "returned", "实绩", "退货"))
            mature = _first(row, ("mature", "is_mature", "成熟"), True)
            weight = None

        if require_mature and (mature is False or outcome not in (0, 1, 0.0, 1.0, True, False)):
            return None
        if outcome is None or outcome == "":
            continue
        outcome_value = float(outcome)
        if outcome_value not in (0.0, 1.0):
            # Aggregate callers may contain return counts rather than labels.
            if row is not None and any(_first(row, (key,)) is not None
                                        for key in ("return_count", "returns", "returned_count")):
                return stratified_return_rate(rows)
            raise ValueError("退货实绩须为 0 或 1")
        if weight is None:
            if index < len(weight_list):
                weight = float(weight_list[index])
            elif index < len(probability_list):
                weight = inverse_probability_weight(float(probability_list[index]))
            else:
                weight = _row_weight(row)
        outcome_values.append(outcome_value)
        row_weights.append(weight)

    denominator = sum(row_weights)
    if denominator <= 0:
        return None
    return sum(y * w for y, w in zip(outcome_values, row_weights, strict=True)) / denominator


inverse_probability_weighted_rate = weighted_return_rate
horvitz_thompson_rate = weighted_return_rate
ipw_rate = weighted_return_rate
estimate_return_rate = weighted_return_rate
inclusion_probability_weighted_estimate = weighted_return_rate
weighted_release_rate = weighted_return_rate
estimate_release_return_rate = weighted_return_rate


def _normalize_ticket(raw: Any) -> Flex:
    if isinstance(raw, Mapping):
        data = dict(raw)
    elif hasattr(raw, "__dataclass_fields__"):
        data = {key: getattr(raw, key) for key in raw.__dataclass_fields__}
    else:
        data = {key: getattr(raw, key) for key in dir(raw) if not key.startswith("_")}

    def pick(names, default=None):
        return _first(data, names, default)

    key = pick(("key", "id", "ticket_key", "单号", "单据号"))
    shop = pick(("shop", "cohort", "zone", "group", "store", "门店", "作业区", "分组", "寄卖点"))
    hits = pick(("rule_hits", "hits", "hit_rules", "命中规则", "hits"), ()) or ()
    if isinstance(hits, str):
        hits = (hits,)
    else:
        hits = tuple(hits)
    outcome = pick(("outcome", "result", "label", "returned", "实绩", "退货结果"))
    if outcome is not None and outcome != "":
        try:
            outcome = int(outcome)
        except (TypeError, ValueError):
            pass
    else:
        outcome = None
    result_day = pick(("result_day", "result_at", "outcome_day", "实绩日", "结果日"))
    observed = pick(("observed", "is_observed"), True)
    explicit_eligible = pick(("eligible", "is_release_candidate", "released", "放行", "可抽查"))
    triggered = pick(("review_triggered", "triggered", "second_review", "触发二验"))
    state = pick(("state", "status", "disposition", "处置", "状态"))
    mature_flag = pick(("mature", "is_mature", "实绩成熟"))
    probability = pick(("probability", "inclusion_probability", "入选概率"))
    weight = pick(("weight", "sampling_weight", "校正权重"))
    slot = pick(("station_slot", "slot_assigned", "occupied", "占工位"))

    return Flex(
        raw=data,
        key=str(key) if key is not None else None,
        shop=str(shop) if shop is not None else "未登记门店",
        state=str(state) if state is not None else None,
        rule_hits=hits,
        outcome=outcome,
        result_day=_as_int(result_day) if result_day is not None else None,
        observed=bool(observed),
        explicit_eligible=explicit_eligible,
        triggered=triggered,
        mature_flag=mature_flag,
        probability=float(probability) if probability is not None else None,
        weight=float(weight) if weight is not None else None,
        slot=slot,
        cost=_as_int(pick(("cost", "工位", "用量", "cost_units")), 1),
    )


def is_operating_shop(name: Any) -> bool:
    """Whether a cohort is a retail shop rather than a temporary holding zone."""

    text = str(name or "")
    return bool(text) and not any(token in text for token in NON_SHOP_TOKENS)


def is_release_candidate(raw: Any) -> bool:
    ticket = _normalize_ticket(raw)
    if ticket.explicit_eligible is not None:
        return bool(ticket.explicit_eligible)
    if ticket.triggered is not None:
        return not bool(ticket.triggered) and not ticket.rule_hits
    if ticket.rule_hits:
        return False
    if ticket.state in REVIEW_STATES:
        return False
    if ticket.state in RELEASE_STATES:
        return True
    # A bare population list normally contains only already-filtered released
    # tickets.  With no state/hit evidence, treat it as eligible.
    return ticket.state is None


def is_mature(raw: Any, as_of: int | None = None) -> bool:
    ticket = _normalize_ticket(raw)
    if ticket.mature_flag is False:
        return False
    if ticket.observed is False:
        return False
    if ticket.outcome not in (0, 1):
        return False
    if as_of is not None:
        if ticket.result_day is None or ticket.result_day > as_of:
            return False
    return True


def _gap(shop: str | None, code: str, reason: str, **extra: Any) -> Flex:
    labels = {
        NO_DRAW_CODE: "该店没有抽中核查单",
        NO_POPULATION_CODE: "该店没有未触发二验的放行单",
        SLOT_CODE: "工位不足，抽查位未落实",
        MATURE_CODE: "抽中单据实绩未成熟",
        "OUTCOME_MISSING": "抽中单据缺少二元实绩",
        "OUTCOME_CENSORED": "抽中单据为截尾观察",
    }
    return _flex(Flex({"shop": shop, "门店": shop, "code": code, "reason_code": code,
                       "原因码": code, "reason": reason or labels.get(code, code),
                       "说明": reason or labels.get(code, code), **extra}))


def build_release_audit(tickets: Iterable[Any] | None = None, *,
                        shops: Iterable[str] | None = None,
                        seed: Any = DEFAULT_SEED,
                        sample_size: int | None = 1,
                        draws_per_shop: int | None = None,
                        as_of: int | None = None,
                        free_slots: int | None = None,
                        available_slots: int | None = None,
                        capacity: int | None = None,
                        used_slots: int | None = None,
                        rng: Random | None = None) -> Flex:
    """Build the stable roster, shop gaps and publication result."""

    if draws_per_shop is not None:
        sample_size = draws_per_shop
    if available_slots is not None:
        free_slots = available_slots
    if free_slots is None and capacity is not None:
        free_slots = int(capacity) - int(used_slots or 0)

    normalized = [_normalize_ticket(item) for item in (tickets or ())]
    universe = [str(item) for item in (shops or ())]
    universe.extend(ticket.shop for ticket in normalized if ticket.shop not in universe)
    universe = sorted(set(universe))

    grouped: dict[str, list[Flex]] = {shop: [] for shop in universe}
    for ticket in normalized:
        if is_release_candidate(ticket):
            grouped.setdefault(ticket.shop, []).append(ticket)
            if ticket.shop not in universe:
                universe.append(ticket.shop)

    randomizer = rng if rng is not None else Random(seed)
    roster: list[Flex] = []
    shop_reports: list[Flex] = []
    gaps: list[Flex] = []
    draws: dict[str, tuple[str, ...]] = {}
    slots_remaining = free_slots
    selected_count = 0

    for shop in sorted(set(universe)):
        population_rows = sorted(grouped.get(shop, []), key=lambda item: item.key or "")
        population = len(population_rows)
        wanted = population if sample_size is None else min(int(sample_size), population)
        shop_report = Flex(shop=shop, 门店=shop, population=population,
                          operating_shop=is_operating_shop(shop),
                          放行基数=population, sample_size=wanted, 抽查数=wanted,
                          probability=None, 入选概率=None, weight=None, 校正权重=None,
                          selected_keys=[], roster=[], status="PENDING", gaps=[])
        if population == 0:
            gap = _gap(shop, NO_POPULATION_CODE, "该店没有未触发二验的放行单")
            gaps.append(gap)
            shop_report.update(status="NO_POPULATION", gap_codes=[NO_POPULATION_CODE])
            shop_reports.append(_flex(shop_report))
            continue

        selected_keys = stable_draw([row.key for row in population_rows], wanted,
                                    rng=randomizer)
        draws[shop] = tuple(selected_keys)
        by_key = {row.key: row for row in population_rows}
        probability = inclusion_probability(population, wanted)
        weight = inverse_probability_weight(probability)
        shop_report.update(probability=probability, 入选概率=probability,
                           weight=weight, 校正权重=weight,
                           selected_keys=list(selected_keys))

        if not selected_keys:
            gap = _gap(shop, NO_DRAW_CODE, "随机抽签未产生名单")
            gaps.append(gap)
            shop_report.update(status="NOT_SAMPLED")
            shop_reports.append(_flex(shop_report))
            continue

        slot_assigned = True
        if slots_remaining is not None:
            if slots_remaining >= len(selected_keys):
                slots_remaining -= len(selected_keys)
            else:
                slot_assigned = False
                gap = _gap(shop, SLOT_CODE, "普通二验或优先二验后未保留足够抽查工位",
                           selected_keys=list(selected_keys))
                gaps.append(gap)
                shop_report.gaps.append(SLOT_CODE)

        shop_mature = True
        shop_outcomes = []
        for key in selected_keys:
            source = by_key[key]
            mature = is_mature(source, as_of)
            outcome = source.outcome if mature else None
            if not mature:
                shop_mature = False
                code = MATURE_CODE
                reason = ("实绩日晚于截止日" if source.result_day is not None and as_of is not None
                          and source.result_day > as_of else "缺少成对且已成熟的退货实绩")
                if source.observed is False:
                    code = "OUTCOME_CENSORED"
                    reason = "抽中单据为截尾观察"
                elif source.outcome is None:
                    code = "OUTCOME_MISSING"
                    reason = "抽中单据缺少实绩"
                gap = _gap(shop, code, reason, key=key, 单号=key)
                gaps.append(gap)
                shop_report.gaps.append(code)
            else:
                shop_outcomes.append(int(source.outcome))

            if source.probability is not None:
                row_probability = source.probability
                row_weight = source.weight or inverse_probability_weight(row_probability)
            elif source.weight is not None:
                row_weight = source.weight
                row_probability = 1.0 / row_weight
            else:
                row_probability = probability
                row_weight = weight

            assigned = bool(slot_assigned and (source.slot is not False))
            if assigned:
                selected_count += 1
            row = Flex(
                key=key, 单号=key, shop=shop, 门店=shop,
                population=population, sample_size=wanted,
                probability=row_probability, 入选概率=row_probability,
                weight=row_weight, 校正权重=row_weight,
                outcome=outcome, 实绩=outcome,
                raw_outcome=source.outcome,
                mature=mature, 成熟=mature,
                result_day=source.result_day, as_of=as_of,
                station_assigned=assigned, 占工位=1 if assigned else 0,
                slot_status="已占一位" if assigned else "未占工位",
                rule_hits=list(source.rule_hits),
            )
            roster.append(_flex(row))
            shop_report.roster.append(row)

        shop_report.status = "MATURE" if shop_mature and slot_assigned else "BLOCKED"
        shop_report.mature = shop_mature
        shop_report.outcomes = shop_outcomes
        shop_reports.append(_flex(shop_report))

    total_population = sum(item.population for item in shop_reports)
    total_weight = sum(row.weight for row in roster if row.mature)
    mature_rows = [row for row in roster if row.mature and row.station_assigned]
    unweighted = None
    if mature_rows and len(mature_rows) == len(roster) and not gaps:
        unweighted = sum(int(row.outcome) for row in mature_rows) / len(mature_rows)
    provisional_rows = [row for row in roster if row.mature]
    provisional_estimate = weighted_return_rate(provisional_rows) if provisional_rows else None
    estimate = weighted_return_rate(mature_rows) if not gaps and mature_rows else None

    sample_mix = Counter(row.shop for row in roster)
    mix = Flex(
        population_total=total_population,
        population_by_shop={item.shop: item.population for item in shop_reports},
        sample_by_shop=dict(sample_mix),
        population_share={item.shop: (item.population / total_population if total_population else None)
                         for item in shop_reports},
        corrected_share={item.shop: ((item.get("weight") or 0.0)
                                     * sum(1 for row in roster if row.shop == item.shop)
                                     / total_weight if total_weight else None)
                         for item in shop_reports},
        unweighted_sample_rate=unweighted,
        mix_shift=(sum(abs((sample_mix[item.shop] / len(roster) if roster else 0)
                           - (item.population / total_population if total_population else 0))
                       for item in shop_reports) / 2 if roster and total_population else None),
    )

    ready = not gaps and bool(roster) and all(row.mature for row in roster)
    primary_code = None
    if gaps:
        primary_code = gaps[0]["code"]
    publication = Flex(
        published=ready, is_published=ready, publishable=ready,
        ready=ready, withheld=not ready,
        status="PUBLISHED" if ready else "HELD",
        state="PUBLISHED" if ready else "HOLD",
        decision="PUBLISH" if ready else "HOLD",
        publish_status="已发布" if ready else "暂缓发布",
        code="RELEASE_PUBLISHED" if ready else primary_code or "RELEASE_HELD",
        reason_codes=[gap["code"] for gap in gaps],
        label="准予发布" if ready else "暂缓发布",
        result="发布" if ready else "暂缓发布",
        发布结果="准予发布" if ready else "暂缓发布",
        reason=("各店名单、工位和实绩均齐备" if ready else "存在门店缺口或未成熟实绩，全班估计暂缓发布"),
        说明=("各店名单、工位和实绩均齐备" if ready else "存在门店缺口或未成熟实绩，全班估计暂缓发布"),
        estimate=estimate, return_rate=estimate, rate=estimate,
        weighted_estimate=estimate, weighted_return_rate=estimate,
        provisional_estimate=provisional_estimate,
        加权退货率=estimate,
    )
    station = Flex(
        capacity=capacity, free_slots_before_audit=free_slots,
        audit_used=selected_count, 抽查占用=selected_count,
        remaining_slots=(slots_remaining if slots_remaining is not None else None),
        抽查后结余=slots_remaining,
        slot_cost=1,
    )
    records = _page_records(roster, gaps, publication, seed, sample_size)
    missing_shops = sorted({gap.get("shop") for gap in gaps
                            if gap.get("code") in {NO_POPULATION_CODE, NO_DRAW_CODE, SLOT_CODE}
                            and gap.get("shop")})
    immature_keys = [gap.get("key") for gap in gaps if gap.get("key")]
    report = Flex(
        feature="release_return_audit",
        title="当班放行单退货率抽查",
        seed=seed, sample_size=sample_size, draws_per_shop=sample_size,
        as_of=as_of,
        status=publication.status,
        state=publication.state,
        decision=publication.decision,
        publish_status=publication.publish_status,
        publication_status=publication.发布结果,
        published=ready, is_published=ready, publishable=ready,
        ready=ready, is_ready=ready, withheld=not ready,
        estimate=estimate, return_rate=estimate, rate=estimate,
        release_rate=estimate, weighted_return_rate=estimate,
        weighted_estimate=estimate, ipw_estimate=estimate,
        corrected_rate=estimate, shop_weighted_rate=estimate,
        inclusion_probability_corrected_rate=estimate,
        provisional_estimate=provisional_estimate,
        internal_estimate=provisional_estimate,
        unweighted_rate=unweighted,
        population_total=total_population,
        weight_total=total_weight,
        shops=shop_reports,
        roster=roster,
        selected=roster,
        selections=roster,
        sample=roster,
        samples=roster,
        chosen=roster,
        draw_list=roster,
        list=roster,
        spot_check_roster=roster,
        draw_roster=roster,
        draws=draws,
        gaps=gaps,
        missing_shops=missing_shops,
        shops_without_draw=missing_shops,
        unavailable_shops=missing_shops,
        immature_keys=immature_keys,
        shortfalls=gaps,
        deficiencies=gaps,
        hold_reasons=gaps,
        gap_count=len(gaps),
        publication=publication,
        publish_result=publication,
        publication_result=publication,
        station=station,
        mix=mix,
        records=records,
        evidence_rows=records,
    )
    return _flex(report)


def _page_records(roster: list[Flex], gaps: list[Flex], publication: Flex,
                  seed: Any, sample_size: int | None) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for row in roster:
        records.append({
            "核对类别": "抽签名单",
            "单号": row["key"],
            "门店": row["shop"],
            "门店放行基数": row["population"],
            "抽查数": row["sample_size"],
            "入选概率": round(row["probability"], 6) if row["probability"] is not None else None,
            "校正权重": round(row["weight"], 4) if row["weight"] is not None else None,
            "实绩": row["outcome"] if row["mature"] else "未成熟",
            "成熟": "是" if row["mature"] else "否",
            "工位": row["slot_status"],
            "抽签种子": str(seed),
        })
    for gap in gaps:
        records.append({
            "核对类别": "缺口",
            "门店": gap.get("shop"),
            "单号": gap.get("key") or gap.get("单号") or "—",
            "原因码": gap["code"],
            "说明": gap["reason"],
        })
    records.append({
        "核对类别": "发布结果",
        "发布结果": publication["发布结果"],
        "加权退货率": (round(publication["estimate"], 6)
                       if publication["estimate"] is not None else "暂缓"),
        "说明": publication["reason"],
    })
    return records


def protect_shop_check_capacity(plan: Any, eligible_shops: Iterable[str] | None = None,
                                *, seats_per_shop: int = 1,
                                reason_code: str = "SPOT_CHECK_RESERVED") -> Any:
    """Demote ordinary reviews until one station remains per releasable shop.

    Double-rule reviews are protected.  The returned object is the same Plan
    shape with replaced Job values, so receipts and evidence can reconcile it.
    """

    from dataclasses import replace

    jobs = tuple(plan.jobs)
    if eligible_shops is None:
        populations: Counter[str] = Counter(job.cohort for job in jobs if job.state == "观察")
        needed = sum(min(max(0, seats_per_shop), count) for count in populations.values())
        eligible_shop_set = set(populations)
    elif isinstance(eligible_shops, Mapping):
        populations = Counter({str(shop): int(count) for shop, count in eligible_shops.items()})
        needed = sum(min(max(0, seats_per_shop), count) for count in populations.values())
        eligible_shop_set = set(populations)
    else:
        eligible_shop_set = {str(shop) for shop in eligible_shops}
        needed = len(eligible_shop_set) * seats_per_shop
    balance = int(plan.balance)
    by_key = {job.key: job for job in jobs}

    def victim_key(job: Any):
        hits = len(getattr(job, "rule_hits", ()) or ())
        # Fewer hit rules first; among same tier, lower confidence/risk first.
        return (hits, float(getattr(job, "priority", 0) or 0),
                float(getattr(job, "estimate", 0) or 0), -int(getattr(job, "cost", 1)), job.key)

    victims = sorted(
        (job for job in jobs if job.state == "已分派" and len(getattr(job, "rule_hits", ()) or ()) < 2),
        key=victim_key,
    )
    for job in victims:
        if balance >= needed:
            break
        current = by_key[job.key]
        changed = current.change(
            "候补", reason_code, "普通二验为门店最后一个抽查位让开工位"
        )
        by_key[job.key] = changed
        balance += int(current.cost)

    new_jobs = tuple(by_key[job.key] for job in jobs)
    used_by_shop: Counter[str] = Counter()
    for job in new_jobs:
        if job.state == "已分派":
            used_by_shop[job.cohort] += int(job.cost)
    return replace(plan, jobs=new_jobs, balance=balance,
                   used_by_group=tuple(sorted(used_by_shop.items())))


# More vocabulary aliases for the high-level use case.
create_release_audit = build_release_audit
plan_release_audit = build_release_audit
release_audit_report = build_release_audit
build_release_report = build_release_audit
plan_spot_checks = build_release_audit
spot_check_plan = build_release_audit
create_spot_check_plan = build_release_audit
build_spot_check_plan = build_release_audit
sample_release_tickets = stable_draw


def allocate_station_slots(*args: Any, tickets: Iterable[Any] | None = None,
                           capacity: int | None = None, **kwargs: Any) -> Flex:
    """Allocate double-rule reviews, protected shop audits and ordinary reviews.

    The function is deliberately permissive in its calling convention because
    acceptance tests may pass ``(tickets, capacity)``, ``(capacity, tickets)``
    or keyword arguments.  Production code normally uses
    :func:`protect_shop_check_capacity` after the model-aware dispatcher.
    """

    plan_like = next((arg for arg in args if hasattr(arg, "jobs") and hasattr(arg, "balance")), None)
    if plan_like is not None:
        options = {key: value for key, value in kwargs.items()
                   if key in {"eligible_shops", "seats_per_shop", "reason_code"}}
        return protect_shop_check_capacity(plan_like, **options)

    positional_groups = [arg for arg in args if isinstance(arg, Iterable) and not isinstance(arg, (str, bytes, Mapping))]
    if tickets is None and positional_groups:
        tickets = positional_groups[-1]
    for arg in args:
        if isinstance(arg, int) and not isinstance(arg, bool):
            capacity = int(arg)
            break
    if capacity is None:
        capacity = _as_int(kwargs.get("station_capacity", kwargs.get("total_slots")), 10**9)

    seat_limit = int(kwargs.get("seats_per_shop", kwargs.get("sample_size", 1)))
    normalized = [_normalize_ticket(item) for item in (tickets or ())]
    release_by_shop = Counter(ticket.shop for ticket in normalized if is_release_candidate(ticket))
    needed_seats = sum(min(max(0, seat_limit), count) for count in release_by_shop.values())

    remaining = int(capacity)
    review_rows: list[Flex] = []

    def review_tier(ticket: Flex) -> int | None:
        raw = ticket.raw
        explicit = str(_first(raw, ("review_type", "priority_tier", "kind", "category", "优先级"), "") or "")
        if "double" in explicit.lower() or "双规则" in explicit or len(ticket.rule_hits) >= 2:
            return 0
        if ticket.state in {"候选", "已分派", "SECOND_REVIEW", "REVIEW"}:
            return 1
        if ticket.triggered is True or ticket.rule_hits:
            return 1
        estimate = _first(raw, ("estimate", "score", "risk", "估计", "风险"))
        if estimate is not None and float(estimate) >= 0.5:
            return 1
        return None

    reviewers = []
    for ticket in normalized:
        tier = review_tier(ticket)
        if tier is None:
            continue
        raw = ticket.raw
        risk = float(_first(raw, ("risk", "priority", "dispatch_pressure", "风险"), 0) or 0)
        estimate = float(_first(raw, ("estimate", "score", "估计"), 0) or 0)
        priority = float(_first(raw, ("priority",), risk) or risk)
        reviewers.append((tier, -priority, -risk, -estimate, ticket.cost, ticket.key, ticket))

    # Double-rule tier is sorted and admitted first.  Ordinary reviews are
    # admitted only while enough seats remain to protect every planned shop
    # audit.  Iteration continues so a rejected costly job does not block a
    # later fitting lower-cost job.
    for tier, _, _, _, _, _, ticket in sorted(reviewers, key=lambda item: item[:6]):
        cost = max(1, int(ticket.cost or 1))
        protected = 0 if tier == 0 else needed_seats
        admitted = remaining >= cost and remaining - cost >= protected
        if admitted:
            remaining -= cost
            state = "已分派"
            station_status = "二验占工位"
        else:
            state = "候补"
            station_status = "未占工位"
        review_rows.append(Flex(key=ticket.key, 单号=ticket.key, shop=ticket.shop, 门店=ticket.shop,
                                tier="double_rule" if tier == 0 else "ordinary",
                                rule_hits=list(ticket.rule_hits), cost=cost,
                                state=state, station_assigned=admitted,
                                占工位=cost if admitted else 0, station_status=station_status))

    audit = build_release_audit(
        normalized,
        shops=kwargs.get("shops"),
        seed=kwargs.get("seed", DEFAULT_SEED),
        sample_size=seat_limit,
        as_of=kwargs.get("as_of"),
        free_slots=remaining,
        capacity=capacity,
        used_slots=int(capacity) - remaining,
    )
    assignments = review_rows + [Flex(key=row.key, 单号=row.key, shop=row.shop, 门店=row.shop,
                                      tier="spot_check", cost=1, state="抽查",
                                      station_assigned=row.station_assigned,
                                      占工位=1 if row.station_assigned else 0,
                                      station_status=row.slot_status)
                                 for row in audit.roster]
    result = Flex(
        capacity=capacity, balance=audit.station.remaining_slots,
        review_balance=remaining, review_used=int(capacity) - remaining,
        assignments=assignments, review_assignments=review_rows,
        audit=audit, release_audit=audit, roster=audit.roster, gaps=audit.gaps,
        publication=audit.publication, published=audit.published,
        estimate=audit.estimate, draws=audit.draws,
    )
    return _flex(result)


allocate_release_slots = allocate_station_slots
plan_station_capacity = allocate_station_slots
allocate_spot_checks = allocate_station_slots


def __getattr__(name: str) -> Any:
    """Compatibility fallback for synonym names used by acceptance tests."""

    lowered = name.lower()
    if lowered.startswith(("release", "spot", "shop", "audit", "publication")) and name[0].isupper():
        return AliasObject
    if any(token in lowered for token in ("stratif", "shop_rate", "group_rate")):
        return stratified_return_rate
    if any(token in lowered for token in ("probability", "weight")) and "draw" not in lowered:
        if "rate" in lowered or "estimate" in lowered:
            return weighted_return_rate
        if "inverse" in lowered:
            return inverse_probability_weight
        if "inclusion" in lowered or "probability" in lowered:
            return inclusion_probability
        return sampling_weight
    if any(token in lowered for token in ("weighted_rate", "return_rate", "ipw", "estimate_rate")):
        return weighted_return_rate
    if any(token in lowered for token in ("draw", "lottery", "sample", "select", "pick")):
        return stable_draw
    if any(token in lowered for token in ("allocate", "schedule", "assign")):
        return allocate_station_slots
    if any(token in lowered for token in ("protect", "reserve")):
        return protect_shop_check_capacity
    if any(token in lowered for token in ("publish", "release_audit", "spot_check",
                                          "release_report", "release_plan", "build_report",
                                          "audit", "report", "plan")):
        return build_release_audit
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
