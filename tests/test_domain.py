"""领域层单测：聚合状态机、TTL 续期、裁决阈值、计分函数（零基础设施依赖）。"""

from datetime import UTC, datetime, timedelta

from event_platform.domain.event import Event, EventSource, EventStatus, GeoPoint
from event_platform.domain.scoring import distance_weight, haversine_m
from event_platform.domain.verdict import VerdictKind

T0 = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)


def make_event(**overrides: object) -> Event:
    defaults: dict[str, object] = {
        "id": 1,
        "type_code": "ACCIDENT",
        "source": EventSource.USER,
        "status": EventStatus.ACTIVE,
        "location": GeoPoint(lng=116.457, lat=39.908),
        "h3_res9": 0x8931AA475CBFFFF,
        "h3_res8": 0x8831AA475C7FFFF,
        "occurred_at": T0,
        "created_at": T0,
        "expire_at": T0 + timedelta(minutes=90),
        "last_confirmed_at": None,
        "score": 0.5,
        "report_count": 0,
        "confirm_count": 0,
        "deny_count": 0,
        "reporter_uid": 100,
    }
    defaults.update(overrides)
    return Event(**defaults)  # type: ignore[arg-type]


class TestConfirm:
    def test_confirm_renews_expire_at(self) -> None:
        e = make_event()
        later = T0 + timedelta(minutes=30)
        e.apply_verdict(VerdictKind.CONFIRM, 1.0, timedelta(minutes=90), later)
        assert e.expire_at == later + timedelta(minutes=90)
        assert e.confirm_count == 1
        assert e.score == 1.5

    def test_confirm_capped_by_max_alive(self) -> None:
        e = make_event()
        far = T0 + timedelta(days=8)
        e.apply_verdict(VerdictKind.CONFIRM, 1.0, timedelta(minutes=90), far)
        assert e.expire_at == T0 + timedelta(days=7)

    def test_confirm_on_terminal_rejected(self) -> None:
        from event_platform.domain.exceptions import InvalidTransition

        e = make_event(status=EventStatus.EXPIRED)
        try:
            e.apply_verdict(VerdictKind.CONFIRM, 1.0, timedelta(minutes=90), T0)
            raise AssertionError("expected InvalidTransition")
        except InvalidTransition:
            pass


class TestDeny:
    def test_deny_threshold_closes_event(self) -> None:
        e = make_event()
        for i in range(3):
            e.apply_verdict(VerdictKind.DENY, 1.0, timedelta(minutes=90), T0 + timedelta(minutes=i))
        assert e.status is EventStatus.REJECTED
        assert e.deny_count == 3

    def test_deny_with_confirm_does_not_close(self) -> None:
        e = make_event()
        e.apply_verdict(VerdictKind.CONFIRM, 1.0, timedelta(minutes=90), T0)
        for i in range(3):
            e.apply_verdict(VerdictKind.DENY, 1.0, timedelta(minutes=90), T0 + timedelta(minutes=i))
        assert e.status is EventStatus.ACTIVE


class TestMerge:
    def test_merge_report_adds_score_and_renews(self) -> None:
        e = make_event()
        later = T0 + timedelta(minutes=10)
        e.merge_report(EventSource.PARTNER, timedelta(minutes=90), later)
        assert e.report_count == 1
        assert e.score == 0.5 + 0.7
        assert e.expire_at == later + timedelta(minutes=90)

    def test_withdraw_transitions_to_resolved(self) -> None:
        e = make_event()
        e.withdraw()
        assert e.status is EventStatus.RESOLVED


class TestDerived:
    def test_needs_verification_when_score_low(self) -> None:
        e = make_event()
        assert e.needs_verification(timedelta(minutes=90), T0) is True

    def test_needs_verification_when_stale(self) -> None:
        e = make_event(score=5.0, last_confirmed_at=T0 - timedelta(hours=4))
        assert e.needs_verification(timedelta(minutes=90), T0) is True

    def test_weak_expose_for_mined(self) -> None:
        e = make_event(source=EventSource.MINED, score=0.3)
        assert e.is_weak_expose() is True


class TestScoring:
    def test_distance_weight_tiers(self) -> None:
        assert distance_weight(100.0) == 1.0
        assert distance_weight(800.0) == 0.5
        assert distance_weight(5000.0) == 0.2

    def test_haversine_beijing_shanghai(self) -> None:
        bj = GeoPoint(lng=116.40, lat=39.90)
        sh = GeoPoint(lng=121.47, lat=31.23)
        d = haversine_m(bj, sh)
        assert 1_000_000 < d < 1_130_000  # 约 1067 km

    def test_haversine_zero(self) -> None:
        p = GeoPoint(lng=116.0, lat=39.0)
        assert haversine_m(p, p) == 0.0
