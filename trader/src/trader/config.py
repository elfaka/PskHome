"""설정. 두 곳에서 온다.

- trader.env(`.env`, 환경변수 `TRADER_*`): DB 접속·모드·계좌·시세 출처·종목·전략 등 **접속·실행 정보**
- DB(engine_state `settings`): 수수료·세율·슬리피지·위험 한도·손절/목표 배수 등 **운영 설정** (`control.TUNABLE`)
  화면에서 바꾸고, 엔진이 기동할 때와 감시 주기마다 읽는다. DB 에 아직 없으면 처음 한 번 trader.env 값을 옮긴다
  (`control.resolve_settings`)

수수료·세율·슬리피지·위험 한도는 **기본값이 없다**. 값을 임의로 확정하지 않기 위해서이며,
DB 에도 trader.env 에도 없으면 엔진이 기동하지 않는다. 템플릿은 `.env.example`.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, create_model, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from trader.market import valid_symbol
from trader.money import RoundingMode

# 전략 이름 — 1분봉 판단(신호) / 주간 목표 비중 (app.build_strategies 와 같아야 한다)
MINUTE_STRATEGIES: tuple[str, ...] = ("ma_cross",)
WEEKLY_STRATEGIES: tuple[str, ...] = ("c2_momentum", "c1_trend", "c3_vol")
# 4시간봉 목표 비중 (strategy/swing.py) — 그림자로만 (docs/crypto-t2-shadow-plan.md)
SWING_STRATEGIES: tuple[str, ...] = ("t2_ema4h",)

NonNegDecimal = Annotated[Decimal, Field(ge=0)]
PosDecimal = Annotated[Decimal, Field(gt=0)]
Rate = Annotated[Decimal, Field(ge=0, lt=1)]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TRADER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    # ── 실행 ──────────────────────────────────────────────────────────────
    # 1단계는 가상매매만 존재한다. 실주문 모드는 값 자체가 없다.
    mode: Literal["paper"] = "paper"
    account_name: str = Field(default="paper-default", min_length=1, max_length=64)

    # mysql+pymysql://trader_app:<pw>@host:3306/trader
    database_url: SecretStr

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = True

    # ── 시세 ──────────────────────────────────────────────────────────────
    # synthetic: 모의 생성, csv: 파일 재생, upbit: 백엔드(/api/crypto)를 거친 업비트 실시세 (읽기 전용)
    feed: Literal["synthetic", "csv", "upbit"] = "synthetic"
    # fast: 시세 시각대로 가상 시계를 움직이며 기다리지 않는다 (재생)
    # realtime: 실제 시각으로 돈다 (synthetic 만 지원)
    pace: Literal["fast", "realtime"] = "fast"
    feed_csv_path: Path | None = None
    # 업비트 원화 마켓 코드 (KRW-XXX)
    symbols: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["KRW-BTC", "KRW-ETH"])
    synthetic_seed: int = 42
    synthetic_start_price: PosDecimal = Decimal(100_000_000)
    # 합성 시세 한 틱 움직임 — 가격의 0.1% (너무 작으면 ATR 이 비용보다 작아 모든 매수가 손익비로 막힌다)
    synthetic_tick_size: PosDecimal = Decimal(100_000)
    synthetic_tick_seconds: int = Field(default=10, ge=1)
    # fast 모드에서 생성할 거래일 수 (realtime 은 무한)
    synthetic_days: int = Field(default=1, ge=1)

    # 백엔드 공개 API — 개발 PC 는 운영 공개 주소, 운영 서버는 같은 네트워크의 백엔드
    backend_base_url: str = "https://elfaka.kr"
    # feed=upbit 폴링 간격 (백엔드는 체결·호가를 1초 캐시한다)
    upbit_poll_seconds: Decimal = Field(default=Decimal(2), ge=1)

    bar_interval_seconds: int = Field(default=60, ge=1)
    max_quote_age_seconds: int = Field(default=5, ge=1)
    # 봉이 이만큼 연속으로 비면 데이터 누락으로 보고 해당 종목 판단을 초기화한다
    max_missing_bars: int = Field(default=2, ge=1)

    # 시장 규칙(24시간·하루 경계 KST 09:00·호가 단위·최소 주문 5,000원·수량 8자리)은 설정이 아니다 — trader.market

    # ── 가상 브로커 ───────────────────────────────────────────────────────
    paper_initial_cash: PosDecimal
    commission_rate_buy: Rate
    commission_rate_sell: Rate
    sell_tax_rate: Rate
    fee_rounding: RoundingMode
    slippage_bps: NonNegDecimal
    # 한 시세 틱의 거래량 중 내 주문이 체결될 수 있는 비율 (부분 체결 모델)
    participation_rate: Annotated[Decimal, Field(gt=0, le=1)]

    # ── 위험 관리 ─────────────────────────────────────────────────────────
    risk_max_order_value: PosDecimal
    risk_max_position_value: PosDecimal
    risk_daily_loss_limit: PosDecimal
    # 주문 승인 유효 시간. 승인 후 이 시간이 지나면 브로커가 거부한다
    risk_approval_ttl_seconds: int = Field(default=5, ge=1)
    # 손절·목표가 = 진입가 ∓ ATR(14) × 배수, 비용 차감 손익비 최소값
    risk_atr_stop_mult: PosDecimal = Decimal("1.5")
    risk_atr_take_mult: PosDecimal = Decimal(3)
    risk_min_risk_reward: PosDecimal = Decimal("1.5")
    risk_max_spread_bps: PosDecimal = Decimal(30)
    # 리밸런싱(목표 비중) 매수의 비중 한도 — 평가금액 대비. 종목별 / 전체 (기본값 없음)
    risk_max_symbol_weight: Annotated[Decimal, Field(gt=0, le=1)]
    risk_max_total_weight: Annotated[Decimal, Field(gt=0, le=1)]

    # ── 전략 ──────────────────────────────────────────────────────────────
    # 돌릴 전략과, 그중 주문하지 않고 신호·성과만 기록할 전략(그림자)
    # 주간 목표 비중: c2_momentum(28일 모멘텀, 주문)·c1_trend(200일선)·c3_vol(변동성 타깃) — strategy/weekly.py
    # ma_cross 는 1분봉 엔진 통합 테스트용이다 (운영에서 쓰지 않는다)
    strategies: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["c2_momentum", "c1_trend", "c3_vol"]
    )
    shadow_strategies: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["c1_trend", "c3_vol"])

    # 이동평균 교차 (테스트용)
    strategy_fast: int = Field(default=5, ge=1)
    strategy_slow: int = Field(default=20, ge=2)
    # 매수 1회에 쓸 금액. 수량 = 금액 / 종가 (소수 8자리 내림)
    strategy_order_value: PosDecimal

    # 동시에 보유(또는 미체결 매수)할 수 있는 종목 수. 비우면 제한 없음
    risk_max_open_positions: int | None = Field(default=None, ge=1, le=20)

    # ── 엔진 ──────────────────────────────────────────────────────────────
    killswitch_poll_seconds: Decimal = Decimal(1)
    health_check_seconds: Decimal = Decimal(5)
    quote_flush_size: int = Field(default=200, ge=1)

    @field_validator("risk_max_open_positions", mode="before")
    @classmethod
    def _blank_is_off(cls, v: object) -> object:
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("symbols", "strategies", "shadow_strategies", mode="before")
    @classmethod
    def _split_symbols(cls, v: object) -> object:
        if isinstance(v, str):
            return [s.strip() for s in v.split(",") if s.strip()]
        return v

    @field_validator("symbols")
    @classmethod
    def _check_symbols(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("종목이 하나 이상 필요하다")
        return _check_codes(v)

    @model_validator(mode="after")
    def _check(self) -> Settings:
        if self.strategy_fast >= self.strategy_slow:
            raise ValueError("strategy_fast 는 strategy_slow 보다 작아야 한다")
        if self.feed == "csv" and self.feed_csv_path is None:
            raise ValueError("feed=csv 이면 TRADER_FEED_CSV_PATH 가 필요하다")
        if self.feed == "csv" and self.pace == "realtime":
            raise ValueError("csv 재생은 pace=fast 만 지원한다")
        if self.feed == "upbit" and self.pace != "realtime":
            raise ValueError("feed=upbit 은 pace=realtime 이어야 한다")
        known = set(MINUTE_STRATEGIES) | set(WEEKLY_STRATEGIES) | set(SWING_STRATEGIES)
        if not self.strategies or set(self.strategies) - known:
            raise ValueError(f"strategies 는 {sorted(known)} 중에서 고른다")
        if set(self.shadow_strategies) - set(self.strategies):
            raise ValueError("shadow_strategies 는 strategies 안에 있어야 한다")
        # 4시간봉 전략은 아직 주문 경로가 없다 — 그림자로만 (주문 전환은 별도 계획·사용자 승인)
        swing_orders = [
            s for s in self.strategies if s in SWING_STRATEGIES and s not in self.shadow_strategies
        ]
        if swing_orders:
            raise ValueError(
                f"{', '.join(swing_orders)} 는 그림자로만 돌릴 수 있다 (shadow_strategies 에 넣는다)"
            )
        if set(self.strategies) <= set(SWING_STRATEGIES):
            raise ValueError("4시간봉 그림자 전략만으로는 돌리지 않는다 (주간·1분봉 전략이 하나 이상 필요)")
        if len(set(self.strategies) - set(self.shadow_strategies)) > 1:
            # 한 계좌를 여러 전략이 주문하면 서로의 포지션을 건드린다
            raise ValueError("주문하는 전략은 하나만 둘 수 있다 (나머지는 shadow_strategies 로)")
        # 매수 금액이 한도보다 크면 모든 매수가 거부된다 — 설정 실수를 기동·화면 변경 단계에서 막는다
        if self.strategy_order_value > self.risk_max_order_value:
            raise ValueError("strategy_order_value 는 risk_max_order_value 이하여야 한다")
        if self.risk_max_order_value > self.risk_max_position_value:
            raise ValueError("risk_max_order_value 는 risk_max_position_value 이하여야 한다")
        # 주간 전략이 주문하면 종목마다 평가금액 / 종목 수 만큼 담는다 — 비중 한도가 그보다 작으면 매수가 늘 거부된다
        if self.order_strategy in WEEKLY_STRATEGIES:
            alloc = Decimal(1) / len(self.symbols)
            if self.risk_max_symbol_weight < alloc:
                raise ValueError(f"risk_max_symbol_weight 는 종목 칸 비중 {alloc:.4f} 이상이어야 한다")
            if self.risk_max_total_weight < min(Decimal(1), alloc * len(self.symbols)):
                raise ValueError("risk_max_total_weight 는 1 이어야 한다 (모든 칸을 다 채울 수 있게)")
        if self.risk_max_symbol_weight > self.risk_max_total_weight:
            raise ValueError("risk_max_symbol_weight 는 risk_max_total_weight 이하여야 한다")
        return self

    @property
    def order_strategy(self) -> str | None:
        """주문하는 전략 (없으면 None)."""
        rest = [s for s in self.strategies if s not in self.shadow_strategies]
        return rest[0] if rest else None

    def secret_values(self) -> list[str]:
        """로그 마스킹 대상 비밀값."""
        return _db_secrets(self.database_url)


def _check_codes(v: list[str]) -> list[str]:
    for s in v:
        if not valid_symbol(s):  # 업비트 원화 마켓 코드
            raise ValueError(f"마켓 코드 형식이 아니다 (예: KRW-BTC): {s!r}")
    return v


def _db_secrets(url: SecretStr) -> list[str]:
    from sqlalchemy.engine import make_url

    try:
        pw = make_url(url.get_secret_value()).password
    except Exception:
        # URL 파싱 실패는 마스킹만 못 할 뿐, 접속 단계에서 어차피 기동이 막힌다
        pw = None
    return [str(pw)] if pw else []


class BootSettings(BaseModel):
    """trader.env 만으로 정해지는 접속·로그 설정.

    운영 설정(DB) 없이 만든다 — CLI halt/resume/status 와 기동 첫 단계(DB 접속 → 운영 설정 읽기)에서 쓴다.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    database_url: SecretStr
    account_name: str = Field(default="paper-default", min_length=1, max_length=64)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = True

    def secret_values(self) -> list[str]:
        return _db_secrets(self.database_url)


class _EnvBase(BaseSettings):
    # 설정은 클래스를 만들 때 정해져야 한다 (만든 뒤 model_config 를 바꾸면 적용되지 않는다).
    # .env 에는 TRADER_ 가 아닌 값(로컬 DB 컨테이너 비밀번호 등)도 있으므로 extra="ignore" 가 꼭 필요하다
    model_config = SettingsConfigDict(
        env_prefix="TRADER_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


# Settings 와 같은 환경변수·.env 를 읽되, 모든 값이 선택이고 형식 검사를 하지 않는 모델 (값 모으기 전용)
_EnvValues: type[BaseSettings] = create_model(  # type: ignore[call-overload]
    "_EnvValues",
    __base__=_EnvBase,
    **{name: (Annotated[Any, NoDecode], None) for name in Settings.model_fields},
)


# 빈 값이 "끔"을 뜻하는 설정 — 빈 값도 적힌 값으로 둔다
BLANK_MEANS_OFF = frozenset({"risk_max_open_positions"})


def load_env_values(env_file: str | None = ".env") -> dict[str, Any]:
    """trader.env·환경변수에 실제로 적힌 값만 모은다 (빈 값은 빼되, 빈 값이 "끔"인 설정은 둔다). 검증은 Settings 가 한다."""
    raw = _EnvValues(_env_file=env_file).model_dump()
    return {
        k: v
        for k, v in raw.items()
        if v is not None and (k in BLANK_MEANS_OFF or not (isinstance(v, str) and not v.strip()))
    }
