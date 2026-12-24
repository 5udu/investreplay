"""对照组独立验算。"""

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from research_agent.adapters.records import Data, digest, encode


@dataclass(frozen=True)
class Case:
    """同题三组共用的本地数据，不携带未来退出字段。"""

    day: str
    previous: str
    codes: list[str]
    compare: list[int]
    hidden: int
    quotes: dict[int, tuple[str, str]]

    def public(self) -> Data:
        """外发时仅允许匿名前十编号和两个价格。"""
        return {
            "A": list(range(1, 11)),
            "B": self.compare,
            "prices": [
                [n, str(Decimal(before)), str(Decimal(after))]
                for n, (before, after) in self.quotes.items()
            ],
        }

    def fingerprint(self) -> str:
        """本地指纹覆盖两日日期、原编号映射、名单与可见报价。"""
        return digest(encode([self.day, self.previous, self.codes, self.public()]))


def rounded(x: Fraction, places: int) -> str:
    """整数除法处理十进制四舍五入，避免依赖被测系统的舍入函数。"""
    scale = 10**places
    q, r = divmod(abs(x.numerator) * scale, x.denominator)
    q += int(r * 2 >= x.denominator)
    return f"{'-' if x < 0 and q else ''}{q // scale}.{q % scale:0{places}d}"


def reference(case: Case, places: int = 6) -> Data:
    """独立从原始价格按有理数计算金标准。"""
    values = {i: 100 * (Fraction(c) / Fraction(p) - 1) for i, (p, c) in case.quotes.items()}

    def group(indices: list[int]) -> list:
        series = [values[i] for i in indices if i in values]
        return [
            len(series),
            sum(x > 0 for x in series),
            rounded(sum(series, Fraction()) / len(series), places),
        ]

    return {
        "A": group(list(range(1, 11))),
        "B": group(case.compare),
        "only": sorted(set(range(1, 11)) - set(case.compare)),
        "missing": sorted(set(range(1, 11)) - values.keys()),
        "confirm": False,
    }
