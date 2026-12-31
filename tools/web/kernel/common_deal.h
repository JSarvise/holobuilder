/* One Connect deal for every chart a team is ranked on: `hbuilder.domain.common_deal`'s
 * `bisected` (the multipliers' bisection, `improve` and `worth`). Included by connect.c, whose
 * `hd_py_sum` the sums here are taken with and whose jointmatch.c matches the cards.
 *
 * The Python keeps its running values in dicts, and a float sum depends on the order it is taken
 * in: a cell's scopes come in the order of its dict, a cell's contexts are kept in the order they
 * are first touched, and the rows of the polished deal in the order they were last put in
 * (`stamp`), which is that of the dict there.
 */
#define CD_SCOPES 3
#define CD_ROOM_EPS 1e-9     /* `ROOM_EPS` */
#define CD_IMPROVE_EPS 1e-9  /* `IMPROVE_EPS` */
#define CD_IMPROVE_PASSES 4  /* `IMPROVE_PASSES` */

typedef struct {
    int n, m, K;               /* sockets, card groups, contexts */
    const int32_t *caps;       /* m: the cards of each group */
    const double *plain;       /* n x m */
    const uint8_t *kept;       /* n: whether the account has a card in the socket */
    int32_t *cell;             /* n x m: the cell's place among those that lift a yellow, or -1 */
    int32_t *pay_at, *pay;     /* the contexts that pay each (board, scope), ascending */
    int32_t *up_at, *up_key;   /* a cell's yellows: the (board, scope), in the dict's order... */
    const double *up_permil;   /* ...and their permil */
    int32_t *lift_at, *lift_k; /* `lift_of` a cell: its contexts in the order first touched... */
    double *lift_v;            /* ...and what it lifts each by */
    double *room, *worth_of;   /* K: the room under the cap, `share * unit` */
    double *most;              /* n x m: the most a card adds there */
    double *terms;             /* a sum's terms */
    /* the deal being polished */
    int32_t *cur;              /* n: the socket's group, -1 for none */
    int64_t *stamp, clock;     /* n: when the socket was last given its card */
    int32_t *used;             /* m */
    double *lifts;             /* K */
    double *moved;             /* K: a move's change, over the contexts it touches */
    uint8_t *touched;          /* K */
    int32_t *touch;            /* K: those contexts in the order first touched */
} Deal;

static double cd_min(double a, double b) { return b < a ? b : a; } /* Python's `min(a, b)` */

/* `_lifts`: the rows in the order `rows` gives them */
static void cd_lifts(const Deal *d, const int32_t *rows, const int32_t *group, int count, double *out) {
    for (int k = 0; k < d->K; k++) out[k] = 0.0;
    for (int t = 0; t < count; t++) {
        int c = d->cell[(size_t)rows[t] * d->m + group[rows[t]]];
        if (c < 0) continue;
        for (int u = d->up_at[c]; u < d->up_at[c + 1]; u++)
            for (int p = d->pay_at[d->up_key[u]]; p < d->pay_at[d->up_key[u] + 1]; p++)
                out[d->pay[p]] += d->up_permil[u];
    }
}

/* the sum of a matching's plain values, the rows in the order given */
static double cd_plain(const Deal *d, const int32_t *rows, const int32_t *group, int count) {
    for (int t = 0; t < count; t++) d->terms[t] = d->plain[(size_t)rows[t] * d->m + group[rows[t]]];
    return hd_py_sum(d->terms, count);
}

/* the sockets holding a card in the order they were given it: the order of the Python's dict */
static int cd_order(const Deal *d, int32_t *rows) {
    int count = 0;
    for (int i = 0; i < d->n; i++) {
        if (d->cur[i] < 0) continue;
        int t = count++;
        while (t > 0 && d->stamp[rows[t - 1]] > d->stamp[i]) {
            rows[t] = rows[t - 1];
            t--;
        }
        rows[t] = i;
    }
    return count;
}

static double cd_worth(const Deal *d, const int32_t *rows, int count) {
    double total = cd_plain(d, rows, d->cur, count);
    cd_lifts(d, rows, d->cur, count, d->lifts);
    for (int k = 0; k < d->K; k++) total += d->worth_of[k] * cd_min(d->lifts[k], d->room[k]);
    return total;
}

static void cd_move(Deal *d, int i, int g, double sign, int *n_touch) {
    int c = g < 0 ? -1 : d->cell[(size_t)i * d->m + g];
    if (c < 0) return;
    for (int p = d->lift_at[c]; p < d->lift_at[c + 1]; p++) {
        int k = d->lift_k[p];
        if (!d->touched[k]) {
            d->touched[k] = 1;
            d->touch[(*n_touch)++] = k;
            d->moved[k] = 0.0;
        }
        d->moved[k] += sign * d->lift_v[p];
    }
}

static double cd_plain_at(const Deal *d, int i, int g) { return g < 0 ? 0.0 : d->plain[(size_t)i * d->m + g]; }

/* `delta`: the value change of socket `i` from group `a` to `b`, and of `r` from `b` to `a` (r < 0: none) */
static double cd_delta(Deal *d, int i, int a, int b, int r) {
    double sum = 0.0;
    int n_touch = 0;
    sum += cd_plain_at(d, i, b) - cd_plain_at(d, i, a);
    cd_move(d, i, b, 1.0, &n_touch);
    cd_move(d, i, a, -1.0, &n_touch);
    if (r >= 0) {
        sum += cd_plain_at(d, r, a) - cd_plain_at(d, r, b);
        cd_move(d, r, a, 1.0, &n_touch);
        cd_move(d, r, b, -1.0, &n_touch);
    }
    for (int t = 0; t < n_touch; t++) {
        int k = d->touch[t];
        double v = d->moved[k];
        d->touched[k] = 0;
        if (v != 0.0)
            sum += d->worth_of[k] * (cd_min(d->lifts[k] + v, d->room[k]) - cd_min(d->lifts[k], d->room[k]));
    }
    return sum;
}

/* `apply` of one change: socket `i` from the group it holds to `b` */
static void cd_apply(Deal *d, int i, int b) {
    int a = d->cur[i];
    int from = a < 0 ? -1 : d->cell[(size_t)i * d->m + a], to = b < 0 ? -1 : d->cell[(size_t)i * d->m + b];
    if (from >= 0)
        for (int p = d->lift_at[from]; p < d->lift_at[from + 1]; p++) d->lifts[d->lift_k[p]] -= d->lift_v[p];
    if (to >= 0)
        for (int p = d->lift_at[to]; p < d->lift_at[to + 1]; p++) d->lifts[d->lift_k[p]] += d->lift_v[p];
    if (a >= 0) d->used[a]--;
    if (b >= 0) {
        d->used[b]++;
        d->stamp[i] = d->clock++;
    }
    d->cur[i] = b;
}

static int cd_hopeless(double most_gained, double least_lost, double wanted) {
    return most_gained - least_lost <= wanted - 1e-6 * (1.0 + most_gained);
}

/* `improve` from the matching `start` (a group per socket): the deal left in `cur`, `stamp` */
static void cd_improve(Deal *d, const int32_t *start, int32_t *rows) {
    const int n = d->n, m = d->m;
    int count = 0;
    d->clock = 0;
    for (int j = 0; j < m; j++) d->used[j] = 0;
    for (int i = 0; i < n; i++) {
        d->cur[i] = start[i];
        if (start[i] < 0) continue;
        rows[count++] = i;
        d->used[start[i]]++;
        d->stamp[i] = d->clock++;
    }
    cd_lifts(d, rows, d->cur, count, d->lifts);
    for (int pass = 0; pass < CD_IMPROVE_PASSES; pass++) {
        int gained = 0;
        for (int i = 0; i < n; i++) {
            int a = d->cur[i], best = -2;
            double best_d = CD_IMPROVE_EPS, lost = cd_plain_at(d, i, a);
            for (int b = a >= 0 ? -1 : 0; b < m; b++) {
                if (b >= 0 && (b == a || d->used[b] >= d->caps[b])) continue;
                if (cd_hopeless(b < 0 ? 0.0 : d->most[(size_t)i * m + b], lost, best_d)) continue;
                double got = cd_delta(d, i, a, b, -1);
                if (got > best_d) {
                    best_d = got;
                    best = b;
                }
            }
            if (best != -2) {
                cd_apply(d, i, best);
                gained = 1;
            }
        }
        for (int i = 0; i < n; i++)
            for (int r = i + 1; r < n; r++) {
                int a = d->cur[i], b = d->cur[r];
                if (a == b) continue;
                double most = (b < 0 ? 0.0 : d->most[(size_t)i * m + b]) + (a < 0 ? 0.0 : d->most[(size_t)r * m + a]);
                double lost = cd_plain_at(d, i, a) + cd_plain_at(d, r, b);
                if (cd_hopeless(most, lost, CD_IMPROVE_EPS)) continue;
                if (cd_delta(d, i, a, b, r) > CD_IMPROVE_EPS) {
                    cd_apply(d, i, -1);
                    cd_apply(d, r, -1);
                    cd_apply(d, i, b);
                    cd_apply(d, r, a);
                    gained = 1;
                }
            }
        if (!gained) break;
    }
    for (int i = 0; i < n; i++)
        if (d->cur[i] >= 0 && !d->kept[i] && cd_delta(d, i, d->cur[i], -1, -1) >= -CD_IMPROVE_EPS) cd_apply(d, i, -1);
}

/* the arrays of one deal, one after another in one block */
typedef struct {
    char *at;
    size_t used;
} Block;

static void *cd_take(Block *b, size_t count, size_t size) {
    void *p = b->at ? b->at + b->used : NULL;
    b->used += (count * size + 15) & ~(size_t)15;
    return p;
}

/* `bisected`. The sockets are `n` rows (`row_own` the group of the card the account has there or
 * -1, `row_kept`), the card groups `m` columns of `caps` cards. The
 * yellows a card lifts are `n_up` entries by cell (`i * m + j`, ascending) and, in a cell, in the
 * order of its dict: `up_key` is `board * 3 + scope`. `pays`: a byte per context and key;
 * `base_key`/`base_permil`: the yellows bought; `cap` a song bonus's, `tie` what the account's own card
 * is worth more. `out_row`/`out_group` take the deal in the order of
 * the Python's dict. Returns its cards, or -1: too many card groups, or no memory. */
int hd_shared_deal(int n, int m, int n_boards, int K, const int32_t *row_own,
                   const uint8_t *row_kept, const int32_t *caps, const double *plain, int n_up,
                   const int32_t *up_cell, const int32_t *up_key, const double *up_permil, const uint8_t *pays,
                   int n_base, const int32_t *base_key, const double *base_permil, const double *share, double unit,
                   double cap, double tie, int rounds, int32_t *out_row, int32_t *out_group, double *out_lift, double *out_room,
                   double *out_worth, double *out_bound, int32_t *out_rounds) {
    const int keys = n_boards * CD_SCOPES;
    const size_t cells = (size_t)n * m;
    int n_pay = 0, n_lift = 0;
    for (size_t p = 0; p < (size_t)K * keys; p++) n_pay += pays[p];
    for (int u = 0; u < n_up; u++)
        for (int k = 0; k < K; k++) n_lift += pays[(size_t)k * keys + up_key[u]];
    int longest = n > K ? n : K;
    if (n_base > longest) longest = n_base;
    if (longest < CD_SCOPES) longest = CD_SCOPES;

    Deal d = {.n = n, .m = m, .K = K, .caps = caps, .plain = plain, .kept = row_kept};
    d.up_permil = up_permil;
    int32_t *up_key_of = NULL, *matched, *first, *best, *polished, *rows, *polished_rows, *cols, *changed;
    double *lam, *lo, *hi, *scale, *weights, *fresh;
    Block block = {NULL, 0};
    for (int measured = 0; measured < 2; measured++) {
        if (measured) {
            size_t size = block.used;
            block.at = (char *)malloc(size ? size : 1);
            if (!block.at) return -1;
            block.used = 0;
        }
        d.cell = cd_take(&block, cells, sizeof(int32_t));
        d.pay_at = cd_take(&block, (size_t)keys + 1, sizeof(int32_t));
        d.pay = cd_take(&block, (size_t)n_pay, sizeof(int32_t));
        d.up_at = cd_take(&block, (size_t)n_up + 1, sizeof(int32_t));
        up_key_of = cd_take(&block, (size_t)n_up, sizeof(int32_t));
        d.lift_at = cd_take(&block, (size_t)n_up + 1, sizeof(int32_t));
        d.lift_k = cd_take(&block, (size_t)n_lift, sizeof(int32_t));
        d.lift_v = cd_take(&block, (size_t)n_lift, sizeof(double));
        d.room = cd_take(&block, (size_t)K, sizeof(double));
        d.worth_of = cd_take(&block, (size_t)K, sizeof(double));
        d.most = cd_take(&block, cells, sizeof(double));
        d.terms = cd_take(&block, (size_t)longest, sizeof(double));
        d.cur = cd_take(&block, (size_t)n, sizeof(int32_t));
        d.stamp = cd_take(&block, (size_t)n, sizeof(int64_t));
        d.used = cd_take(&block, (size_t)m, sizeof(int32_t));
        d.lifts = cd_take(&block, (size_t)K, sizeof(double));
        d.moved = cd_take(&block, (size_t)K, sizeof(double));
        d.touched = cd_take(&block, (size_t)K, sizeof(uint8_t));
        d.touch = cd_take(&block, (size_t)K, sizeof(int32_t));
        matched = cd_take(&block, (size_t)n, sizeof(int32_t));
        first = cd_take(&block, (size_t)n, sizeof(int32_t));
        best = cd_take(&block, (size_t)n, sizeof(int32_t));
        polished = cd_take(&block, (size_t)n, sizeof(int32_t));
        rows = cd_take(&block, (size_t)n, sizeof(int32_t));
        polished_rows = cd_take(&block, (size_t)n, sizeof(int32_t));
        cols = cd_take(&block, (size_t)n, sizeof(int32_t));
        changed = cd_take(&block, (size_t)n, sizeof(int32_t));
        lam = cd_take(&block, (size_t)K, sizeof(double));
        lo = cd_take(&block, (size_t)K, sizeof(double));
        hi = cd_take(&block, (size_t)K, sizeof(double));
        scale = cd_take(&block, (size_t)keys, sizeof(double));
        weights = cd_take(&block, cells, sizeof(double));
        fresh = cd_take(&block, cells, sizeof(double));
    }
    d.up_key = up_key_of;

    n_pay = 0;
    for (int key = 0; key < keys; key++) {
        d.pay_at[key] = n_pay;
        for (int k = 0; k < K; k++)
            if (pays[(size_t)k * keys + key]) d.pay[n_pay++] = k;
    }
    d.pay_at[keys] = n_pay;
    for (int k = 0; k < K; k++) {
        int terms = 0;
        for (int b = 0; b < n_base; b++)
            if (pays[(size_t)k * keys + base_key[b]]) d.terms[terms++] = base_permil[b];
        double left = cap - hd_py_sum(d.terms, terms);
        d.room[k] = left > 0.0 ? left : 0.0;
        d.worth_of[k] = share[k] * unit;
        d.touched[k] = 0;
        lam[k] = 1.0;
        lo[k] = 0.0;
        hi[k] = INFINITY;
    }
    for (size_t c = 0; c < cells; c++) {
        d.cell[c] = -1;
        d.most[c] = plain[c];
    }
    int n_cells = 0;
    n_lift = 0;
    for (int u = 0; u < n_up;) {
        const int c = n_cells++;
        const int at = up_cell[u];
        d.cell[at] = c;
        d.up_at[c] = u;
        d.lift_at[c] = n_lift;
        for (; u < n_up && up_cell[u] == at; u++) {
            up_key_of[u] = up_key[u];
            for (int p = d.pay_at[up_key[u]]; p < d.pay_at[up_key[u] + 1]; p++) {
                int q = d.lift_at[c];
                while (q < n_lift && d.lift_k[q] != d.pay[p]) q++;
                if (q == n_lift) {
                    d.lift_k[n_lift] = d.pay[p];
                    d.lift_v[n_lift++] = 0.0;
                }
                d.lift_v[q] += up_permil[u];
            }
        }
        d.up_at[c + 1] = u;
        d.lift_at[c + 1] = n_lift;
        for (int q = d.lift_at[c]; q < n_lift; q++)
            d.terms[q - d.lift_at[c]] = d.lift_v[q] * d.worth_of[d.lift_k[q]];
        d.most[at] = plain[at] + hd_py_sum(d.terms, n_lift - d.lift_at[c]);
    }

    JM *matching = NULL;
    double best_worth = 0.0, bound = INFINITY;
    int done = 0;
    if (rounds < 1) rounds = 1;
    while (done < rounds) {
        for (int key = 0; key < keys; key++) {
            int terms = 0;
            for (int p = d.pay_at[key]; p < d.pay_at[key + 1]; p++) d.terms[terms++] = share[d.pay[p]] * lam[d.pay[p]];
            scale[key] = hd_py_sum(d.terms, terms);
        }
        int n_changed = 0;
        for (int i = 0; i < n; i++) {
            double *old = weights + (size_t)i * m, *row = fresh + (size_t)n_changed * m;
            int differs = !matching;
            for (int j = 0; j < m; j++) {
                const size_t at = (size_t)i * m + j;
                const int c = d.cell[at];
                if (matching && c < 0) {
                    row[j] = old[j];
                    continue;
                }
                double paid = 0.0;
                if (c >= 0) {
                    const int u = d.up_at[c], ups = d.up_at[c + 1] - u;
                    for (int t = 0; t < ups; t++) d.terms[t] = scale[d.up_key[u + t]] * up_permil[u + t];
                    paid = ups == 1 ? d.terms[0] : hd_py_sum(d.terms, ups);
                }
                double w = plain[at] + unit * paid;
                row[j] = row_own[i] == j && w > 0 ? w * tie : w;
                if (matching && row[j] != old[j]) differs = 1;
            }
            if (!differs) continue;
            memcpy(old, row, (size_t)m * sizeof(double));
            changed[n_changed++] = i;
        }
        if (!matching) {
            matching = hd_jm_new(n, m, weights, caps);
            if (!matching) {
                free(block.at);
                return -1;
            }
        } else if (n_changed) {
            jm_replace(matching, n_changed, changed, fresh);
        }
        int count = hd_jm_assignment(matching, rows, cols);
        for (int i = 0; i < n; i++) matched[i] = -1;
        for (int t = 0; t < count; t++) matched[rows[t]] = cols[t];
        if (!done) memcpy(first, matched, (size_t)n * sizeof(int32_t));
        cd_lifts(&d, rows, matched, count, d.lifts);
        double value = cd_plain(&d, rows, matched, count);
        for (int t = 0; t < count; t++) d.terms[t] = weights[(size_t)rows[t] * m + cols[t]];
        double relaxed = hd_py_sum(d.terms, count);
        for (int k = 0; k < K; k++) d.terms[k] = d.worth_of[k] * (1.0 - lam[k]) * d.room[k];
        bound = cd_min(bound, relaxed + hd_py_sum(d.terms, K));
        for (int k = 0; k < K; k++) d.terms[k] = d.worth_of[k] * cd_min(d.lifts[k], d.room[k]);
        double capped = value + hd_py_sum(d.terms, K);
        if (!done || capped > best_worth + 1e-9) {
            best_worth = capped;
            memcpy(best, matched, (size_t)n * sizeof(int32_t));
        }
        done++;
        int moved = 0;
        for (int k = 0; k < K; k++) {
            if (share[k] <= 0) continue;
            if (d.lifts[k] > d.room[k] + CD_ROOM_EPS) {
                hi[k] = lam[k];
                if (lo[k] >= hi[k]) lo[k] = 0.0;
            } else {
                lo[k] = lam[k];
            }
            double next = hi[k] <= 1.0 ? (lo[k] + hi[k]) / 2.0 : 1.0;
            if (hi[k] - lo[k] > 1e-3 && next != lam[k]) {
                lam[k] = next;
                moved = 1;
            }
        }
        if (!moved) break;
    }
    hd_jm_free(matching);

    /* both ends of the bisection polished, the uncapped matching's kept in a tie */
    cd_improve(&d, first, rows);
    int count = cd_order(&d, polished_rows);
    double worth = cd_worth(&d, polished_rows, count);
    memcpy(polished, d.cur, (size_t)n * sizeof(int32_t));
    if (memcmp(best, first, (size_t)n * sizeof(int32_t))) {
        cd_improve(&d, best, rows);
        int others = cd_order(&d, rows);
        double other = cd_worth(&d, rows, others);
        if (other > worth + CD_IMPROVE_EPS * (1.0 + fabs(worth))) {
            worth = other;
            count = others;
            memcpy(polished, d.cur, (size_t)n * sizeof(int32_t));
            memcpy(polished_rows, rows, (size_t)others * sizeof(int32_t));
        }
    }
    for (int t = 0; t < count; t++) {
        out_row[t] = polished_rows[t];
        out_group[t] = polished[polished_rows[t]];
    }
    cd_lifts(&d, polished_rows, polished, count, out_lift);
    memcpy(out_room, d.room, (size_t)K * sizeof(double));
    *out_worth = worth;
    *out_bound = bound;
    *out_rounds = done;
    free(block.at);
    return count;
}
