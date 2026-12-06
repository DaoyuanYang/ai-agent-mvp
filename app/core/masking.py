"""Deterministic customer-name masking.

Real customer names stay on the server. Everything that leaves the process --
API payloads, SSE frames, LLM prompts, report drafts, audit notifications and
structured logs -- is rewritten to a realistic synthetic company name such as
``星海科技有限公司``. The underlying customer rows and numbers are untouched.

Names are derived from the caller's visible customer set: visible names are
sorted first, then every remaining customer, so a member's own customers are
stable within their session while references to customers outside their scope
are still masked. The mapping is computed in memory and never serialised to a
client, prompt or log line.

The module deliberately has no database dependency: callers build a masker
from a name list (see :mod:`app.services.masking`) and pass it down.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.core.fake_names import iter_fake_names

# Hard cap for recursion inside log/JSON values. Payloads are shallow; this
# only protects the logging processor from pathological objects.
_MAX_DEPTH = 12


@dataclass
class NameMasker:
    """Bidirectional real-name/fake-name mapping plus text replacement helpers."""

    real_to_alias: dict[str, str]
    alias_to_real: dict[str, str]
    variant_to_alias: dict[str, str]
    variants: tuple[str, ...]
    max_name_length: int
    _name_pattern: re.Pattern[str] | None = field(default=None, init=False, repr=False)
    _alias_pattern: re.Pattern[str] | None = field(default=None, init=False, repr=False)
    _prefixes: frozenset[str] = field(default_factory=frozenset, init=False, repr=False)

    def __post_init__(self) -> None:
        ordered_variants = tuple(
            sorted({name for name in self.variants if name}, key=lambda n: (-len(n), n))
        )
        self.variants = ordered_variants
        self.max_name_length = max((len(name) for name in ordered_variants), default=0)
        if ordered_variants:
            self._name_pattern = re.compile("|".join(re.escape(name) for name in ordered_variants))
        aliases = tuple(sorted(self.alias_to_real, key=lambda a: (-len(a), a)))
        if aliases:
            self._alias_pattern = re.compile("|".join(re.escape(alias) for alias in aliases))
        prefixes: set[str] = set()
        for name in ordered_variants:
            for size in range(1, len(name)):
                prefixes.add(name[:size])
        self._prefixes = frozenset(prefixes)

    # -- construction -----------------------------------------------------

    @classmethod
    def from_groups(
        cls,
        groups: Mapping[str, Sequence[str]],
        visible: Iterable[str] | None = None,
    ) -> NameMasker:
        """Build a masker from canonical names and their textual variants.

        ``groups`` maps a canonical customer name to extra spellings (aliases)
        that should also be masked. When ``visible`` is provided, those names
        receive the first synthetic names so a member's own customers are
        consistent with their dashboard.
        """

        canonical = sorted(name for name in groups if name)
        if visible is not None:
            visible_set = set(visible) & set(canonical)
            canonical = sorted(visible_set) + [name for name in canonical if name not in visible_set]

        real_variants: list[str] = []
        for name in canonical:
            real_variants.append(name)
            real_variants.extend(variant for variant in (groups.get(name) or ()) if variant)
        real_variants = list(dict.fromkeys(real_variants))
        real_pattern = (
            re.compile("|".join(re.escape(name) for name in real_variants))
            if real_variants
            else None
        )

        # Pick synthetic names that cannot contain a known real name. This
        # keeps the later text-masking pass from rewriting part of a fake name.
        fake_names: list[str] = []
        for candidate in iter_fake_names():
            if real_pattern is not None and real_pattern.search(candidate):
                continue
            fake_names.append(candidate)
            if len(fake_names) == len(canonical):
                break
        while len(fake_names) < len(canonical):
            fake_names.append(f"示例企业{len(fake_names) + 1:04d}有限公司")

        real_to_alias: dict[str, str] = {}
        alias_to_real: dict[str, str] = {}
        variant_to_alias: dict[str, str] = {}
        variants: list[str] = []
        for index, name in enumerate(canonical):
            alias = fake_names[index]
            real_to_alias[name] = alias
            alias_to_real[alias] = name
            variant_to_alias[name] = alias
            variants.append(name)
            for variant in groups.get(name) or ():
                if variant:
                    variant_to_alias.setdefault(variant, alias)
                    variants.append(variant)
        return cls(
            real_to_alias=real_to_alias,
            alias_to_real=alias_to_real,
            variant_to_alias=variant_to_alias,
            variants=tuple(dict.fromkeys(variants)),
            max_name_length=0,
        )

    @classmethod
    def from_names(cls, names: Iterable[str], visible: Iterable[str] | None = None) -> NameMasker:
        return cls.from_groups({name: () for name in names if name}, visible)

    # -- lookup -----------------------------------------------------------

    def alias(self, name: str) -> str | None:
        return self.real_to_alias.get(name)

    def resolve(self, name: str) -> str | None:
        """Resolve an incoming API identifier (alias or real name) to a real name."""

        if name in self.real_to_alias:
            return name
        return self.alias_to_real.get(name)

    def unmask_exact(self, name: str) -> str:
        return self.alias_to_real.get(name, name)

    # -- text -------------------------------------------------------------

    def mask_text(self, text: str | None) -> str | None:
        if not text or self._name_pattern is None:
            return text
        return self._name_pattern.sub(lambda match: self.variant_to_alias[match.group(0)], text)

    def unmask_text(self, text: str | None) -> str | None:
        """Replace aliases in user input with real names for server-side routing."""

        if not text or self._alias_pattern is None:
            return text
        return self._alias_pattern.sub(lambda match: self.alias_to_real[match.group(0)], text)

    def mask_value(self, value: Any, *, _depth: int = 0) -> Any:
        """Recursively mask every string value in a JSON-like payload."""

        if _depth > _MAX_DEPTH:
            return value
        if isinstance(value, str):
            return self.mask_text(value)
        if isinstance(value, Mapping):
            return {key: self.mask_value(item, _depth=_depth + 1) for key, item in value.items()}
        if isinstance(value, (list, tuple, set)):
            return [self.mask_value(item, _depth=_depth + 1) for item in value]
        return value


class StreamingMasker:
    """Mask a token stream without leaking a name split across chunks."""

    def __init__(self, masker: NameMasker) -> None:
        self._masker = masker
        self._buffer = ""

    def feed(self, text: str | None) -> str:
        if not text:
            return ""
        data = self._buffer + text
        if self._masker.max_name_length <= 1:
            self._buffer = ""
            return self._masker.mask_text(data) or ""

        # Hold back only the longest suffix that could still become a name.
        hold = 0
        max_check = min(len(data), self._masker.max_name_length - 1)
        for size in range(max_check, 0, -1):
            if data[-size:] in self._masker._prefixes:
                hold = size
                break
        if hold:
            self._buffer = data[-hold:]
            data = data[:-hold]
        else:
            self._buffer = ""
        return self._masker.mask_text(data) or ""

    def flush(self) -> str:
        data, self._buffer = self._buffer, ""
        return self._masker.mask_text(data) or ""


# --------------------------------------------------------------------------
# Process-wide masker used by the structured logging processor.
# --------------------------------------------------------------------------

_global_masker: NameMasker | None = None


def set_global_masker(masker: NameMasker | None) -> None:
    global _global_masker
    _global_masker = masker


def get_global_masker() -> NameMasker | None:
    return _global_masker


def mask_log_value(value: Any, *, _depth: int = 0) -> Any:
    masker = _global_masker
    if masker is None or _depth > _MAX_DEPTH:
        return value
    if isinstance(value, str):
        return masker.mask_text(value)
    if isinstance(value, Mapping):
        return {key: mask_log_value(item, _depth=_depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [mask_log_value(item, _depth=_depth + 1) for item in value]
    return value


def mask_log_event(logger: Any, method_name: str, event_dict: dict) -> dict:
    """structlog processor: mask customer names in every log field value."""

    if _global_masker is None:
        return event_dict
    try:
        return {key: mask_log_value(value) for key, value in event_dict.items()}
    except Exception:  # noqa: BLE001 - logging must never raise
        return event_dict
