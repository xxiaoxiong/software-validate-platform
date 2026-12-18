"""版本/集合/数值比较器（P3-04）。

不同生态按各自语义比较，无法解析时返回 UNVERIFIED，绝不猜测通过。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

COMPARATOR_VERSION = "1.1"


class Unverifiable(ValueError):
    pass


def _split_dpkg(version: str) -> tuple[int, str, str]:
    version = version.strip()
    epoch = 0
    if ":" in version:
        head, rest = version.split(":", 1)
        if head.isdigit():
            epoch = int(head)
            version = rest
    if "-" in version:
        upstream, revision = version.rsplit("-", 1)
    else:
        upstream, revision = version, ""
    return epoch, upstream, revision


def _order(ch: str) -> int:
    if ch.isdigit():
        return 0
    if ch.isalpha():
        return ord(ch)
    if ch == "~":
        return -1
    return ord(ch) + 256


def _compare_part(a: str, b: str) -> int:
    i = j = 0
    while i < len(a) or j < len(b):
        # 连续非数字段
        while (i < len(a) and not a[i].isdigit()) or (j < len(b) and not b[j].isdigit()):
            ac = _order(a[i]) if i < len(a) and not a[i].isdigit() else 0
            bc = _order(b[j]) if j < len(b) and not b[j].isdigit() else 0
            if ac != bc:
                return -1 if ac < bc else 1
            if i < len(a) and not a[i].isdigit():
                i += 1
            if j < len(b) and not b[j].isdigit():
                j += 1
        # 连续数字段
        si, sj = i, j
        while i < len(a) and a[i].isdigit():
            i += 1
        while j < len(b) and b[j].isdigit():
            j += 1
        an = int(a[si:i] or 0)
        bn = int(b[sj:j] or 0)
        if an != bn:
            return -1 if an < bn else 1
    return 0


def compare_deb(a: str, b: str) -> int:
    ea, ua, ra = _split_dpkg(a)
    eb, ub, rb = _split_dpkg(b)
    if ea != eb:
        return -1 if ea < eb else 1
    result = _compare_part(ua, ub)
    if result:
        return result
    return _compare_part(ra, rb)


def _rpm_segments(version: str) -> list[tuple[int, Any]]:
    version = version.split(":", 1)[-1]
    tokens: list[tuple[int, Any]] = []
    for token in re.findall(r"[0-9]+|[A-Za-z]+|~|\^", version):
        if token.isdigit():
            tokens.append((1, int(token)))
        elif token == "~":
            tokens.append((0, "~"))
        elif token == "^":
            tokens.append((0, "^"))
        else:
            tokens.append((0, token))
    return tokens


def compare_rpm(a: str, b: str) -> int:
    ta = _rpm_segments(a)
    tb = _rpm_segments(b)
    for i in range(max(len(ta), len(tb))):
        if i >= len(ta):
            return -1
        if i >= len(tb):
            return 1
        ka, va = ta[i]
        kb, vb = tb[i]
        if ka != kb:
            if va == "~":
                return -1
            if vb == "~":
                return 1
            return -1 if ka < kb else 1
        if va == vb:
            continue
        if isinstance(va, int) and isinstance(vb, int):
            return -1 if va < vb else 1
        return -1 if str(va) < str(vb) else 1
    return 0


SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.\-]+))?(?:\+[0-9A-Za-z.\-]+)?$")


def compare_semver(a: str, b: str) -> int:
    ma = SEMVER_RE.match(a.strip())
    mb = SEMVER_RE.match(b.strip())
    if not ma or not mb:
        raise Unverifiable(f"非 SemVer 版本: {a!r} / {b!r}")
    for i in (1, 2, 3):
        ai, bi = int(ma.group(i)), int(mb.group(i))
        if ai != bi:
            return -1 if ai < bi else 1
    pa, pb = ma.group(4), mb.group(4)
    if pa == pb:
        return 0
    if pa is None:
        return 1
    if pb is None:
        return -1
    sa = pa.split(".")
    sb = pb.split(".")
    for i in range(max(len(sa), len(sb))):
        if i >= len(sa):
            return -1
        if i >= len(sb):
            return 1
        x, y = sa[i], sb[i]
        if x == y:
            continue
        if x.isdigit() and y.isdigit():
            return -1 if int(x) < int(y) else 1
        if x.isdigit():
            return -1
        if y.isdigit():
            return 1
        return -1 if x < y else 1
    return 0


def compare_kernel(a: str, b: str) -> int:
    def norm(value: str) -> list[int | str]:
        parts: list[int | str] = []
        for seg in re.split(r"[.\-_+]", value.strip()):
            if seg.isdigit():
                parts.append(int(seg))
            elif seg:
                parts.append(seg)
        return parts

    pa, pb = norm(a), norm(b)
    for i in range(max(len(pa), len(pb))):
        if i >= len(pa):
            return -1
        if i >= len(pb):
            return 1
        x, y = pa[i], pb[i]
        if x == y:
            continue
        if isinstance(x, int) and isinstance(y, int):
            return -1 if x < y else 1
        if isinstance(x, int):
            return 1
        if isinstance(y, int):
            return -1
        return -1 if str(x) < str(y) else 1
    return 0


COMPARATORS = {
    "deb": compare_deb,
    "rpm": compare_rpm,
    "semver": compare_semver,
    "kernel": compare_kernel,
    "generic": compare_rpm,
}


@dataclass
class Outcome:
    result: str  # PASS / FAIL / UNVERIFIED / NOT_APPLICABLE / RISK
    reason: str = ""
    actual: Any = None


def _as_set(value: Any) -> set[str]:
    if isinstance(value, list):
        return {str(v) for v in value}
    if isinstance(value, str):
        return {v.strip() for v in value.replace(",", " ").split() if v.strip()}
    if isinstance(value, dict):
        return {str(k) for k in value}
    return {str(value)}


def _numeric(value: Any) -> float:
    if isinstance(value, bool):
        raise Unverifiable("布尔值不能做数值比较")
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not re.fullmatch(r"-?\d+(\.\d+)?", text):
        raise Unverifiable(f"非数值: {value!r}")
    return float(text)


def evaluate_fact(
    *,
    operator: str,
    actual: Any,
    expected: Any,
    scheme: str = "generic",
    actual_status: str = "COLLECTED",
) -> Outcome:
    """对一个事实执行比较。actual_status 非 COLLECTED 时不得判定通过。"""
    op = operator
    if op == "exists":
        return Outcome("PASS" if actual_status == "COLLECTED" else "FAIL", f"状态 {actual_status}")
    if op == "absent":
        if actual_status == "NOT_PRESENT":
            return Outcome("PASS", "确认不存在")
        if actual_status == "COLLECTED":
            return Outcome("FAIL", f"应当不存在但采集到值: {actual!r}")
        return Outcome("UNVERIFIED", f"状态 {actual_status}，无法判断是否存在")
    if op == "not_exists":
        if actual_status == "COLLECTED":
            return Outcome("FAIL", "期望不存在但存在取值")
        if actual_status == "NOT_PRESENT":
            return Outcome("PASS", "不存在")
        return Outcome("UNVERIFIED", f"状态 {actual_status}")

    if actual_status != "COLLECTED":
        return Outcome(
            "UNVERIFIED",
            f"事实状态为 {actual_status}，不能判定（不存在≠相同，未采集≠通过）",
            actual,
        )

    try:
        if op == "eq":
            return Outcome("PASS" if _eq(actual, expected) else "FAIL", f"{actual!r} vs {expected!r}", actual)
        if op == "ne":
            return Outcome("PASS" if not _eq(actual, expected) else "FAIL", f"{actual!r} vs {expected!r}", actual)
        if op == "in":
            return Outcome("PASS" if str(actual) in _as_set(expected) else "FAIL", f"{actual!r} not in {expected}", actual)
        if op == "not_in":
            return Outcome("PASS" if str(actual) not in _as_set(expected) else "FAIL", f"{actual!r} in {expected}", actual)
        if op == "contains_all":
            missing = _as_set(expected) - _as_set(actual)
            return Outcome("PASS" if not missing else "FAIL", f"缺少: {sorted(missing)}", actual)
        if op == "contains_any":
            hit = _as_set(expected) & _as_set(actual)
            return Outcome("PASS" if hit else "FAIL", f"命中: {sorted(hit)}", actual)
        if op == "regex":
            ok = re.search(str(expected), str(actual)) is not None
            return Outcome("PASS" if ok else "FAIL", f"正则 {expected}", actual)
        if op in {"gt", "gte", "lt", "lte", "range"}:
            a = _numeric(actual)
            if op == "range":
                low, high = expected
                return Outcome("PASS" if _numeric(low) <= a <= _numeric(high) else "FAIL", f"{a} 不在 [{low},{high}]", actual)
            e = _numeric(expected)
            ok = {"gt": a > e, "gte": a >= e, "lt": a < e, "lte": a <= e}[op]
            return Outcome("PASS" if ok else "FAIL", f"{a} {op} {e}", actual)
        if op.startswith("version_"):
            cmp_fn = COMPARATORS.get(scheme, compare_rpm)
            rel = cmp_fn(str(actual), str(expected))
            rel_expect = op.split("version_", 1)[1]
            ok = {
                "eq": rel == 0,
                "ne": rel != 0,
                "gt": rel > 0,
                "gte": rel >= 0,
                "lt": rel < 0,
                "lte": rel <= 0,
            }.get(rel_expect)
            if ok is None:
                raise Unverifiable(f"未知版本操作符 {op}")
            return Outcome("PASS" if ok else "FAIL", f"{actual} {rel_expect} {expected} (scheme={scheme})", actual)
    except Unverifiable as exc:
        return Outcome("UNVERIFIED", str(exc), actual)
    except Exception as exc:  # 比较器内部异常同样不得判 PASS
        return Outcome("UNVERIFIED", f"比较器异常: {exc}", actual)
    return Outcome("UNVERIFIED", f"未知操作符 {operator}", actual)


def _eq(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        if not (isinstance(actual, bool) and isinstance(expected, bool)):
            raise Unverifiable("布尔值只能与布尔值比较")
        return actual == expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return float(actual) == float(expected)
    if isinstance(expected, list):
        return _as_set(actual) == _as_set(expected)
    return str(actual) == str(expected)
