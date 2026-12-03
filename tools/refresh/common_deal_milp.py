"""The exact optimum of a common deal's linear value, by MILP (HiGHS): the reference
`hbuilder.domain.common_deal.solve` is checked against.

    max  sum plain[i][j] z[i][j] + sum_k share_k * unit * t_k
    s.t. sum_j z[i][j] <= 1                  (a socket holds one card)
         sum_i z[i][j] <= capacity_j         (a group has that many cards)
         t_k <= room_k, t_k <= sum lift_k[i][j] z[i][j]   (each context's capped yellows)
         z binary, t >= 0

The same model `solve` relaxes; this one is solved, not relaxed. Only the deal's linear value:
the exact score of a deal is the scorer's. Imported on the recon side only (`highspy`)."""

from __future__ import annotations

from collections.abc import Mapping

from hbuilder.domain.common_deal import DealProblem, _payers


def solve_milp(problem: DealProblem, time_limit: float = 120.0) -> tuple[dict[int, int], float, bool]:
    """`(matching row -> group, its capped linear value, proved optimal)`."""
    import highspy  # noqa: PLC0415 — the recon side's solver

    by_key, _ = _payers(problem)
    rooms = problem.rooms()
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.setOptionValue("threads", 1)
    h.setOptionValue("time_limit", float(time_limit))
    h.setOptionValue("mip_rel_gap", 0.0)
    z: dict[tuple[int, int], object] = {}
    for i in range(len(problem.rows)):
        for j in range(len(problem.groups)):
            if problem.plain[i][j] > 0 or any(v > 0 for v in problem.lift[i][j].values()):
                z[(i, j)] = h.addBinary(obj=problem.plain[i][j])
    t = [
        h.addVariable(lb=0.0, ub=rooms[k], obj=ctx.share * problem.unit)
        for k, ctx in enumerate(problem.contexts)
    ]
    for i in range(len(problem.rows)):
        terms = [z[(i, j)] for j in range(len(problem.groups)) if (i, j) in z]
        if terms:
            h.addConstr(sum(terms[1:], 0 + terms[0]) <= 1)
    for j, group in enumerate(problem.groups):
        terms = [z[(i, j)] for i in range(len(problem.rows)) if (i, j) in z]
        if len(terms) > len(group[2]):
            h.addConstr(sum(terms[1:], 0 + terms[0]) <= len(group[2]))
    lifted: list[list[tuple[float, object]]] = [[] for _ in problem.contexts]
    for (i, j), var in z.items():
        chr_id = problem.rows[i][0]
        for scope, permil in problem.lift[i][j].items():
            for k in by_key.get((chr_id, scope), ()):
                lifted[k].append((permil, var))
    for k, terms in enumerate(lifted):
        expr = 0 + t[k]
        for permil, var in terms:
            expr = expr - permil * var
        h.addConstr(expr <= 0)
    h.changeObjectiveSense(highspy.ObjSense.kMaximize)
    h.run()
    status = h.getModelStatus()
    values = h.getSolution().col_value
    matched: dict[int, int] = {}
    for (i, j), var in z.items():
        if values[var.index] > 0.5:  # type: ignore[attr-defined]
            matched[i] = j
    from hbuilder.domain.common_deal import worth  # noqa: PLC0415

    return matched, worth(problem, matched), status == highspy.HighsModelStatus.kOptimal


def gap(problem: DealProblem, deal: Mapping[tuple[str, str], str]) -> float:
    """How far below the MILP optimum `deal`'s capped linear value is, as a fraction of it."""
    from hbuilder.domain.common_deal import worth  # noqa: PLC0415

    group_of = {card: j for j, g in enumerate(problem.groups) for card in g[2]}
    row_of = {r: i for i, r in enumerate(problem.rows)}
    mine = worth(problem, {row_of[k]: group_of[c] for k, c in deal.items()})
    _m, best, _ok = solve_milp(problem)
    return (best - mine) / best if best else 0.0
