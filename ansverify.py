"""DeriveSci-Backend/ansverify.py
Copyright (c) 2026 Louis Liu  All rights reserved.

数学答案等价判定（表达式 / 集合等）。

基于 Math-Verify（parse + verify，底层 SymPy）做通用等价；
不定积分等「差一个常数」场景使用独立的 antiderivative 模式。

对外判题编排由 anschecker 负责；本模块只提供解析与等价判定核心。
"""

from __future__ import annotations

import enum
import logging
import multiprocessing
import re
import threading
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any, TypeAlias

import sympy as sp
from sympy.core.basic import Basic
from sympy.matrices.matrixbase import MatrixBase
from sympy.parsing.sympy_parser import (
    convert_xor,
    implicit_multiplication_application,
    parse_expr,
    standard_transformations,
)

from math_verify import parse as mv_parse
from math_verify import verify as mv_verify
from math_verify.errors import TimeoutException

__all__ = [
    "EquivMode",
    "ParsedAnswer",
    "TimeoutException",
    "parse_answer",
    "is_equivalent",
]

ParsedAnswer: TypeAlias = list[Basic | MatrixBase | str]

# Flask / WSGI 在工作线程中跑请求；Math-Verify 的 SIGALRM 只能在主线程用。
# 非主线程时改到子进程执行（子进程主线程可用 signal），并复用进程池。
_POOL: ProcessPoolExecutor | None = None
_POOL_LOCK = threading.Lock()


class _SuppressMathVerifyTimeoutWarning(logging.Filter):
    """我们已在非主线程用子进程接管超时；屏蔽 Math-Verify 的提示性 warning。"""

    def filter(self, record: logging.LogRecord) -> bool:
        return "Timeout is disabled" not in record.getMessage()


for _mv_logger_name in ("math_verify.parser", "math_verify.grader"):
    logging.getLogger(_mv_logger_name).addFilter(_SuppressMathVerifyTimeoutWarning())


def _signal_timeout_supported() -> bool:
    """Math-Verify 用 SIGALRM 做超时，仅主线程可靠。"""
    return threading.current_thread() is threading.main_thread()


def _coerce_timeout_seconds(timeout: int | float | None) -> int | None:
    """规范化超时秒数；``None`` / ``<=0`` 表示不限制。"""
    if timeout is None:
        return None
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return max(1, int(value))


def _process_pool() -> ProcessPoolExecutor:
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            ctx = multiprocessing.get_context("spawn")
            _POOL = ProcessPoolExecutor(max_workers=2, mp_context=ctx)
        return _POOL


def _mv_parse_job(text: str, parsing_timeout: int) -> ParsedAnswer:
    """子进程入口：在全新主线程里跑 Math-Verify parse（可用 SIGALRM）。"""
    return mv_parse(
        text,
        parsing_timeout=parsing_timeout,
        fallback_mode="first_match",
        extraction_mode="any_match",
        raise_on_error=False,
    )


def _mv_verify_job(
    gold: ParsedAnswer,
    pred: ParsedAnswer,
    float_rounding: int,
    numeric_precision: int,
    strict: bool,
    timeout_seconds: int,
) -> bool:
    """子进程入口：在全新主线程里跑 Math-Verify verify。"""
    return bool(
        mv_verify(
            gold,
            pred,
            float_rounding=float_rounding,
            numeric_precision=numeric_precision,
            strict=strict,
            timeout_seconds=timeout_seconds,
            raise_on_error=False,
        )
    )


def _run_in_process(fn: Any, timeout_seconds: int, *args: Any) -> Any:
    """在子进程中执行 ``fn``，``timeout_seconds`` 内未完成则抛 ``TimeoutException``。"""
    try:
        future = _process_pool().submit(fn, *args)
        # 外层略放宽，让子进程内 signal 先触发
        return future.result(timeout=timeout_seconds + 1)
    except FuturesTimeoutError as exc:
        raise TimeoutException("Operation timed out!") from exc
    except TimeoutException:
        raise
    except Exception:
        # 进程池损坏时重建一次
        global _POOL
        with _POOL_LOCK:
            if _POOL is not None:
                try:
                    _POOL.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                _POOL = None
        raise


# 积分常数常见写法：C, c, C1, c_1, C_2, ...
_INTEGRATION_CONST_RE = re.compile(r"^C_?\d*$", re.IGNORECASE)

# 常见函数名（长的在前，避免 arcsin 被拆成 arc+\sin）
_MATH_FUNCS: tuple[str, ...] = (
    "arcsin",
    "arccos",
    "arctan",
    "arccot",
    "arcsec",
    "arccsc",
    "arsinh",
    "arcosh",
    "artanh",
    "sinh",
    "cosh",
    "tanh",
    "coth",
    "sech",
    "csch",
    "sin",
    "cos",
    "tan",
    "cot",
    "sec",
    "csc",
    "exp",
    "log",
    "ln",
    "lg",
    "sqrt",
    "abs",
    "max",
    "min",
    "gcd",
    "lcm",
)

# 常见多字母常数 / 希腊字母 → LaTeX
_MATH_SYMBOLS: tuple[tuple[str, str], ...] = (
    ("infty", r"\infty"),
    ("infinity", r"\infty"),
    ("alpha", r"\alpha"),
    ("beta", r"\beta"),
    ("gamma", r"\gamma"),
    ("delta", r"\delta"),
    ("theta", r"\theta"),
    ("lambda", r"\lambda"),
    ("mu", r"\mu"),
    ("pi", r"\pi"),
    ("sigma", r"\sigma"),
    ("omega", r"\omega"),
    ("phi", r"\phi"),
    ("psi", r"\psi"),
)

_MATH_FUNC_ALT = "|".join(re.escape(f) for f in _MATH_FUNCS)
# 数字后也可接函数：2sin(x)；排除已是 \sin
_MATH_FUNC_CALL_RE = re.compile(
    rf"(?<![A-Za-z\\])({_MATH_FUNC_ALT})\s*\(",
    re.IGNORECASE,
)
_MATH_FUNC_TOKEN_RE = re.compile(
    rf"(?<![A-Za-z\\])({_MATH_FUNC_ALT})(?![A-Za-z])",
    re.IGNORECASE,
)
_MATH_FUNC_GLUED_RE = re.compile(
    rf"(?<![A-Za-z\\])({_MATH_FUNC_ALT})(?=[A-Za-z])",
    re.IGNORECASE,
)

_SYMPY_TRANSFORMATIONS = standard_transformations + (
    implicit_multiplication_application,
    convert_xor,
)

_DEFAULT_PARSE_TIMEOUT = 5
_DEFAULT_VERIFY_TIMEOUT = 5


class EquivMode(enum.Enum):
    """答案等价模式。"""

    EXACT = "exact"
    """结构 / 符号 / 数值等价（Math-Verify 默认语义）。"""

    ANTIDERIVATIVE = "antiderivative"
    """原函数族等价：允许相差与给定变量无关的常数（不定积分）。"""

    @classmethod
    def coerce(cls, value: EquivMode | str) -> EquivMode:
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().lower())
        except ValueError as exc:
            raise ValueError(
                f"unknown equiv mode {value!r}; expected "
                f"{', '.join(repr(m.value) for m in cls)}"
            ) from exc


def _has_sympy_obj(parsed: ParsedAnswer) -> bool:
    return any(isinstance(x, (Basic, MatrixBase)) for x in parsed)


def _sympy_objs(parsed: ParsedAnswer) -> list[Basic | MatrixBase]:
    return [x for x in parsed if isinstance(x, (Basic, MatrixBase))]


def _is_bare_number(expr: Basic | MatrixBase) -> bool:
    """是否为整数/有理数/浮点等“光杆数字”（不含 pi、E、sqrt(2) 等）。"""
    if isinstance(expr, MatrixBase):
        return all(_is_bare_number(x) for x in expr)
    return isinstance(expr, (sp.Integer, sp.Rational, sp.Float))


def _is_brace_set_literal(text: str) -> bool:
    """``{...}`` 形式的集合字面量（允许元素间空白）。"""
    return bool(re.fullmatch(r"\{[^{}]*\}", text.strip()))


def _strip_math_fences(text: str) -> str:
    body = text.strip()
    for fence in ("$", "\\(", "\\)", "\\[", "\\]"):
        body = body.replace(fence, "")
    return body.strip()


def _body_alpha_for_checks(body: str) -> str:
    """去掉 LaTeX 命令后，用于判断原文是否还含有标识符字母。"""
    return re.sub(r"\\[A-Za-z]+", " ", body)


def _has_applied_math_func(expr: Basic | MatrixBase, name: str) -> bool:
    """表达式中是否已出现 sin(...) 这类函数应用（而非字母 s*i*n）。"""
    target = name.lower()
    fn = getattr(sp, target, None)
    if fn is not None:
        try:
            if expr.has(fn):
                return True
        except Exception:
            pass
    try:
        for node in sp.preorder_traversal(expr):
            if isinstance(node, sp.Function) and node.func.__name__.lower() == target:
                return True
    except Exception:
        pass
    return False


def _is_letter_split_func_garbage(source: str, expr: Basic | MatrixBase) -> bool:
    """拒绝把 ``2sin2x`` 解析成 ``4*i*n*s*x`` 这类字母拆分。"""
    if isinstance(expr, MatrixBase):
        return any(_is_letter_split_func_garbage(source, entry) for entry in expr)
    if not isinstance(expr, Basic):
        return False

    body = _strip_math_fences(source)
    # 去掉已有反斜杠命令，避免 \sin 再触发
    body_plain = re.sub(r"\\[A-Za-z]+", " ", body).lower()

    free_single = {
        sym.name.lower()
        for sym in expr.free_symbols
        if isinstance(sym, sp.Symbol) and len(sym.name) == 1 and sym.name.isalpha()
    }
    if not free_single:
        return False

    for func in _MATH_FUNCS:
        if func not in body_plain:
            continue
        if _has_applied_math_func(expr, func):
            continue
        letters = [c for c in func if c.isalpha()]
        if letters and all(c in free_single for c in letters):
            return True
    return False


def _parse_looks_complete(text: str, parsed: ParsedAnswer) -> bool:
    """拒绝明显截断或字母拆分的解析。"""
    objs = _sympy_objs(parsed)
    if not objs:
        return False
    body = _strip_math_fences(text)
    if not body:
        return True
    # ``{1, 3, 2}`` 被抽成单个数字 2 等：集合字面量必须得到 Set
    if _is_brace_set_literal(body):
        return any(isinstance(o, sp.Set) for o in objs)
    # 原文仍含标识符字母，结果却全是光杆整数/有理数 → 多半抽短了
    # 注意：不能用 is_number（2*pi 也为 True）
    alpha_body = _body_alpha_for_checks(body)
    if re.search(r"[a-zA-Z]", alpha_body) and all(_is_bare_number(o) for o in objs):
        return False
    # ``2sin2x`` → ``s*i*n*...``；``2pi`` → ``2*p*i``
    if any(_is_letter_split_func_garbage(body, o) for o in objs):
        return False
    if any(_is_letter_split_symbol_garbage(body, o) for o in objs):
        return False
    return True


def _is_letter_split_symbol_garbage(source: str, expr: Basic | MatrixBase) -> bool:
    """拒绝把 ``2pi`` 解析成 ``2*p*i``。"""
    if isinstance(expr, MatrixBase):
        return any(_is_letter_split_symbol_garbage(source, entry) for entry in expr)
    if not isinstance(expr, Basic):
        return False

    body_plain = _body_alpha_for_checks(_strip_math_fences(source)).lower()
    free_single = {
        sym.name.lower()
        for sym in expr.free_symbols
        if isinstance(sym, sp.Symbol) and len(sym.name) == 1 and sym.name.isalpha()
    }
    if not free_single:
        return False

    for name, _latex in _MATH_SYMBOLS:
        if name not in body_plain:
            continue
        # 已正确成为 sympy 的 pi / 对应符号则放行
        if name == "pi" and expr.has(sp.pi):
            continue
        if name in ("infty", "infinity") and (expr.has(sp.oo) or expr.has(sp.zoo)):
            continue
        letters = [c for c in name if c.isalpha()]
        if letters and all(c in free_single for c in letters):
            return True
    return False


def _normalize_name_set(names: Sequence[str] | None) -> frozenset[str]:
    if not names:
        return frozenset()
    return frozenset(str(n).strip() for n in names if str(n).strip())


def _make_symbol(name: str, imag_variables: frozenset[str] = frozenset()) -> sp.Symbol:
    """按名称构造符号。

    默认 ``real=True``；名称在 ``imag_variables`` 中则不设实数假设（可取复数）。
    """
    if name in imag_variables:
        return sp.Symbol(name)
    return sp.Symbol(name, real=True)


def _canonicalize_sympy(
    expr: Basic | MatrixBase,
    imag_variables: frozenset[str] = frozenset(),
) -> Basic | MatrixBase:
    """统一自由符号假设，避免 latex2sympy 与 parse_expr 符号不等价。

    默认全部 ``real=True``；``imag_variables`` 中的名称保持一般（复数）符号。
    """
    if isinstance(expr, MatrixBase):
        return expr.applyfunc(lambda e: _canonicalize_sympy(e, imag_variables))
    if not isinstance(expr, Basic):
        return expr
    if not expr.free_symbols:
        return expr
    reps = {
        sym: _make_symbol(sym.name, imag_variables)
        for sym in expr.free_symbols
        if isinstance(sym, sp.Symbol)
    }
    if not reps:
        return expr
    try:
        return expr.xreplace(reps)
    except Exception:
        return expr


def _canonicalize_parsed(
    parsed: ParsedAnswer,
    imag_variables: frozenset[str] = frozenset(),
) -> ParsedAnswer:
    out: ParsedAnswer = []
    for item in parsed:
        if isinstance(item, (Basic, MatrixBase)):
            out.append(_canonicalize_sympy(item, imag_variables))
        else:
            out.append(item)
    return out


def _as_parsed(
    value: str | ParsedAnswer | Basic | MatrixBase,
    *,
    imag_variables: frozenset[str] = frozenset(),
    timeout: int | float = _DEFAULT_PARSE_TIMEOUT,
) -> ParsedAnswer:
    if isinstance(value, str):
        return parse_answer(value, timeout=timeout, imag_variables=imag_variables)
    if isinstance(value, (Basic, MatrixBase)):
        return _canonicalize_parsed([value], imag_variables)
    if isinstance(value, list):
        return _canonicalize_parsed(value, imag_variables)
    raise TypeError(
        f"expected str, ParsedAnswer, or sympy expression, got {type(value).__name__}"
    )


def _has_math_fence(text: str) -> bool:
    return (
        "$" in text
        or "\\(" in text
        or "\\[" in text
        or text.lstrip().startswith("\\boxed")
    )


def _looks_like_sympy_plain(text: str) -> bool:
    """Python/SymPy 风格：含 ** 或 2sin( / sin( 等函数调用。"""
    if "**" in text:
        return True
    return bool(_MATH_FUNC_CALL_RE.search(text))


def _latexify_plain_math(text: str) -> str:
    """把 ``2sin2x``、``2sinx`` 等写成 latex2sympy 更易吃的形式。

    - ``sin`` → ``\\sin``（支持紧贴数字：``2sin2x``）
    - ``sinx`` → ``\\sin x``
    - ``pi`` → ``\\pi``
    - ``**`` → ``^``
    """
    s = text.strip()
    if not s or "\\" in s:
        return s

    s = s.replace("**", "^")

    def func_token(match: re.Match[str]) -> str:
        return "\\" + match.group(1).lower()

    def func_glued(match: re.Match[str]) -> str:
        return "\\" + match.group(1).lower() + " "

    # 先处理后接括号/数字/符号的函数名，再处理 sinx 粘连
    s = _MATH_FUNC_TOKEN_RE.sub(func_token, s)
    s = _MATH_FUNC_GLUED_RE.sub(func_glued, s)

    for name, latex in _MATH_SYMBOLS:
        s = re.sub(
            rf"(?<![A-Za-z\\]){re.escape(name)}(?![A-Za-z])",
            lambda m, rep=latex: rep,
            s,
            flags=re.IGNORECASE,
        )
    return s


def _latex_wrap_candidates(text: str) -> list[str]:
    """为无数学定界符的输入生成 $...$ 包装候选。"""
    raw = text.strip()
    if not raw or _has_math_fence(raw):
        return []

    out: list[str] = []

    def add(s: str) -> None:
        if s and s not in out:
            out.append(s)

    latexified = _latexify_plain_math(raw)
    latexish = raw.replace("**", "^")

    # 花括号集合优先走 LaTeX 集合语法
    if re.fullmatch(r"\{[^{}]*\}", raw):
        inner = raw[1:-1]
        inner_tex = (
            _latexify_plain_math(inner)
            if _latexify_plain_math(inner) != inner
            else inner
        )
        add(f"$\\{{{inner_tex}\\}}$")
        if inner_tex != inner:
            add(f"$\\{{{inner}\\}}$")

    # 函数名规范化后的包装（2sin2x → $2\sin2x$）
    if latexified != raw:
        add(f"${latexified}$")

    add(f"${latexish}$")
    if latexish != raw:
        add(f"${raw}$")
    if latexified not in (raw, latexish):
        add(latexified)
    return out


def _parse_with_math_verify(
    text: str, *, parsing_timeout: int | None
) -> ParsedAnswer:
    """调用 Math-Verify ``parse``；非主线程且需要超时时走子进程。"""
    seconds = _coerce_timeout_seconds(parsing_timeout)
    if seconds is None:
        # 不限制：直接禁用 Math-Verify 内部 timeout（会打一次 warning，属预期）
        return mv_parse(
            text,
            parsing_timeout=0,
            fallback_mode="first_match",
            extraction_mode="any_match",
            raise_on_error=False,
        )
    if _signal_timeout_supported():
        return mv_parse(
            text,
            parsing_timeout=seconds,
            fallback_mode="first_match",
            extraction_mode="any_match",
            raise_on_error=False,
        )
    return _run_in_process(_mv_parse_job, seconds, text, seconds)


def _verify_with_math_verify(
    gold: ParsedAnswer,
    pred: ParsedAnswer,
    *,
    float_rounding: int,
    numeric_precision: int,
    strict: bool,
    timeout_seconds: int | None,
) -> bool:
    """调用 Math-Verify ``verify``；非主线程且需要超时时走子进程。"""
    seconds = _coerce_timeout_seconds(timeout_seconds)
    if seconds is None:
        return bool(
            mv_verify(
                gold,
                pred,
                float_rounding=float_rounding,
                numeric_precision=numeric_precision,
                strict=strict,
                timeout_seconds=None,
                raise_on_error=False,
            )
        )
    if _signal_timeout_supported():
        return bool(
            mv_verify(
                gold,
                pred,
                float_rounding=float_rounding,
                numeric_precision=numeric_precision,
                strict=strict,
                timeout_seconds=seconds,
                raise_on_error=False,
            )
        )
    return bool(
        _run_in_process(
            _mv_verify_job,
            seconds,
            gold,
            pred,
            float_rounding,
            numeric_precision,
            strict,
            seconds,
        )
    )


def _coerce_sympy_value(expr: object) -> Basic | MatrixBase | None:
    """将 parse_expr 结果收成 SymPy 对象（含 Python ``set`` → FiniteSet）。"""
    if isinstance(expr, (Basic, MatrixBase)):
        return expr
    if isinstance(expr, (set, frozenset)):
        try:
            elems: list[Basic | MatrixBase] = []
            for item in expr:
                coerced = _coerce_sympy_value(item)
                elems.append(coerced if coerced is not None else sp.sympify(item))
            return sp.FiniteSet(*elems)
        except Exception:
            try:
                return sp.FiniteSet(*expr)
            except Exception:
                return None
    return None


def _parse_with_sympy(
    text: str,
    *,
    imag_variables: frozenset[str] = frozenset(),
) -> ParsedAnswer:
    """纯表达式回退（sin(x)**2、x**2/2、``{1, sqrt(3), 2}`` 等）。"""
    cleaned = text.strip()
    if not cleaned or _has_math_fence(cleaned):
        return []
    local_dict = (
        {name: _make_symbol(name, imag_variables) for name in imag_variables}
        if imag_variables
        else None
    )
    try:
        expr = parse_expr(
            cleaned,
            transformations=_SYMPY_TRANSFORMATIONS,
            evaluate=True,
            local_dict=local_dict,
        )
    except Exception:
        return []
    coerced = _coerce_sympy_value(expr)
    if coerced is None:
        return []
    # parse_expr('2sin2x') → 4*i*n*s*x，须丢弃
    if _is_letter_split_func_garbage(cleaned, coerced):
        return []
    return _canonicalize_parsed([coerced, cleaned], imag_variables)


def _try_math_verify(
    text: str,
    *,
    parsing_timeout: int | None,
    source_text: str | None = None,
    imag_variables: frozenset[str] = frozenset(),
) -> ParsedAnswer | None:
    """成功且完整地解析出 SymPy 对象时返回结果，否则 None。"""
    try:
        parsed = _parse_with_math_verify(text, parsing_timeout=parsing_timeout)
    except TimeoutException:
        return None
    except Exception:
        return None
    probe = source_text if source_text is not None else text
    if _has_sympy_obj(parsed) and _parse_looks_complete(probe, parsed):
        return _canonicalize_parsed(parsed, imag_variables)
    return None


def parse_answer(
    text: str,
    *,
    timeout: int | float = _DEFAULT_PARSE_TIMEOUT,
    imag_variables: Sequence[str] | frozenset[str] | None = None,
) -> ParsedAnswer:
    """将答案字符串解析为 Math-Verify 形式的列表（SymPy 对象与/或原文回退串）。

    解析顺序：
    1. Python/SymPy 风格纯文本（含 ``**`` 或 ``2sin(`` 等）优先 ``parse_expr``；
    2. 纯文本 LaTeX 规范化（``2sin2x`` → ``$2\\sin2x$``）及集合 ``{...}`` 包装；
    3. Math-Verify ``parse``（原文）；
    4. 其余 ``$...$`` 包装候选；
    5. 再试 ``parse_expr``。

    Parameters
    ----------
    imag_variables:
        不视为实数的变量名（如 ``["z"]``）。默认**全部**自由符号
        ``real=True``；列入此项的符号不设实数假设（可取复数）。

    无法解析时返回空列表。超时返回空列表（Math-Verify 默认吞掉超时）。
    """
    if text is None:
        return []
    if not isinstance(text, str):
        text = str(text)

    plain = text.strip()
    if not plain:
        return []

    imag_names = (
        frozenset(imag_variables)
        if isinstance(imag_variables, frozenset)
        else _normalize_name_set(imag_variables)
    )
    parsing_timeout = _coerce_timeout_seconds(timeout)
    fenced = _has_math_fence(plain)
    sympy_plain = not fenced and _looks_like_sympy_plain(plain)

    # SymPy 风格纯文本优先 parse_expr，避免 Math-Verify 只抽到前导数字
    if sympy_plain:
        fallback = _parse_with_sympy(plain, imag_variables=imag_names)
        if _has_sympy_obj(fallback) and _parse_looks_complete(plain, fallback):
            return fallback

    # 无定界符：先做函数名 LaTeX 化 / 集合包装（2sin2x、{1, sqrt(3), 2}）
    if not fenced:
        for candidate in _latex_wrap_candidates(plain):
            parsed = _try_math_verify(
                candidate,
                parsing_timeout=parsing_timeout,
                source_text=plain,
                imag_variables=imag_names,
            )
            if parsed is not None:
                return parsed

    parsed = _try_math_verify(
        plain,
        parsing_timeout=parsing_timeout,
        source_text=plain,
        imag_variables=imag_names,
    )
    if parsed is not None:
        return parsed

    if not fenced:
        fallback = _parse_with_sympy(plain, imag_variables=imag_names)
        if _has_sympy_obj(fallback) and _parse_looks_complete(plain, fallback):
            return fallback

    # 字符串回退：仍要求解析完整
    try:
        weak = _parse_with_math_verify(plain, parsing_timeout=parsing_timeout)
    except Exception:
        weak = []
    if weak and _has_sympy_obj(weak) and _parse_looks_complete(plain, weak):
        return _canonicalize_parsed(weak, imag_names)
    if weak and not _has_sympy_obj(weak):
        return weak
    return []


def _is_integration_const_symbol(sym: sp.Symbol) -> bool:
    return bool(_INTEGRATION_CONST_RE.fullmatch(sym.name))


def _strip_integration_constants(expr: Basic | MatrixBase) -> Basic | MatrixBase:
    """去掉加性积分常数项（C、C1、…），不改动 C*x 等非纯常数项。"""
    if isinstance(expr, MatrixBase):
        return expr.applyfunc(_strip_integration_constants)
    if not isinstance(expr, Basic):
        return expr
    if isinstance(expr, sp.Symbol) and _is_integration_const_symbol(expr):
        return sp.Integer(0)
    if expr.is_Add:
        kept = [
            term
            for term in expr.args
            if not (isinstance(term, sp.Symbol) and _is_integration_const_symbol(term))
        ]
        if not kept:
            return sp.Integer(0)
        return sp.Add(*kept)
    return expr


def _resolve_variables(
    left: Basic | MatrixBase,
    right: Basic | MatrixBase,
    variables: Sequence[str] | None,
    imag_variables: frozenset[str] = frozenset(),
) -> list[sp.Symbol]:
    if variables is not None:
        names = [str(v).strip() for v in variables if str(v).strip()]
        return [_make_symbol(name, imag_variables) for name in names]

    free: set[sp.Symbol] = set()
    for expr in (left, right):
        if isinstance(expr, MatrixBase):
            for entry in expr:
                if isinstance(entry, Basic):
                    free |= entry.free_symbols
        elif isinstance(expr, Basic):
            free |= expr.free_symbols
    # 已 canonicalize 过的符号保留原对象；仅按名排序
    return sorted(
        (s for s in free if not _is_integration_const_symbol(s)),
        key=lambda s: s.name,
    )


def _is_zero_expr(expr: Basic) -> bool:
    try:
        simplified = sp.simplify(expr)
    except Exception:
        simplified = expr
    if simplified == 0:
        return True
    try:
        return bool(simplified.equals(0))
    except Exception:
        return False


def _antiderivative_pair_eq(
    gold: Basic | MatrixBase,
    pred: Basic | MatrixBase,
    variables: Sequence[str] | None,
    imag_variables: frozenset[str] = frozenset(),
) -> bool:
    gold = _strip_integration_constants(gold)
    pred = _strip_integration_constants(pred)

    if isinstance(gold, MatrixBase) or isinstance(pred, MatrixBase):
        if not (
            isinstance(gold, MatrixBase)
            and isinstance(pred, MatrixBase)
            and gold.shape == pred.shape
        ):
            return False
        return all(
            _antiderivative_pair_eq(g, p, variables, imag_variables)
            for g, p in zip(gold, pred, strict=True)
        )

    if not isinstance(gold, Basic) or not isinstance(pred, Basic):
        return False

    vars_ = _resolve_variables(gold, pred, variables, imag_variables)
    if not vars_:
        # 双方在剥离 C 后均为“常数”表达式：退回精确差为 0
        try:
            return _is_zero_expr(sp.simplify(gold - pred))
        except Exception:
            return False

    try:
        for var in vars_:
            if not _is_zero_expr(sp.diff(gold, var) - sp.diff(pred, var)):
                return False
        return True
    except Exception:
        return False


def _antiderivative_eq(
    gold: ParsedAnswer,
    pred: ParsedAnswer,
    variables: Sequence[str] | None,
    imag_variables: frozenset[str] = frozenset(),
) -> bool:
    gold_objs = _sympy_objs(gold)
    pred_objs = _sympy_objs(pred)
    if not gold_objs or not pred_objs:
        return False
    for g in gold_objs:
        for p in pred_objs:
            if _antiderivative_pair_eq(g, p, variables, imag_variables):
                return True
    return False


def is_equivalent(
    gold: str | ParsedAnswer | Basic | MatrixBase,
    pred: str | ParsedAnswer | Basic | MatrixBase,
    *,
    mode: EquivMode | str = EquivMode.EXACT,
    variables: Sequence[str] | None = None,
    imag_variables: Sequence[str] | frozenset[str] | None = None,
    float_rounding: int = 6,
    numeric_precision: int = 15,
    strict: bool = True,
    timeout: int | float | None = _DEFAULT_VERIFY_TIMEOUT,
) -> bool:
    """判断标准答案与用户答案是否在给定模式下等价。

    Parameters
    ----------
    gold, pred:
        字符串、已解析的 ``ParsedAnswer``，或单个 SymPy 对象。
        字符串会经 :func:`parse_answer` 解析。
        **gold 为标准答案，pred 为用户答案**（Math-Verify 的 verify 不对称）。
    mode:
        ``exact``：Math-Verify 通用等价（数、式、集合、矩阵等）。
        ``antiderivative``：原函数族等价（对 ``variables`` 求导后相同）。
    variables:
        仅 ``antiderivative`` 使用：积分变量名列表。
        为 ``None`` 时，使用双方自由符号中非积分常数名的符号。
    imag_variables:
        不视为实数的变量名列表（如 ``["z"]``）。默认全部符号 ``real=True``；
        列入此项的符号可取复数。
    timeout:
        传给 Math-Verify ``verify`` 的秒数；``None`` 表示不限制。
        解析阶段单独使用同一数值（至少 1 秒）。

    Returns
    -------
    bool
        等价为 True；解析失败、超时或不等价为 False。
    """
    mode = EquivMode.coerce(mode)
    imag_names = (
        frozenset(imag_variables)
        if isinstance(imag_variables, frozenset)
        else _normalize_name_set(imag_variables)
    )

    parse_timeout = (
        _DEFAULT_PARSE_TIMEOUT if timeout is None else timeout
    )
    try:
        gold_parsed = (
            parse_answer(gold, timeout=parse_timeout, imag_variables=imag_names)
            if isinstance(gold, str)
            else _as_parsed(gold, imag_variables=imag_names, timeout=parse_timeout)
        )
        pred_parsed = (
            parse_answer(pred, timeout=parse_timeout, imag_variables=imag_names)
            if isinstance(pred, str)
            else _as_parsed(pred, imag_variables=imag_names, timeout=parse_timeout)
        )
    except TimeoutException:
        return False
    except Exception:
        return False

    gold_parsed = _canonicalize_parsed(gold_parsed, imag_names)
    pred_parsed = _canonicalize_parsed(pred_parsed, imag_names)

    if not gold_parsed or not pred_parsed:
        return False

    if mode is EquivMode.ANTIDERIVATIVE:
        try:
            return _antiderivative_eq(
                gold_parsed, pred_parsed, variables, imag_names
            )
        except TimeoutException:
            return False
        except Exception:
            return False

    try:
        return _verify_with_math_verify(
            gold_parsed,
            pred_parsed,
            float_rounding=float_rounding,
            numeric_precision=numeric_precision,
            strict=strict,
            timeout_seconds=timeout,
        )
    except TimeoutException:
        return False
    except Exception:
        return False
