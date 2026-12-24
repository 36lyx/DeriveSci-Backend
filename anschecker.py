"""DeriveSci-Backend/anschecker.py
Copyright (c) 2026 Louis Liu  All rights reserved.

判题编排：读取数据库答案 JSON，调用 ansverify 判定用户答案，汇总测试点状态。

答案 JSON 形如::

    [
      {
        "label": "小题标签",
        "tps": [
          [{"n": 1}, "4-2ln(5)+C"],
          [{}, "x^2/2+C"]
        ],
        "mode": "exact",              # 可选：exact | antiderivative
        "imag_variables": ["z"]       # 可选：非实数（复数）变量；默认全部为实数
      },
      ...
    ]

每个测试点为 ``[context, gold]``：
  - ``context``：代入绑定（符号名 → 数值/表达式字符串），可为 ``{}``；
  - ``gold``：该测试点标准答案字符串。

``mode`` / ``imag_variables`` 作用在整道小题（schema）上，对该小题全部测试点生效。
"""

from __future__ import annotations

import enum
from collections.abc import Mapping, Sequence
from typing import Any

import sympy as sp
from sympy.core.basic import Basic
from sympy.matrices.matrixbase import MatrixBase

from ansverify import (
    EquivMode,
    ParsedAnswer,
    TimeoutException,
    is_equivalent,
    parse_answer,
)

__all__ = [
    "TPStatus",
    "check_answer",
    "check_answers",
    "testpoints_passedlist",
    "serialize_parsed_expr",
    "serialize_testpoints",
    "serialize_check_result",
]

_DEFAULT_PARSE_TIMEOUT = 5.0
_DEFAULT_CHECK_TIMEOUT = 8.0


class TPStatus(enum.Enum):
    CORRECT = 1
    INCORRECT = 2
    PARSEERR = 3
    EVALERR = 4
    TIMEOUT = 5
    ANSERR = 6


def testpoints_passedlist(testpoints: Sequence[TPStatus]) -> list[bool]:
    return [tp == TPStatus.CORRECT for tp in testpoints]


def serialize_parsed_expr(expr: Basic | MatrixBase | None) -> str | None:
    """将解析出的 SymPy 表达式序列化为前端可用的 LaTeX 字符串。"""
    if expr is None:
        return None
    try:
        return sp.latex(expr)
    except Exception:
        try:
            return str(expr)
        except Exception:
            return None


def serialize_testpoints(
    testpoints: Sequence[Sequence[TPStatus]],
) -> list[list[str]]:
    """``TPStatus`` 嵌套列表 → 状态名字符串嵌套列表（如 ``\"CORRECT\"``）。"""
    return [[tp.name for tp in row] for row in testpoints]


def serialize_check_result(
    parsed_list: Sequence[Basic | MatrixBase | None] | None,
    testpoints: Sequence[Sequence[TPStatus]] | None,
) -> dict[str, Any]:
    """组装判题 API 的 ``data`` 字段核心内容。"""
    parsed = list(parsed_list or [])
    tps = list(testpoints or [])
    passed = testpoints_passedlist([tp for row in tps for tp in row])
    return {
        "parsedAnswers": [serialize_parsed_expr(p) for p in parsed],
        "testpoints": serialize_testpoints(tps),
        "isPassed": bool(passed) and all(passed),
        "score": (100 * sum(passed) // len(passed)) if passed else 0,
    }


def _sympy_objs(parsed: ParsedAnswer) -> list[Basic | MatrixBase]:
    return [x for x in parsed if isinstance(x, (Basic, MatrixBase))]


def _imag_name_set(imag_variables: Sequence[str] | None) -> frozenset[str]:
    if not imag_variables:
        return frozenset()
    return frozenset(str(n).strip() for n in imag_variables if str(n).strip())


def _coerce_mode(value: Any) -> EquivMode:
    if value is None or value == "":
        return EquivMode.EXACT
    try:
        return EquivMode.coerce(value)
    except ValueError:
        return EquivMode.EXACT


def _coerce_str_list(value: Any) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        name = value.strip()
        return [name] if name else None
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        names = [str(v).strip() for v in value if str(v).strip()]
        return names or None
    return None


def _normalize_userans_list(userans: Any, n_schemas: int) -> list[str]:
    if isinstance(userans, list):
        items = ["" if x is None else str(x) for x in userans]
    elif userans is None:
        items = []
    else:
        items = [str(userans)]
    if len(items) < n_schemas:
        items = items + [""] * (n_schemas - len(items))
    return items[:n_schemas] if n_schemas else items


def _display_parsed(parsed: ParsedAnswer) -> Basic | MatrixBase | None:
    objs = _sympy_objs(parsed)
    return objs[0] if objs else None


def _parse_context_value(
    value: Any,
    *,
    imag_variables: Sequence[str] | None,
    timeout: float,
) -> Basic | MatrixBase | None:
    if isinstance(value, bool):
        return sp.Integer(int(value))
    if isinstance(value, int):
        return sp.Integer(value)
    if isinstance(value, float):
        return sp.Float(value)
    if isinstance(value, (Basic, MatrixBase)):
        return value
    text = str(value).strip()
    if not text:
        return None
    parsed = parse_answer(text, timeout=timeout, imag_variables=imag_variables)
    objs = _sympy_objs(parsed)
    return objs[0] if objs else None


def _build_subs(
    context: Mapping[str, Any] | None,
    *,
    imag_variables: Sequence[str] | None,
    timeout: float,
) -> dict[sp.Symbol, Basic | MatrixBase]:
    if not context:
        return {}
    imag_names = _imag_name_set(imag_variables)
    subs: dict[sp.Symbol, Basic | MatrixBase] = {}
    for key, raw in context.items():
        name = str(key).strip()
        if not name:
            continue
        val = _parse_context_value(
            raw, imag_variables=imag_variables, timeout=timeout
        )
        if val is None:
            continue
        # 默认实数；imag 列表中的为一般复数符号。两种键都挂上以防假设不一致。
        if name in imag_names:
            subs[sp.Symbol(name)] = val
            subs[sp.Symbol(name, real=True)] = val
        else:
            subs[sp.Symbol(name, real=True)] = val
            subs[sp.Symbol(name)] = val
    return subs


def _apply_subs(
    parsed: ParsedAnswer, subs: Mapping[sp.Symbol, Basic | MatrixBase]
) -> ParsedAnswer:
    if not subs:
        return parsed
    out: ParsedAnswer = []
    for item in parsed:
        if isinstance(item, (Basic, MatrixBase)):
            try:
                out.append(item.subs(dict(subs)))
            except Exception:
                out.append(item)
        else:
            out.append(item)
    return out


def _split_testpoint(tp: Any) -> tuple[dict[str, Any] | None, str | None, TPStatus | None]:
    """拆成 (context, gold_str, 错误状态)。错误时前两者为 None。"""
    if isinstance(tp, str):
        return {}, tp, None
    if isinstance(tp, Sequence) and not isinstance(tp, (str, bytes, bytearray)):
        if len(tp) == 0:
            return None, None, TPStatus.ANSERR
        if len(tp) == 1:
            gold = tp[0]
            if not isinstance(gold, str):
                return None, None, TPStatus.ANSERR
            return {}, gold, None
        if len(tp) >= 2:
            ctx, gold = tp[0], tp[1]
            if gold is None:
                return None, None, TPStatus.ANSERR
            if not isinstance(gold, str):
                gold = str(gold)
            if ctx is None:
                ctx = {}
            if not isinstance(ctx, dict):
                return None, None, TPStatus.ANSERR
            return ctx, gold, None
    return None, None, TPStatus.ANSERR


def _parse_user(
    userans: str,
    *,
    imag_variables: Sequence[str] | None,
    timeout: float,
) -> tuple[ParsedAnswer | None, TPStatus | None]:
    """解析用户答案。失败返回 (None, 状态)。

    超时由 Math-Verify 在主线程用 signal 处理；不可再套线程版 func_timeout。
    """
    try:
        parsed = parse_answer(
            userans, timeout=timeout, imag_variables=imag_variables
        )
    except TimeoutException:
        return None, TPStatus.TIMEOUT
    except Exception:
        return None, TPStatus.PARSEERR

    if not _sympy_objs(parsed):
        return None, TPStatus.PARSEERR
    return parsed, None


def check_answer(
    gold: str,
    userans: str | ParsedAnswer,
    *,
    context: Mapping[str, Any] | None = None,
    mode: EquivMode | str | None = EquivMode.EXACT,
    imag_variables: Sequence[str] | None = None,
    variables: Sequence[str] | None = None,
    timeout: float = _DEFAULT_CHECK_TIMEOUT,
) -> TPStatus:
    """判定单个测试点。

    Parameters
    ----------
    gold:
        标准答案字符串。
    userans:
        用户答案字符串，或已 ``parse_answer`` 的结果（便于多测试点复用）。
    context:
        变量代入表，如 ``{"n": 1}``。会同时作用于标准答案与用户答案。
    mode / imag_variables / variables:
        传给 :func:`ansverify.is_equivalent`。
    """
    parse_timeout = min(timeout, _DEFAULT_PARSE_TIMEOUT)

    if isinstance(userans, str):
        user_parsed, err = _parse_user(
            userans, imag_variables=imag_variables, timeout=parse_timeout
        )
        if err is not None:
            return err
    else:
        user_parsed = userans
        if not isinstance(user_parsed, list) or not _sympy_objs(user_parsed):
            return TPStatus.PARSEERR

    try:
        gold_parsed = parse_answer(
            gold, timeout=parse_timeout, imag_variables=imag_variables
        )
    except TimeoutException:
        return TPStatus.TIMEOUT
    except Exception:
        return TPStatus.ANSERR

    if not _sympy_objs(gold_parsed):
        return TPStatus.ANSERR

    try:
        subs = _build_subs(
            context, imag_variables=imag_variables, timeout=parse_timeout
        )
        gold_sub = _apply_subs(gold_parsed, subs)
        user_sub = _apply_subs(user_parsed, subs)

        ok = is_equivalent(
            gold_sub,
            user_sub,
            mode=_coerce_mode(mode),
            variables=variables,
            imag_variables=imag_variables,
            timeout=timeout,
        )
    except TimeoutException:
        return TPStatus.TIMEOUT
    except Exception:
        return TPStatus.EVALERR

    return TPStatus.CORRECT if ok else TPStatus.INCORRECT


def _check_schema(
    schema: Mapping[str, Any],
    userans: str,
    *,
    timeout: float,
) -> tuple[Basic | MatrixBase | None, list[TPStatus]]:
    """判一道小题（一个 answer schema）。"""
    if not isinstance(schema, Mapping):
        return None, []

    tps_raw = schema.get("tps")
    if not isinstance(tps_raw, list):
        return None, []

    mode = _coerce_mode(schema.get("mode"))
    imag_variables = _coerce_str_list(schema.get("imag_variables"))
    # 可选：积分变量列表（antiderivative）；未给出时由 ansverify 推断
    variables = _coerce_str_list(schema.get("variables"))

    parse_timeout = min(timeout, _DEFAULT_PARSE_TIMEOUT)
    user_parsed, err = _parse_user(
        userans, imag_variables=imag_variables, timeout=parse_timeout
    )
    if err is not None:
        return None, [err] * len(tps_raw)

    display = _display_parsed(user_parsed)
    statuses: list[TPStatus] = []

    for tp in tps_raw:
        ctx, gold, split_err = _split_testpoint(tp)
        if split_err is not None:
            statuses.append(split_err)
            continue
        assert ctx is not None and gold is not None
        statuses.append(
            check_answer(
                gold,
                user_parsed,
                context=ctx,
                mode=mode,
                imag_variables=imag_variables,
                variables=variables,
                timeout=timeout,
            )
        )

    return display, statuses


def check_answers(
    answers: Sequence[Mapping[str, Any]] | None,
    userans: Any,
    *,
    timeout: float = _DEFAULT_CHECK_TIMEOUT,
) -> tuple[list[Basic | MatrixBase | None], list[list[TPStatus]]]:
    """按数据库答案 JSON 判用户提交。

    Parameters
    ----------
    answers:
        题目标准答案列表（每个元素为一个 answer schema）。
    userans:
        用户答案：单个字符串，或与 schema 对齐的字符串列表。

    Returns
    -------
    user_parsed_list:
        与 schema 对齐；每项为该小题用户答案解析出的主表达式，失败为 ``None``。
    testpoints_list:
        与 schema 对齐；每项为该小题各测试点的 :class:`TPStatus` 列表。
    """
    if not answers:
        return [], []

    schemas = list(answers)
    user_list = _normalize_userans_list(userans, len(schemas))

    parsed_list: list[Basic | MatrixBase | None] = []
    tps_list: list[list[TPStatus]] = []

    for schema, ua in zip(schemas, user_list, strict=True):
        display, statuses = _check_schema(schema, ua, timeout=timeout)
        parsed_list.append(display)
        tps_list.append(statuses)

    return parsed_list, tps_list
