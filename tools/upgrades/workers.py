"""Worker-side settings of the Upgrades engine, installed in every pool worker through the shared
pool's initializer (`init_shared`, `init_image_worker`). Imported in the workers, so it imports
little. The plan adapter changes only a projected account's point grants.

Each is opt-in by environment, which the engine sets before the pool starts its workers:

- `HB_UPGRADES_PROJECTED=1`: the planner reads the simulated grants of a projected level.
- `HB_GC_EVERY=K`: of the full collections `parallel_refine._activate` runs when it drops a
  context (each after `gc.unfreeze`), only every K-th runs; the garbage of at most K dropped
  contexts waits for it.
- `HB_PLAN_STORE_SPLIT=1`: a context's `plan_store` may be `"SHARED|PRIVATE|chr-XXXXX"`: plans of
  that holomem go to PRIVATE (the changed card's own), every other plan to SHARED (one store for
  every variant with the same nominal planning context). Without the `|` form the store is the
  stock `PlanStore`.
- `HB_INTERN_IDENTITY=1`: the account-input interning takes a field that is the same object as a
  resident's without pickling both (the pickles of one object are equal, so the match is the
  same one).
"""

from __future__ import annotations

import os
from typing import Any

GC_EVERY = "HB_GC_EVERY"
PLAN_STORE_SPLIT = "HB_PLAN_STORE_SPLIT"
INTERN_IDENTITY = "HB_INTERN_IDENTITY"


def _split_store(pr: Any) -> None:
    base = pr.PlanStore

    class SplitStore:
        """Plans of one holomem in a private folder, the rest in a shared one."""

        def __init__(self, folder: str) -> None:
            self.chr: str | None = None
            if "|" in folder:
                shared, private, chr_id = folder.split("|")
                self.shared, self.private, self.chr = base(shared), base(private), chr_id
            else:
                self.shared = self.private = base(folder)

        def _for(self, key: tuple) -> Any:
            return self.private if (self.chr is not None and key and key[0] == self.chr) else self.shared

        def get(self, key: tuple) -> Any:
            return self._for(key).get(key)

        def put(self, key: tuple, plan: Any) -> None:
            self._for(key).put(key, plan)

    pr.PlanStore = SplitStore


class _Gc:
    """`parallel_refine`'s view of the `gc` module: the full collection every K-th call."""

    def __init__(self, every: int) -> None:
        import gc  # noqa: PLC0415

        self.gc, self.every, self.calls = gc, max(1, every), 0

    def freeze(self) -> None:
        self.gc.freeze()

    def unfreeze(self) -> None:
        self.gc.unfreeze()

    def collect(self, *a: Any) -> int:
        self.calls += 1
        if self.calls % self.every:
            return 0
        return self.gc.collect(*a)


def _intern_by_identity(pr: Any) -> None:
    original_intern = pr._intern_account_inputs

    def intern(ctx: Any, residents: Any) -> Any:
        """The stock interning, with a resident whose field IS the same object taken without
        pickling both."""
        if not residents:
            return ctx
        import dataclasses  # noqa: PLC0415

        same = {}
        rest = []
        for field in pr._ACCOUNT_FIELDS:
            value = getattr(ctx, field)
            hit = next((getattr(p, field) for p in residents if getattr(p, field) is value), None)
            if hit is not None:
                same[field] = hit
            else:
                rest.append(field)
        if not rest:
            return ctx
        saved = pr._ACCOUNT_FIELDS
        try:
            pr._ACCOUNT_FIELDS = tuple(rest)
            return original_intern(dataclasses.replace(ctx, **same), residents)
        finally:
            pr._ACCOUNT_FIELDS = saved

    pr._intern_account_inputs = intern


class ProjectedLevel(str):
    """The solver's current-level option with the grants of this simulated account."""

    grants: dict[str, int]


def install_budgets() -> None:
    """Let the private planner consume projected grants, including in its worker processes."""
    import board_plan_solver as solver  # noqa: PLC0415

    original = solver._set_budgets
    if getattr(original, "projected", False):
        return

    def budgets(plan: Any, char_level: str, *args: Any, **kwargs: Any) -> None:
        original(plan, char_level, *args, **kwargs)
        if isinstance(char_level, ProjectedLevel):
            plan.points.update(char_level.grants)

    budgets.projected = True  # type: ignore[attr-defined]
    solver._set_budgets = budgets


def install() -> None:
    """Apply the settings the environment asks for to this process's `parallel_refine`."""
    from hbuilder.solver import parallel_refine as pr  # noqa: PLC0415

    if os.environ.get("HB_UPGRADES_PROJECTED") == "1":
        install_budgets()
    every = int(os.environ.get(GC_EVERY) or 1)
    if every > 1:
        pr.gc = _Gc(every)  # type: ignore[assignment]
    if os.environ.get(PLAN_STORE_SPLIT) == "1":
        _split_store(pr)
    if os.environ.get(INTERN_IDENTITY) == "1":
        _intern_by_identity(pr)


def init_shared(stop: Any) -> None:
    """`parallel_refine._init_shared` with the settings installed first."""
    install()
    from hbuilder.solver import parallel_refine as pr  # noqa: PLC0415

    pr._init_shared(stop)


def init_image_worker(stop: Any, folder: str) -> None:
    """`parallel_refine._init_image_worker` (the shared board image on) with the settings first."""
    install()
    from hbuilder.solver import parallel_refine as pr  # noqa: PLC0415

    pr._init_image_worker(stop, folder)
