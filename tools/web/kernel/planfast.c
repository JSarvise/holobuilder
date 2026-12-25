/* The constructive board planner of tools/refresh/board_plan_fast.py, move for move.
 *
 * Same inputs, same order of every choice, same floating point (no fused operations, sums in
 * the order the reference adds them, the objective summed exactly), so the plans are the
 * reference's and so is the sequence of nodes put on and taken off the boards (`trace`).
 * Inputs are two images, laid out as the structures below (version 1): the catalog (graph,
 * points, material costs, names) and the request (each board's view, node coefficients, caps,
 * Act levels).
 * Nothing is kept between calls and neither image is written: calls may run concurrently. */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct { uint32_t offset, count; } HbSpan;
typedef struct {
    uint32_t magic, version, bytes, reserved;
    uint8_t generation[32];
    HbSpan boards, nodes, neighbours, node_costs, currencies, strings;
} HbCatalog;
typedef struct { uint32_t name, first_node, node_count, root_node; } HbBoard;
typedef struct {
    uint32_t name, first_neighbour, neighbour_count, first_cost;
    int32_t points; uint32_t reserved;
} HbNode;
typedef struct {
    uint32_t magic, version, bytes, depth;
    uint8_t catalog_generation[32];
    int32_t max_resets; uint32_t reserved;
    HbSpan boards, nodes, wallet, caps, memberships, levels;
} HbRequest;
typedef struct {
    uint32_t board, first_node, node_count, team;
    int32_t budget; uint32_t first_level, level_count, reserved;
} HbBoardView;
typedef struct {
    uint32_t node, flags, first_membership, membership_count;
    double coefficient, act_rate;
} HbNodeView;
typedef struct { double slope, cap; } HbCap;
typedef struct { uint32_t cap, reserved; double amount; } HbMembership;
typedef struct { int32_t cd_count; uint32_t reserved; double rate_sum, value; } HbLevel;

#define F_OWNED 1
#define F_FIX0 2
#define F_FIX1 4
#define F_WORTHY 8
#define F_CD 16
#define F_PROB 32
#define F_FREE 64
#define F_FIRST 128
#define F_ACT_PATH 256

#define EPS 1e-9
#define MAXN 1024
#define MAXCUR 32
#define MAXFOUND 24
#define SEARCH_NEAR 12 /* board_plan_fast.SEARCH_NEAR */

enum { K_OWNED, K_PRICED, K_BARE, K_WARM, K_MOVED, K_REBUILT, K_SETTLED, K_SEARCHED, K_NEAR };
enum { D_SCREEN, D_QUICK, D_ONE, D_PLAN };

/* the knobs of the reference (board_plan_fast.REBUILD_*) */
#define REBUILD_TRIES 8
#define REBUILD_PASSES 3
#define REBUILD_WANTS 8
#define REBUILD_PER_WANT 2
/* and of its settling moves (board_plan_fast.SETTLE_*) */
#define SETTLE_PASSES 3
#define SETTLE_TRIES 8
#define SETTLE_PIECES 2
/* and of its forced paths (board_plan_fast.FORCE_*) */
#define FORCE_PASSES 3
#define FORCE_LOSS 1.25
#define FORCE_WHOLE 0.1
#define FORCE_UNITS 4
#define FORCE_POINTS 16

typedef struct {
    int n, root, team, budget, crank, index;
    int *pts, *rank, *by_rank, *order;   /* order: the local nodes by name */
    int *adj_first, *adj_count, *adj;
    int *mat_first, *mat_count;
    uint8_t *owned, *fix0, *fix1, *worthy, *cd, *prob;
    double *coef, *rate;
    int *mem_first, *mem_count;
    int has_act, held, ncds, nprobs, nlevels;
    int *cds, *probs;
    const HbLevel *levels;
    const HbNodeView *view;
    double ref;
    uint8_t *sel;
    int spent, owed;
    long ver;
    long free_ver; int *freel; int nfree;
    int refund_ok, refund_capped; long refund_ver, refund_cap;
    double *refund_rate; int *refund_node; uint8_t *refund_has;
    int *g_prev; long g_stamp; uint8_t *blocked; int allowed, any_blocked;
    uint8_t *like; int has_like, in_warm;
} Board;

typedef struct {
    int nb, ncur, ncap, nrank, total_nodes, max_resets, infinite;
    Board *b;
    int *start;                 /* each board's first node in the request */
    int *by_crank;              /* board indices by name */
    int64_t *wallet, *used;
    double *slope, *cap, *total;
    long cap_ver, ver;
    const HbMembership *mem;
    int *mat_cur, *mat_q;
    int lam_set;
    double *lam, *mu;
    long rates_ver; double *rates; uint8_t *rates_has;
    int32_t *trace; int trace_cap, trace_len;
    void **owned_mem; int n_mem, cap_mem;
    int failed;
} Model;

static void *take(Model *M, size_t bytes) {
    void *p = calloc(1, bytes ? bytes : 1);
    if (!p) { M->failed = 1; return NULL; }
    if (M->n_mem == M->cap_mem) {
        int cap = M->cap_mem ? M->cap_mem * 2 : 256;
        void **grown = realloc(M->owned_mem, (size_t)cap * sizeof(void *));
        if (!grown) { free(p); M->failed = 1; return NULL; }
        M->owned_mem = grown; M->cap_mem = cap;
    }
    M->owned_mem[M->n_mem++] = p;
    return p;
}

static void release(Model *M) {
    for (int i = 0; i < M->n_mem; i++) free(M->owned_mem[i]);
    free(M->owned_mem);
}

/* ------------------------------------------------------------------ exact sum */
typedef struct { double *p; int n, cap; int neg_inf; } Fsum;

static void fsum_add(Fsum *f, double x) {
    if (x == -HUGE_VAL) { f->neg_inf = 1; return; }
    int i = 0;
    for (int j = 0; j < f->n; j++) {
        double y = f->p[j];
        if (fabs(x) < fabs(y)) { double t = x; x = y; y = t; }
        double hi = x + y;
        double lo = y - (hi - x);
        if (lo != 0.0) f->p[i++] = lo;
        x = hi;
    }
    if (i == f->cap) {
        f->cap = f->cap ? f->cap * 2 : 64;
        f->p = realloc(f->p, (size_t)f->cap * sizeof(double));
    }
    f->p[i++] = x;
    f->n = i;
}

static double fsum_end(Fsum *f) {
    double hi = 0.0, lo = 0.0;
    int n = f->n;
    if (f->neg_inf) { free(f->p); return -HUGE_VAL; }
    if (n > 0) {
        hi = f->p[--n];
        while (n > 0) {
            double x = hi, y = f->p[--n];
            hi = x + y;
            double yr = hi - x;
            lo = y - yr;
            if (lo != 0.0) break;
        }
        if (n > 0 && ((lo < 0.0 && f->p[n - 1] < 0.0) || (lo > 0.0 && f->p[n - 1] > 0.0))) {
            double y = lo * 2.0, x = hi + y, yr = x - hi;
            if (y == yr) hi = x;
        }
    }
    free(f->p);
    return hi;
}

/* ------------------------------------------------------------------ the objective */
static void level_of(const Board *b, int *k, double *s) {
    int count = 0;
    double sum = 0.0;
    for (int i = 0; i < b->ncds; i++) count += b->sel[b->cds[i]];
    for (int i = 0; i < b->nprobs; i++) if (b->sel[b->probs[i]]) sum += b->rate[b->probs[i]];
    *k = count; *s = sum;
}

static int table_get(const Board *b, int k, double s, double *value) {
    for (int i = 0; i < b->nlevels; i++)
        if (b->levels[i].cd_count == k && b->levels[i].rate_sum == s) { *value = b->levels[i].value; return 1; }
    return 0;
}

static int level_in_table(const Board *b) {
    int k; double s, v;
    level_of(b, &k, &s);
    return table_get(b, k, s, &v);
}

static double act_value(const Board *b) {
    int k; double s, v;
    if (!b->has_act) return 0.0;
    level_of(b, &k, &s);
    if (!table_get(b, k, s, &v)) return -HUGE_VAL;
    return v - b->ref;
}

static double linear(const Model *M) {
    Fsum f = {0};
    for (int i = 0; i < M->nb; i++) {
        const Board *b = &M->b[i];
        for (int n = 0; n < b->n; n++) if (b->sel[n] && n != b->root) fsum_add(&f, b->coef[n]);
    }
    return fsum_end(&f);
}

static double objective(const Model *M, int standing) {
    Fsum f = {0};
    fsum_add(&f, linear(M));
    for (int i = 0; i < M->ncap; i++) {
        double t = M->total[i] < M->cap[i] ? M->total[i] : M->cap[i];
        fsum_add(&f, M->slope[i] * t);
    }
    for (int i = 0; i < M->nb; i++) {
        const Board *b = &M->b[i];
        if (!b->has_act) continue;
        double v = act_value(b);
        if (v == -HUGE_VAL && standing) continue;
        fsum_add(&f, v);
    }
    return fsum_end(&f);
}

static double gain(const Model *M, const Board *b, const int *nodes, int len, double sign) {
    double total = 0.0;
    int idx[64]; double amt[64]; int moved = 0;
    for (int i = 0; i < len; i++) {
        int n = nodes[i];
        total += b->coef[n];
        for (int j = 0; j < b->mem_count[n]; j++) {
            const HbMembership *m = &M->mem[b->mem_first[n] + j];
            int at = -1;
            for (int q = 0; q < moved; q++) if (idx[q] == (int)m->cap) { at = q; break; }
            if (at < 0 && moved < 64) { at = moved++; idx[at] = (int)m->cap; amt[at] = 0.0; }
            if (at >= 0) amt[at] = amt[at] + sign * m->amount;
        }
    }
    total *= sign;
    for (int q = 0; q < moved; q++) {
        double cap = M->cap[idx[q]], now = M->total[idx[q]];
        double after = now + amt[q];
        double a = after < cap ? after : cap, c = now < cap ? now : cap;
        total += M->slope[idx[q]] * (a - c);
    }
    return total;
}

static void put(Model *M, Board *b, const int *nodes, int len, int sign) {
    b->ver++; M->ver++;
    if (M->trace) {
        if (M->trace_len >= 0 && M->trace_len + 3 + len <= M->trace_cap) {
            M->trace[M->trace_len++] = b->index;
            M->trace[M->trace_len++] = sign;
            M->trace[M->trace_len++] = len;
            for (int i = 0; i < len; i++) M->trace[M->trace_len++] = nodes[i];
        } else M->trace_len = -1;
    }
    for (int i = 0; i < len; i++) {
        int n = nodes[i];
        b->sel[n] = sign > 0;
        if (n == b->root) continue;
        b->spent += sign * b->pts[n];
        if (b->owned[n]) b->owed -= sign * b->pts[n];
        for (int j = 0; j < b->mat_count[n]; j++)
            M->used[M->mat_cur[b->mat_first[n] + j]] += (int64_t)sign * M->mat_q[b->mat_first[n] + j];
        if (b->mem_count[n]) {
            for (int j = 0; j < b->mem_count[n]; j++) {
                const HbMembership *m = &M->mem[b->mem_first[n] + j];
                M->total[m->cap] += sign * m->amount;
            }
            M->cap_ver++;
        }
    }
}

static int resets(const Model *M) {
    int count = 0;
    for (int i = 0; i < M->nb; i++) {
        const Board *b = &M->b[i];
        for (int n = 0; n < b->n; n++) if (b->owned[n] && n != b->root && !b->sel[n]) count++;
    }
    return count;
}

/* `short`: the points short on the board, and each material short in the wallet, in the order
 * the path's nodes first name them */
typedef struct { int points; int n; int cur[MAXCUR]; int64_t over[MAXCUR]; } Short;

static void short_of(const Model *M, const Board *b, const int *nodes, int len, Short *out) {
    int sum = 0;
    for (int i = 0; i < len; i++) sum += b->pts[nodes[i]];
    out->points = b->spent + sum - b->budget;
    if (out->points < 0) out->points = 0;
    out->n = 0;
    if (M->infinite) return;
    int order[MAXCUR], norder = 0;
    int64_t need[MAXCUR];
    uint8_t seen[MAXCUR] = {0};
    for (int i = 0; i < len; i++) {
        int n = nodes[i];
        for (int j = 0; j < b->mat_count[n]; j++) {
            int cur = M->mat_cur[b->mat_first[n] + j];
            if (!seen[cur]) { seen[cur] = 1; need[cur] = 0; order[norder++] = cur; }
            need[cur] += M->mat_q[b->mat_first[n] + j];
        }
    }
    for (int i = 0; i < norder; i++) {
        int cur = order[i];
        int64_t over = M->used[cur] + need[cur] - M->wallet[cur];
        if (over > 0) { out->cur[out->n] = cur; out->over[out->n] = over; out->n++; }
    }
}

static double cost(const Model *M, const Board *b, const int *nodes, int len) {
    if (M->lam_set) {
        int points = 0;
        double priced = 0.0;
        for (int i = 0; i < len; i++) {
            int n = nodes[i];
            points += b->pts[n];
            for (int j = 0; j < b->mat_count[n]; j++) {
                double rate = M->lam[M->mat_cur[b->mat_first[n] + j]];
                if (rate != 0.0) priced += (double)M->mat_q[b->mat_first[n] + j] * rate;
            }
        }
        int room = b->budget - b->spent - b->owed;
        for (int i = 0; i < len; i++) if (b->owned[nodes[i]]) room += b->pts[nodes[i]];
        double crowd = room > 0 ? (double)points / (double)(room > points ? room : points) : 2.0;
        return priced + (double)points * M->mu[b->index] + 1e-3 * crowd + 1e-6;
    }
    int budget = b->budget > 1 ? b->budget : 1;
    double c;
    if (len == 1) {
        int n = nodes[0];
        c = (double)b->pts[n] / (double)budget;
        if (!M->infinite)
            for (int j = 0; j < b->mat_count[n]; j++) {
                int cur = M->mat_cur[b->mat_first[n] + j];
                int64_t q = M->mat_q[b->mat_first[n] + j], left = M->wallet[cur] - M->used[cur];
                c += (double)q / (double)(left > q ? left : q);
            }
        return c > 1e-3 ? c : 1e-3;
    }
    int points = 0, order[MAXCUR], norder = 0;
    int64_t need[MAXCUR];
    uint8_t seen[MAXCUR] = {0};
    for (int i = 0; i < len; i++) {
        int n = nodes[i];
        points += b->pts[n];
        for (int j = 0; j < b->mat_count[n]; j++) {
            int cur = M->mat_cur[b->mat_first[n] + j];
            if (!seen[cur]) { seen[cur] = 1; need[cur] = 0; order[norder++] = cur; }
            need[cur] += M->mat_q[b->mat_first[n] + j];
        }
    }
    c = (double)points / (double)budget;
    if (!M->infinite)
        for (int i = 0; i < norder; i++) {
            int cur = order[i];
            int64_t q = need[cur], left = M->wallet[cur] - M->used[cur];
            c += (double)q / (double)(left > q ? left : q);
        }
    return c > 1e-3 ? c : 1e-3;
}

/* ------------------------------------------------------------------ paths */
typedef struct { int points, steps, rank, node; } DEntry;

static int d_less(const DEntry *a, const DEntry *b) {
    if (a->points != b->points) return a->points < b->points;
    if (a->steps != b->steps) return a->steps < b->steps;
    return a->rank < b->rank;
}

/* the cheapest way (points, then steps) from what the board holds to every node it does not:
 * `prev[m]` is the node before `m` on it (-1: not reached); `targets` receives the nodes worth
 * ending a path on, in the order they were first reached; no path crosses a node of `banned`
 * (one byte per node, or NULL) */
static int paths_from(const Board *b, int *prev, int *targets, const uint8_t *banned) {
    int dp[MAXN], ds[MAXN];
    uint8_t has[MAXN];
    DEntry heap[MAXN * 4];
    int hn = 0, nt = 0, order[MAXN], no = 0;
    memset(has, 0, (size_t)b->n);
    for (int n = 0; n < b->n; n++) prev[n] = -1;
    for (int n = 0; n < b->n; n++)
        if (b->sel[n]) { has[n] = 1; dp[n] = 0; ds[n] = 0; }
    /* every held node starts at (0, 0): they leave the heap by name */
    for (int i = 0; i < b->n; i++) {
        int n = b->order[i];
        if (b->sel[n]) { heap[hn].points = 0; heap[hn].steps = 0; heap[hn].rank = b->rank[n]; heap[hn].node = n; hn++; }
    }
    /* `heap` is sorted already (all (0, 0), by name): a valid binary heap */
    while (hn > 0) {
        DEntry top = heap[0];
        heap[0] = heap[--hn];
        for (int i = 0;;) {
            int l = 2 * i + 1, r = l + 1, m = i;
            if (l < hn && d_less(&heap[l], &heap[m])) m = l;
            if (r < hn && d_less(&heap[r], &heap[m])) m = r;
            if (m == i) break;
            DEntry t = heap[i]; heap[i] = heap[m]; heap[m] = t; i = m;
        }
        int n = top.node;
        if (dp[n] != top.points || ds[n] != top.steps) continue;
        for (int j = 0; j < b->adj_count[n]; j++) {
            int m = b->adj[b->adj_first[n] + j];
            if (b->sel[m] || b->fix0[m] || (banned && banned[m])) continue;
            int p = top.points + b->pts[m], s = top.steps + 1;
            if (!has[m] || p < dp[m] || (p == dp[m] && s < ds[m])) {
                if (prev[m] < 0) order[no++] = m;
                has[m] = 1; dp[m] = p; ds[m] = s; prev[m] = n;
                if (hn >= MAXN * 4) return -1;
                int i = hn++;
                heap[i].points = p; heap[i].steps = s; heap[i].rank = b->rank[m]; heap[i].node = m;
                while (i > 0) {
                    int up = (i - 1) / 2;
                    if (!d_less(&heap[i], &heap[up])) break;
                    DEntry t = heap[i]; heap[i] = heap[up]; heap[up] = t; i = up;
                }
            }
        }
    }
    for (int i = 0; i < no; i++) if (b->worthy[order[i]]) targets[nt++] = order[i];
    return nt;
}

static int paths(const Board *b, int *prev, int *targets) {
    return paths_from(b, prev, targets, NULL);
}

static int path_to(const Board *b, const int *prev, int target, int *path) {
    int len = 0, rev[MAXN];
    int n = target;
    rev[len++] = n;
    while (!b->sel[prev[n]]) { n = prev[n]; rev[len++] = n; }
    for (int i = 0; i < len; i++) path[i] = rev[len - 1 - i];
    return len;
}

/* what buying `path` adds now; 0 when it may not be bought */
static int value_of(const Model *M, const Board *b, const int *path, int len, double *g) {
    if (!b->has_act) { *g = gain(M, b, path, len, 1.0); return 1; }
    int dk = 0;
    double ds = 0.0;
    for (int i = 0; i < len; i++) {
        int m = path[i];
        if (b->cd[m]) dk++;
        else if (b->prob[m]) ds += b->rate[m];
    }
    if (!dk && ds == 0.0) { *g = gain(M, b, path, len, 1.0); return 1; }
    if (dk && b->held) return 0;
    int k; double s, here, there;
    level_of(b, &k, &s);
    if (!table_get(b, k, s, &here) || !table_get(b, k + dk, s + ds, &there)) return 0;
    *g = gain(M, b, path, len, 1.0) + there - here;
    return 1;
}

static void shadow_prices(Model *M, double *lam, double *mu) {
    int prev[MAXN], targets[MAXN], path[MAXN];
    for (int c = 0; c < M->ncur; c++) lam[c] = 0.0;
    for (int i = 0; i < M->nb; i++) mu[i] = 0.0;
    for (int i = 0; i < M->nb; i++) {
        Board *b = &M->b[i];
        int nt = paths(b, prev, targets);
        for (int t = 0; t < nt; t++) {
            int len = path_to(b, prev, targets[t], path);
            double g;
            if (!value_of(M, b, path, len, &g) || g <= EPS) continue;
            Short sh;
            short_of(M, b, path, len, &sh);
            if (sh.points) {
                int sum = 0;
                for (int q = 0; q < len; q++) sum += b->pts[path[q]];
                double rate = g / (double)sum;
                if (rate > mu[i]) mu[i] = rate;
            }
            for (int q = 0; q < sh.n; q++) {
                int64_t sum = 0;
                for (int z = 0; z < len; z++)
                    for (int j = 0; j < b->mat_count[path[z]]; j++)
                        if (M->mat_cur[b->mat_first[path[z]] + j] == sh.cur[q]) sum += M->mat_q[b->mat_first[path[z]] + j];
                double rate = g / (double)sum;
                if (rate > lam[sh.cur[q]]) lam[sh.cur[q]] = rate;
            }
        }
    }
}

static int any_positive(const double *v, int n) {
    for (int i = 0; i < n; i++) if (v[i] > 0.0) return 1;
    return 0;
}

/* ------------------------------------------------------------------ funding */
/* the nodes the board can give up alone, in the order a walk from the root first meets them */
static void leaves(Board *b) {
    if (b->free_ver == b->ver) return;
    int disc[MAXN], low[MAXN], stack_n[MAXN], stack_p[MAXN], stack_i[MAXN], order[MAXN];
    uint8_t cut[MAXN];
    int sp = 0, count = 0;
    for (int n = 0; n < b->n; n++) { disc[n] = -1; cut[n] = 0; }
    disc[b->root] = low[b->root] = 0; order[count++] = b->root;
    stack_n[0] = b->root; stack_p[0] = -1; stack_i[0] = 0; sp = 1;
    while (sp > 0) {
        int n = stack_n[sp - 1], parent = stack_p[sp - 1], went = 0;
        while (stack_i[sp - 1] < b->adj_count[n]) {
            int m = b->adj[b->adj_first[n] + stack_i[sp - 1]++];
            if (!b->sel[m]) continue;
            if (disc[m] < 0) {
                disc[m] = low[m] = count; order[count++] = m;
                stack_n[sp] = m; stack_p[sp] = n; stack_i[sp] = 0; sp++;
                went = 1;
                break;
            }
            if (m != parent && disc[m] < low[n]) low[n] = disc[m];
        }
        if (went) continue;
        sp--;
        if (sp > 0) {
            int up = stack_n[sp - 1];
            if (low[n] < low[up]) low[up] = low[n];
            if (low[n] >= disc[up]) cut[up] = 1;
        }
    }
    b->nfree = 0;
    for (int i = 0; i < count; i++) {
        int n = order[i];
        if (cut[n] || b->fix1[n]) continue;
        if (b->has_act && (b->cd[n] || b->prob[n])) continue;
        b->freel[b->nfree++] = n;
    }
    b->free_ver = b->ver;
}

static void refunds(Model *M, Board *b) {
    if (b->refund_ok && b->refund_ver == b->ver && (!b->refund_capped || b->refund_cap == M->cap_ver)) return;
    int capped = 0;
    for (int c = 0; c < M->ncur; c++) b->refund_has[c] = 0;
    leaves(b);
    for (int i = 0; i < b->nfree; i++) {
        int n = b->freel[i];
        if (!b->mat_count[n]) continue;
        if (b->mem_count[n]) capped = 1;
        double loss = -gain(M, b, &n, 1, -1.0);
        for (int j = 0; j < b->mat_count[n]; j++) {
            int cur = M->mat_cur[b->mat_first[n] + j];
            double rate = loss / (double)M->mat_q[b->mat_first[n] + j];
            if (!b->refund_has[cur] || rate < b->refund_rate[cur]) {
                b->refund_has[cur] = 1; b->refund_rate[cur] = rate; b->refund_node[cur] = n;
            }
        }
    }
    b->refund_ok = 1; b->refund_ver = b->ver; b->refund_capped = capped; b->refund_cap = M->cap_ver;
}

static int mat_of(const Model *M, const Board *b, int n, int cur) {
    for (int j = 0; j < b->mat_count[n]; j++)
        if (M->mat_cur[b->mat_first[n] + j] == cur) return M->mat_q[b->mat_first[n] + j];
    return 0;
}

/* Take off the nodes that lose the least until `path` can be paid; the boards taken from go to
 * `touched` (each once, in the order first taken from). -1: it cannot be funded (all taken back). */
static int fund(Model *M, Board *b, const int *path, int len, double g, Short *sh, int *touched) {
    if (sh->n && !sh->points) {
        if (M->rates_ver != M->ver) {
            for (int c = 0; c < M->ncur; c++) M->rates_has[c] = 0;
            for (int i = 0; i < M->nb; i++) {
                Board *o = &M->b[i];
                refunds(M, o);
                for (int c = 0; c < M->ncur; c++)
                    if (o->refund_has[c] && (!M->rates_has[c] || o->refund_rate[c] < M->rates[c])) {
                        M->rates_has[c] = 1; M->rates[c] = o->refund_rate[c];
                    }
            }
            M->rates_ver = M->ver;
        }
        for (int q = 0; q < sh->n; q++) {
            int cur = sh->cur[q];
            if (!M->rates_has[cur] || M->rates[cur] * (double)sh->over[q] >= g) return -1;
        }
    }
    uint8_t keep[MAXN];
    memset(keep, 0, (size_t)b->n);
    for (int i = 0; i < len; i++) {
        keep[path[i]] = 1;
        for (int j = 0; j < b->adj_count[path[i]]; j++) {
            int m = b->adj[b->adj_first[path[i]] + j];
            if (b->sel[m]) keep[m] = 1;
        }
    }
    int taken_b[256], taken_n[256], ntaken = 0;
    double lost = 0.0;
    for (int round = 0; round < 200; round++) {
        if (!(sh->points > 0 || sh->n)) break;
        int have = 0, best_n = -1;
        double best_rate = 0.0, best_loss = 0.0;
        Board *best_b = NULL;
        if (sh->points > 0) {
            leaves(b);
            for (int i = 0; i < b->nfree; i++) {
                int n = b->freel[i];
                if (keep[n] || !b->pts[n]) continue;
                double loss = -gain(M, b, &n, 1, -1.0);
                double rate = loss / (double)b->pts[n];
                if (!have || rate < best_rate) { have = 1; best_rate = rate; best_b = b; best_n = n; best_loss = loss; }
            }
        } else {
            int cur = sh->cur[0];
            /* the material most short, the first named on a tie */
            {
                int at = 0;
                for (int q = 1; q < sh->n; q++) if (sh->over[q] > sh->over[at]) at = q;
                cur = sh->cur[at];
            }
            for (int i = 0; i < M->nb; i++) {
                Board *o = &M->b[i];
                refunds(M, o);
                if (!o->refund_has[cur] || (have && o->refund_rate[cur] >= best_rate)) continue;
                double rate = o->refund_rate[cur];
                int n = o->refund_node[cur];
                if (o == b && keep[n]) {
                    int found = 0, fn = -1;
                    double fr = 0.0;
                    leaves(b);
                    for (int z = 0; z < b->nfree; z++) {
                        int m = b->freel[z];
                        if (keep[m]) continue;
                        int q = mat_of(M, b, m, cur);
                        if (!q) continue;
                        double r = -gain(M, b, &m, 1, -1.0) / (double)q;
                        if (!found || r < fr || (r == fr && b->rank[m] < b->rank[fn])) { found = 1; fr = r; fn = m; }
                    }
                    if (!found || (have && fr >= best_rate)) continue;
                    rate = fr; n = fn;
                }
                have = 1; best_rate = rate; best_b = o; best_n = n;
                best_loss = -gain(M, o, &n, 1, -1.0);
            }
        }
        if (!have) break;
        if (lost + best_loss >= g - EPS) break;
        put(M, best_b, &best_n, 1, -1);
        if (ntaken < 256) { taken_b[ntaken] = best_b->index; taken_n[ntaken] = best_n; ntaken++; }
        lost += best_loss;
        short_of(M, b, path, len, sh);
    }
    int ok = sh->points == 0 && sh->n == 0;
    if (ok && M->max_resets >= 0 && resets(M) > M->max_resets) ok = 0;
    if (!ok) {
        for (int i = ntaken - 1; i >= 0; i--) put(M, &M->b[taken_b[i]], &taken_n[i], 1, 1);
        return -1;
    }
    int nt = 0;
    for (int i = 0; i < ntaken; i++) {
        int seen = 0;
        for (int j = 0; j < nt; j++) if (touched[j] == taken_b[i]) seen = 1;
        if (!seen) touched[nt++] = taken_b[i];
    }
    return nt;
}

/* ------------------------------------------------------------------ growing */
typedef struct { double neg; int crank, nrank; long version; int board, node; } GEntry;
typedef struct { GEntry *e; int n, cap; } GHeap;

static int g_less(const GEntry *a, const GEntry *b) {
    if (a->neg != b->neg) return a->neg < b->neg;
    if (a->crank != b->crank) return a->crank < b->crank;
    if (a->nrank != b->nrank) return a->nrank < b->nrank;
    return a->version < b->version;
}

static void g_push(GHeap *h, GEntry e) {
    if (h->n == h->cap) {
        h->cap = h->cap ? h->cap * 2 : 1024;
        h->e = realloc(h->e, (size_t)h->cap * sizeof(GEntry));
    }
    int i = h->n++;
    h->e[i] = e;
    while (i > 0) {
        int up = (i - 1) / 2;
        if (!g_less(&h->e[i], &h->e[up])) break;
        GEntry t = h->e[i]; h->e[i] = h->e[up]; h->e[up] = t; i = up;
    }
}

static GEntry g_pop(GHeap *h) {
    GEntry top = h->e[0];
    h->e[0] = h->e[--h->n];
    for (int i = 0;;) {
        int l = 2 * i + 1, r = l + 1, m = i;
        if (l < h->n && g_less(&h->e[l], &h->e[m])) m = l;
        if (r < h->n && g_less(&h->e[r], &h->e[m])) m = r;
        if (m == i) break;
        GEntry t = h->e[i]; h->e[i] = h->e[m]; h->e[m] = t; i = m;
    }
    return top;
}

static void scan(Model *M, Board *b, GHeap *heap) {
    int targets[MAXN], path[MAXN];
    b->g_stamp++;
    if (b->any_blocked) { memset(b->blocked, 0, (size_t)b->n); b->any_blocked = 0; }
    int nt = paths(b, b->g_prev, targets);
    for (int t = 0; t < nt; t++) {
        int len = path_to(b, b->g_prev, targets[t], path);
        double g;
        if (value_of(M, b, path, len, &g) && g > EPS) {
            GEntry e = {-g / cost(M, b, path, len), b->crank, b->rank[targets[t]], b->g_stamp, b->index, targets[t]};
            g_push(heap, e);
        }
    }
}

/* Buy the best path (gain over cost) while one adds to the objective and can be paid; `only`
 * (a board index, or -1 for every board) limits where. */
static void grow(Model *M, int only, int do_fund) {
    GHeap heap = {0};
    int path[MAXN], touched[256];
    for (int i = 0; i < M->nb; i++) {
        Board *b = &M->b[i];
        b->g_stamp = 0; b->allowed = only < 0 || only == i;
        if (b->any_blocked) { memset(b->blocked, 0, (size_t)b->n); b->any_blocked = 0; }
    }
    for (int i = 0; i < M->nb; i++) if (M->b[i].allowed) scan(M, &M->b[i], &heap);
    while (heap.n > 0) {
        GEntry top = g_pop(&heap);
        Board *b = &M->b[top.board];
        int n = top.node;
        if (top.version != b->g_stamp || b->sel[n] || b->blocked[n]) continue;
        int len = path_to(b, b->g_prev, n, path);
        double g;
        if (!value_of(M, b, path, len, &g) || g <= EPS) continue;
        double ratio = g / cost(M, b, path, len);
        if (heap.n > 0 && ratio < -heap.e[0].neg - 1e-12 && ratio < -top.neg - 1e-12) {
            GEntry e = top;
            e.neg = -ratio;
            g_push(&heap, e);
            continue;
        }
        Short sh;
        short_of(M, b, path, len, &sh);
        int nt = 0;
        if (sh.points || sh.n) {
            nt = do_fund ? fund(M, b, path, len, g, &sh, touched) : -1;
            if (nt < 0) { b->blocked[n] = 1; b->any_blocked = 1; continue; }
        }
        put(M, b, path, len, 1);
        scan(M, b, &heap);
        for (int t = 0; t < nt; t++) {
            Board *o = &M->b[touched[t]];
            if (o != b && o->allowed) scan(M, o, &heap);
        }
    }
    free(heap.e);
}

/* ------------------------------------------------------------------ pieces of a board */
/* `n` and what the board holds only through it, by name; -1 when one of them may not go
 * (`own`: the account's nodes may) */
static int hanging(const Board *b, int n, int own, int *gone) {
    uint8_t seen[MAXN];
    int stack[MAXN], sp = 0, len = 0;
    memset(seen, 0, (size_t)b->n);
    seen[b->root] = 1; stack[sp++] = b->root;
    while (sp > 0) {
        int at = stack[--sp];
        for (int j = 0; j < b->adj_count[at]; j++) {
            int m = b->adj[b->adj_first[at] + j];
            if (m != n && b->sel[m] && !seen[m]) { seen[m] = 1; stack[sp++] = m; }
        }
    }
    for (int i = 0; i < b->n; i++) {
        int m = b->order[i];
        if (!b->sel[m] || seen[m]) continue;
        if (b->fix1[m] || (!own && b->owned[m])) return -1;
        if (b->has_act && (b->cd[m] || b->prob[m])) return -1;
        gone[len++] = m;
    }
    return len;
}

/* snapshots: every board's nodes */
static uint8_t *snap(const Model *M) {
    uint8_t *s = malloc((size_t)M->total_nodes + 1);
    for (int i = 0; i < M->nb; i++) memcpy(s + M->start[i], M->b[i].sel, (size_t)M->b[i].n);
    return s;
}

static void restore(Model *M, const uint8_t *s) {
    int list[MAXN];
    for (int i = 0; i < M->nb; i++) {
        Board *b = &M->b[i];
        const uint8_t *was = s + M->start[i];
        if (!memcmp(was, b->sel, (size_t)b->n)) continue;
        int len = 0;
        for (int q = 0; q < b->n; q++) { int n = b->order[q]; if (b->sel[n] && !was[n]) list[len++] = n; }
        put(M, b, list, len, -1);
        len = 0;
        for (int q = 0; q < b->n; q++) { int n = b->order[q]; if (!b->sel[n] && was[n]) list[len++] = n; }
        put(M, b, list, len, 1);
    }
}

static int subset_of(const int *a, int na, const uint8_t *in) {
    for (int i = 0; i < na; i++) if (!in[a[i]]) return 0;
    return 1;
}

/* lexicographic order of two lists of nodes of one board, by name */
static int names_cmp(const Board *b, const int *x, int nx, const int *y, int ny) {
    for (int i = 0; i < nx && i < ny; i++)
        if (b->rank[x[i]] != b->rank[y[i]]) return b->rank[x[i]] < b->rank[y[i]] ? -1 : 1;
    return nx < ny ? -1 : nx > ny;
}

static int relocate(Model *M) {
    int kept = 0;
    for (int bi = 0; bi < M->nb; bi++) {
        Board *b = &M->b[bi];
        if (!b->team) continue;
        int cap_sets = 64, nsets = 0;
        int **sets = malloc((size_t)cap_sets * sizeof(int *));
        int *lens = malloc((size_t)cap_sets * sizeof(int));
        int gone[MAXN];
        for (int q = 0; q < b->n; q++) {
            int n = b->order[q];
            if (!b->sel[n] || n == b->root || b->owned[n] || b->fix1[n]) continue;
            if (b->has_act && (b->cd[n] || b->prob[n])) continue;
            double worth = b->coef[n];
            int movable = b->mem_count[n] > 0;
            for (int oi = 0; oi < M->nb && !movable; oi++) {
                Board *o = &M->b[oi];
                if (o == b) continue;
                int m = o->by_rank[b->rank[n]];
                if (m < 0 || m == o->root || o->sel[m] || o->fix0[m]) continue;
                if (o->coef[m] >= worth - 1e-9) movable = 1;
            }
            if (!movable) continue;
            int len = hanging(b, n, 0, gone);
            if (len <= 0) continue;
            if (nsets == cap_sets) {
                cap_sets *= 2;
                sets = realloc(sets, (size_t)cap_sets * sizeof(int *));
                lens = realloc(lens, (size_t)cap_sets * sizeof(int));
            }
            sets[nsets] = malloc((size_t)len * sizeof(int));
            memcpy(sets[nsets], gone, (size_t)len * sizeof(int));
            lens[nsets++] = len;
        }
        /* the larger first, then by name: a stable sort */
        for (int i = 1; i < nsets; i++) {
            int *s = sets[i], l = lens[i], j = i;
            while (j > 0 && (lens[j - 1] < l || (lens[j - 1] == l && names_cmp(b, sets[j - 1], lens[j - 1], s, l) > 0))) {
                sets[j] = sets[j - 1]; lens[j] = lens[j - 1]; j--;
            }
            sets[j] = s; lens[j] = l;
        }
        int ntried = 0;
        uint8_t **tried = malloc((size_t)(nsets + 1) * sizeof(uint8_t *));
        for (int i = 0; i < nsets; i++) {
            int skip = !subset_of(sets[i], lens[i], b->sel);
            for (int t = 0; t < ntried && !skip; t++) if (subset_of(sets[i], lens[i], tried[t])) skip = 1;
            if (skip) continue;
            tried[ntried] = calloc(1, (size_t)b->n);
            for (int q = 0; q < lens[i]; q++) tried[ntried][sets[i][q]] = 1;
            ntried++;
            uint8_t *s = snap(M);
            double before = objective(M, 0);
            put(M, b, sets[i], lens[i], -1);
            grow(M, -1, 1);
            int capped = M->max_resets >= 0 && resets(M) > M->max_resets;
            if (!capped && objective(M, 0) > before + EPS) kept++;
            else restore(M, s);
            free(s);
        }
        for (int t = 0; t < ntried; t++) free(tried[t]);
        free(tried);
        for (int i = 0; i < nsets; i++) free(sets[i]);
        free(sets); free(lens);
    }
    return kept;
}

/* a piece a board can give up: its nodes by name, their points and materials, the loss */
typedef struct { int board, len, points; int *nodes; int64_t back[MAXCUR]; double loss; } Unit;
typedef struct { Unit *u; int n, cap; } Units;

static void unit_add(Model *M, Units *us, Board *b, const int *nodes, int len) {
    for (int i = 0; i < us->n; i++)
        if (us->u[i].len == len && !memcmp(us->u[i].nodes, nodes, (size_t)len * sizeof(int))) return;
    if (us->n == us->cap) {
        us->cap = us->cap ? us->cap * 2 : 64;
        us->u = realloc(us->u, (size_t)us->cap * sizeof(Unit));
    }
    Unit *u = &us->u[us->n++];
    u->board = b->index; u->len = len; u->points = 0;
    u->nodes = malloc((size_t)len * sizeof(int));
    memcpy(u->nodes, nodes, (size_t)len * sizeof(int));
    for (int c = 0; c < M->ncur; c++) u->back[c] = 0;
    for (int i = 0; i < len; i++) {
        u->points += b->pts[nodes[i]];
        for (int j = 0; j < b->mat_count[nodes[i]]; j++)
            u->back[M->mat_cur[b->mat_first[nodes[i]] + j]] += M->mat_q[b->mat_first[nodes[i]] + j];
    }
    u->loss = 0.0;
}

static void units_of(Model *M, Board *b, Units *us) {
    int gone[MAXN];
    leaves(b);
    /* the nodes it can give up alone, by name */
    for (int q = 0; q < b->n; q++) {
        int n = b->order[q], is_free = 0;
        if (n == b->root) continue;
        for (int i = 0; i < b->nfree; i++) if (b->freel[i] == n) { is_free = 1; break; }
        if (is_free) unit_add(M, us, b, &n, 1);
    }
    for (int q = 0; q < b->n; q++) {
        int n = b->order[q];
        if (!b->sel[n] || n == b->root || b->fix1[n]) continue;
        if (b->has_act && (b->cd[n] || b->prob[n])) continue;
        int len = hanging(b, n, 1, gone);
        if (len > 1) unit_add(M, us, b, gone, len);
    }
    for (int i = 0; i < us->n; i++) us->u[i].loss = -gain(M, b, us->u[i].nodes, us->u[i].len, -1.0);
}

typedef struct { double neg; int board, node, points, cur; int64_t over; } Want;
typedef struct { double score; int board; const Unit *unit; int local; } Option;

static int option_less(const Model *M, const Option *a, const Option *b) {
    if (a->score != b->score) return a->score < b->score;
    if (a->board != b->board) return M->b[a->board].crank < M->b[b->board].crank;
    return names_cmp(&M->b[a->board], a->unit->nodes, a->unit->len, b->unit->nodes, b->unit->len) < 0;
}

static int rebuild(Model *M) {
    int kept = 0;
    int prev[MAXN], targets[MAXN], path[MAXN];
    for (int pass = 0; pass < REBUILD_PASSES; pass++) {
        shadow_prices(M, M->lam, M->mu);
        M->lam_set = 1;
        Want *wants = NULL;
        int nw = 0, capw = 0;
        for (int i = 0; i < M->nb; i++) {
            Board *b = &M->b[i];
            int nt = paths(b, prev, targets);
            for (int t = 0; t < nt; t++) {
                int len = path_to(b, prev, targets[t], path);
                double g;
                if (!value_of(M, b, path, len, &g) || g <= EPS) continue;
                Short sh;
                short_of(M, b, path, len, &sh);
                int by_points = sh.points && !sh.n, by_one = !sh.points && sh.n == 1;
                if (!by_points && !by_one) continue;
                if (nw == capw) { capw = capw ? capw * 2 : 64; wants = realloc(wants, (size_t)capw * sizeof(Want)); }
                Want *w = &wants[nw++];
                w->neg = -g; w->board = i; w->node = targets[t];
                w->points = by_points ? sh.points : 0;
                w->cur = by_points ? -1 : sh.cur[0];
                w->over = by_points ? 0 : sh.over[0];
            }
        }
        /* the most valuable first, then by board and node name */
        for (int i = 1; i < nw; i++) {
            Want w = wants[i];
            int j = i;
            while (j > 0) {
                const Want *p = &wants[j - 1];
                int after;
                if (p->neg != w.neg) after = p->neg > w.neg;
                else if (p->board != w.board) after = M->b[p->board].crank > M->b[w.board].crank;
                else after = M->b[p->board].rank[p->node] > M->b[w.board].rank[w.node];
                if (!after) break;
                wants[j] = wants[j - 1]; j--;
            }
            wants[j] = w;
        }
        Units *units = calloc((size_t)M->nb + 1, sizeof(Units));
        uint8_t *have_units = calloc((size_t)M->nb + 1, 1);
        Option *found = NULL;
        int nf = 0, capf = 0;
        for (int wi = 0; wi < nw && wi < REBUILD_WANTS; wi++) {
            const Want *w = &wants[wi];
            double g = -w->neg;
            Option *options = NULL;
            int no = 0, capo = 0;
            for (int z = 0; z < (w->cur < 0 ? 1 : M->nb); z++) {
                int other = w->cur < 0 ? w->board : M->by_crank[z];
                if (!have_units[other]) { units_of(M, &M->b[other], &units[other]); have_units[other] = 1; }
                for (int i = 0; i < units[other].n; i++) {
                    const Unit *u = &units[other].u[i];
                    if (u->loss >= g - EPS) continue;
                    int covers = w->cur < 0 ? u->points >= w->points : u->back[w->cur] >= w->over;
                    if (!covers) continue;
                    if (no == capo) { capo = capo ? capo * 2 : 64; options = realloc(options, (size_t)capo * sizeof(Option)); }
                    options[no].score = u->loss - g; options[no].board = other; options[no].unit = u; options[no].local = w->cur < 0;
                    no++;
                }
            }
            for (int i = 1; i < no; i++) {
                Option o = options[i];
                int j = i;
                while (j > 0 && option_less(M, &o, &options[j - 1])) { options[j] = options[j - 1]; j--; }
                options[j] = o;
            }
            for (int i = 0; i < no && i < REBUILD_PER_WANT; i++) {
                int at = -1;
                for (int q = 0; q < nf; q++) if (found[q].unit == options[i].unit) { at = q; break; }
                if (at < 0) {
                    if (nf == capf) { capf = capf ? capf * 2 : 32; found = realloc(found, (size_t)capf * sizeof(Option)); }
                    found[nf++] = options[i];
                } else if (options[i].score < found[at].score) found[at] = options[i];
            }
            free(options);
        }
        for (int i = 1; i < nf; i++) {
            Option o = found[i];
            int j = i;
            while (j > 0 && option_less(M, &o, &found[j - 1])) { found[j] = found[j - 1]; j--; }
            found[j] = o;
        }
        int moved = 0;
        for (int i = 0; i < nf && i < REBUILD_TRIES; i++) {
            Board *b = &M->b[found[i].board];
            const Unit *u = found[i].unit;
            if (!subset_of(u->nodes, u->len, b->sel)) continue;
            uint8_t *s = snap(M);
            double before = objective(M, 0);
            put(M, b, u->nodes, u->len, -1);
            grow(M, found[i].local ? b->index : -1, 1);
            int capped = M->max_resets >= 0 && resets(M) > M->max_resets;
            if (!capped && objective(M, 0) > before + EPS) { kept++; moved = 1; }
            else restore(M, s);
            free(s);
        }
        for (int i = 0; i < M->nb; i++) {
            for (int q = 0; q < units[i].n; q++) free(units[i].u[q].nodes);
            free(units[i].u);
        }
        free(units); free(have_units); free(found); free(wants);
        if (!moved) break;
    }
    if (kept) grow(M, -1, 1);
    return kept;
}

/* ------------------------------------------------------------------ settling */
static int is_act(const Board *b, int n) {
    return b->has_act && (b->cd[n] || b->prob[n]);
}

/* a node of the account the board gave up and may take back (never an Act node) */
static int lost(const Board *b, int n) {
    return b->owned[n] && !b->sel[n] && !b->fix0[n] && !is_act(b, n);
}

static int crosses_act(const Board *b, const int *path, int len) {
    for (int i = 0; i < len; i++) if (is_act(b, path[i])) return 1;
    return 0;
}

/* whether everything else the board holds stays joined to the root without `n` */
static int alone(const Board *b, int n) {
    uint8_t seen[MAXN];
    int stack[MAXN], sp = 0, joined = 1, held = 0;
    memset(seen, 0, (size_t)b->n);
    seen[b->root] = 1; stack[sp++] = b->root;
    while (sp > 0) {
        int at = stack[--sp];
        for (int j = 0; j < b->adj_count[at]; j++) {
            int m = b->adj[b->adj_first[at] + j];
            if (m != n && b->sel[m] && !seen[m]) { seen[m] = 1; stack[sp++] = m; joined++; }
        }
    }
    for (int q = 0; q < b->n; q++) held += b->sel[q];
    return joined == held - 1;
}

/* a bought Act node for one of the account's that makes the same level */
static int swap_acts(Model *M, Board *b) {
    if (!b->has_act) return 0;
    int kept = 0, prev[MAXN], targets[MAXN], path[MAXN];
    for (int qy = 0; qy < b->n; qy++) {
        int y = b->order[qy];
        if (!(b->cd[y] || b->prob[y]) || !b->owned[y] || b->sel[y] || b->fix0[y]) continue;
        for (int qx = 0; qx < b->n; qx++) {
            int x = b->order[qx];
            if (!(b->cd[x] || b->prob[x]) || !b->sel[x] || b->owned[x] || b->fix1[x]) continue;
            if (b->cd[x] != b->cd[y] || (!b->cd[x] && b->rate[x] != b->rate[y])) continue;
            if (!alone(b, x)) continue;
            int k0, k1; double s0, s1;
            level_of(b, &k0, &s0);
            double before = objective(M, 0);
            int was = resets(M), len = 0;
            put(M, b, &x, 1, -1);
            paths(b, prev, targets);
            int ok = prev[y] >= 0 && b->worthy[y];
            if (ok) {
                len = path_to(b, prev, y, path);
                ok = !crosses_act(b, path, len - 1);
            }
            if (ok) {
                Short sh;
                short_of(M, b, path, len, &sh);
                ok = !sh.points && !sh.n;
            }
            if (ok) {
                put(M, b, path, len, 1);
                level_of(b, &k1, &s1);
                ok = k1 == k0 && s1 == s0 && resets(M) < was && objective(M, 0) >= before;
                if (!ok) put(M, b, path, len, -1);
            }
            if (ok) { kept++; break; }
            put(M, b, &x, 1, 1);
        }
    }
    return kept;
}

/* the nodes of the account the board gave up, bought back the cheapest way in points first,
 * each kept when the objective is not lower with it; no way crosses a node of `banned` */
static int take_back(Model *M, Board *b, const uint8_t *banned) {
    uint8_t skip[MAXN];
    int prev[MAXN], targets[MAXN], path[MAXN], best_path[MAXN], count = 0;
    if (banned) memcpy(skip, banned, (size_t)b->n);
    else memset(skip, 0, (size_t)b->n);
    for (;;) {
        int any = 0;
        for (int n = 0; n < b->n && !any; n++) any = lost(b, n) && !skip[n];
        if (!any) return count;
        paths_from(b, prev, targets, banned);
        int best = -1, best_points = 0, best_len = 0;
        for (int q = 0; q < b->n; q++) {
            int n = b->order[q];
            if (!lost(b, n) || skip[n] || prev[n] < 0 || !b->worthy[n]) continue;
            int len = path_to(b, prev, n, path);
            if (crosses_act(b, path, len)) continue;
            Short sh;
            short_of(M, b, path, len, &sh);
            if (sh.points || sh.n || gain(M, b, path, len, 1.0) < 0.0) continue;
            int points = 0;
            for (int i = 0; i < len; i++) points += b->pts[path[i]];
            if (best < 0 || points < best_points) {
                best = n; best_points = points; best_len = len;
                memcpy(best_path, path, (size_t)len * sizeof(int));
            }
        }
        if (best < 0) return count;
        double before = objective(M, 0);
        put(M, b, best_path, best_len, 1);
        if (objective(M, 0) >= before) count++;
        else { put(M, b, best_path, best_len, -1); skip[best] = 1; }
    }
}

static void units_free(Units *us) {
    for (int q = 0; q < us->n; q++) free(us->u[q].nodes);
    free(us->u);
    us->u = NULL; us->n = 0; us->cap = 0;
}

/* one piece of the board for more nodes of the account than it holds, on its points; the
 * pieces are those of the board as it stands, found again once a trade is kept (a node it
 * could give up alone may by then join another to the root); SETTLE_TRIES pieces in all */
static int trade(Model *M, Board *b) {
    int prev[MAXN], targets[MAXN], path[MAXN], wants[MAXN], kept = 0, tries = SETTLE_TRIES;
    uint8_t banned[MAXN];
    while (tries > 0) {
        int nw = 0, any = 0, traded = 0;
        for (int n = 0; n < b->n && !any; n++) any = lost(b, n);
        if (!any) break;
        paths(b, prev, targets);
        for (int q = 0; q < b->n; q++) {
            int n = b->order[q];
            if (!lost(b, n) || prev[n] < 0 || !b->worthy[n]) continue;
            int len = path_to(b, prev, n, path);
            if (crosses_act(b, path, len)) continue;
            Short sh;
            short_of(M, b, path, len, &sh);
            if (!sh.points || sh.n) continue;
            int points = 0;
            for (int i = 0; i < len; i++) points += b->pts[path[i]];
            wants[nw++] = points;
        }
        if (!nw) break;
        for (int i = 1; i < nw; i++) {
            int w = wants[i], j = i;
            while (j > 0 && wants[j - 1] > w) { wants[j] = wants[j - 1]; j--; }
            wants[j] = w;
        }
        int spare = b->budget - b->spent;
        Units us = {0};
        units_of(M, b, &us);
        int *pick = malloc((size_t)(us.n + 1) * sizeof(int)), np = 0;
        for (int i = 0; i < us.n; i++) {
            const Unit *u = &us.u[i];
            int room = spare + u->points, could = 0, own = 0;
            for (int w = 0; w < nw && wants[w] <= room; w++) { room -= wants[w]; could++; }
            for (int q = 0; q < u->len; q++) own += b->owned[u->nodes[q]];
            if (could > own) pick[np++] = i;
        }
        /* the least loss first, then the fewer points, then by name */
        for (int i = 1; i < np; i++) {
            int x = pick[i], j = i;
            while (j > 0) {
                const Unit *p = &us.u[pick[j - 1]], *u = &us.u[x];
                int after;
                if (p->loss != u->loss) after = p->loss > u->loss;
                else if (p->points != u->points) after = p->points > u->points;
                else after = names_cmp(b, p->nodes, p->len, u->nodes, u->len) > 0;
                if (!after) break;
                pick[j] = pick[j - 1]; j--;
            }
            pick[j] = x;
        }
        int limit = np < tries ? np : tries;
        for (int i = 0; i < limit && !traded; i++) {
            const Unit *u = &us.u[pick[i]];
            tries--;
            uint8_t *s = snap(M);
            double before = objective(M, 0);
            int was = resets(M);
            put(M, b, u->nodes, u->len, -1);
            memset(banned, 0, (size_t)b->n);
            for (int q = 0; q < u->len; q++) banned[u->nodes[q]] = 1;
            take_back(M, b, banned);
            if (resets(M) < was && objective(M, 0) >= before) { kept++; traded = 1; }
            else restore(M, s);
            free(s);
        }
        units_free(&us);
        free(pick);
        if (!traded) break;
    }
    return kept;
}

/* each board's pieces, held while the board and the capped terms stand */
typedef struct { Units us; long ver, cap_ver; int has; } UnitCache;

/* a bought piece of any board for a node of the account that lacks one material */
static int pay_back(Model *M, UnitCache *cache) {
    int kept = 0, prev[MAXN], targets[MAXN], path[MAXN];
    for (int bi = 0; bi < M->nb; bi++) {
        Board *b = &M->b[bi];
        for (int q = 0; q < b->n; q++) {
            int n = b->order[q];
            if (!lost(b, n)) continue;
            paths(b, prev, targets);
            if (prev[n] < 0 || !b->worthy[n]) continue;
            int len = path_to(b, prev, n, path);
            if (crosses_act(b, path, len)) continue;
            Short sh;
            short_of(M, b, path, len, &sh);
            if (sh.points || sh.n != 1) continue;
            int cur = sh.cur[0];
            int64_t over = sh.over[0];
            double g = gain(M, b, path, len, 1.0);
            Option *options = NULL;
            int no = 0, capo = 0;
            for (int z = 0; z < M->nb; z++) {
                int other = M->by_crank[z];
                Board *o = &M->b[other];
                UnitCache *c = &cache[other];
                if (!c->has || c->ver != o->ver || c->cap_ver != M->cap_ver) {
                    units_free(&c->us);
                    units_of(M, o, &c->us);
                    c->has = 1; c->ver = o->ver; c->cap_ver = M->cap_ver;
                }
                for (int i = 0; i < c->us.n; i++) {
                    const Unit *u = &c->us.u[i];
                    if (u->back[cur] < over || !(u->loss <= g)) continue;
                    int own = 0;
                    for (int x = 0; x < u->len && !own; x++) own = o->owned[u->nodes[x]];
                    if (own) continue;
                    if (no == capo) { capo = capo ? capo * 2 : 64; options = realloc(options, (size_t)capo * sizeof(Option)); }
                    options[no].score = u->loss; options[no].board = other; options[no].unit = u; options[no].local = 0;
                    no++;
                }
            }
            for (int i = 1; i < no; i++) {
                Option o = options[i];
                int j = i;
                while (j > 0 && option_less(M, &o, &options[j - 1])) { options[j] = options[j - 1]; j--; }
                options[j] = o;
            }
            for (int i = 0; i < no && i < SETTLE_PIECES; i++) {
                Board *o = &M->b[options[i].board];
                const Unit *u = options[i].unit;
                uint8_t *s = snap(M);
                double before = objective(M, 0);
                int was = resets(M);
                put(M, o, u->nodes, u->len, -1);
                /* the way again: the piece may have been on it, or next to it */
                paths(b, prev, targets);
                int ok = prev[n] >= 0 && b->worthy[n];
                if (ok) {
                    len = path_to(b, prev, n, path);
                    ok = !crosses_act(b, path, len);
                }
                if (ok) {
                    short_of(M, b, path, len, &sh);
                    ok = !sh.points && !sh.n;
                }
                if (ok) {
                    put(M, b, path, len, 1);
                    ok = resets(M) < was && objective(M, 0) >= before;
                }
                if (ok) kept++;
                else restore(M, s);
                free(s);
                if (ok) break;
            }
            free(options);
        }
    }
    return kept;
}

/* the nodes of the account the plan gave up for nothing, taken back: every move is kept only
 * when the plan then resets fewer nodes at an objective that is not lower, compared exactly */
static int settle(Model *M) {
    int kept = 0;
    UnitCache *cache = calloc((size_t)M->nb + 1, sizeof(UnitCache));
    for (int pass = 0; pass < SETTLE_PASSES; pass++) {
        int moved = 0;
        for (int i = 0; i < M->nb; i++) {
            Board *b = &M->b[i];
            moved += swap_acts(M, b);
            moved += take_back(M, b, NULL);
            moved += trade(M, b);
        }
        moved += pay_back(M, cache);
        if (!moved) break;
        kept += moved;
    }
    for (int i = 0; i < M->nb; i++) units_free(&cache[i].us);
    free(cache);
    return kept;
}

/* ------------------------------------------------------------------ Act levels */
static void clear_board(Model *M, Board *b) {
    int list[MAXN], len = 0;
    for (int q = 0; q < b->n; q++) { int n = b->order[q]; if (b->sel[n] && !b->fix1[n]) list[len++] = n; }
    put(M, b, list, len, -1);
}

static int buy(Model *M, Board *b, const int *path, int len) {
    Short sh;
    short_of(M, b, path, len, &sh);
    if (sh.points || sh.n) return 0;
    put(M, b, path, len, 1);
    return 1;
}

static int cds_held(const Board *b) {
    int count = 0;
    for (int i = 0; i < b->ncds; i++) count += b->sel[b->cds[i]];
    return count;
}

static void drop_new(Model *M, Board *b, const uint8_t *was) {
    int list[MAXN], len = 0;
    for (int q = 0; q < b->n; q++) { int n = b->order[q]; if (b->sel[n] && !was[n]) list[len++] = n; }
    put(M, b, list, len, -1);
}

typedef struct { int len, liked; int nodes[24]; } Subset;

static int build_level(Model *M, Board *b, int count, const uint8_t *like) {
    int prev[MAXN], targets[MAXN], path[MAXN], best_path[MAXN];
    clear_board(M, b);
    int mine = 0;
    if (like) for (int i = 0; i < b->ncds; i++) mine += like[b->cds[i]];
    const uint8_t *want = (like && mine == count) ? like : NULL;
    while (cds_held(b) < count) {
        int held = cds_held(b), have = 0, best_pts = 0, best_n = -1, best_len = 0;
        int nt = paths(b, prev, targets);
        for (int t = 0; t < nt; t++) {
            int n = targets[t];
            if (!b->cd[n] || (want && !want[n])) continue;
            int len = path_to(b, prev, n, path), crossed = 0, off = 0, sum = 0;
            for (int q = 0; q < len; q++) {
                if (b->cd[path[q]]) { crossed++; if (want && !want[path[q]]) off = 1; }
                sum += b->pts[path[q]];
            }
            if (held + crossed > count || off) continue;
            if (!have || sum < best_pts || (sum == best_pts && b->rank[n] < b->rank[best_n])) {
                have = 1; best_pts = sum; best_n = n; best_len = len;
                memcpy(best_path, path, (size_t)len * sizeof(int));
            }
        }
        if (!have) return 0;
        if (!buy(M, b, best_path, best_len)) return 0;
    }
    if (cds_held(b) != count) return 0;
    if (level_in_table(b)) return 1;
    int k; double have_sum;
    level_of(b, &k, &have_sum);
    /* the rate sums the table holds at this count above the present one, ascending */
    double sums[256];
    int ns = 0;
    for (int i = 0; i < b->nlevels; i++) {
        if (b->levels[i].cd_count != count || !(b->levels[i].rate_sum > have_sum)) continue;
        double s = b->levels[i].rate_sum;
        int dup = 0;
        for (int q = 0; q < ns; q++) if (sums[q] == s) dup = 1;
        if (!dup && ns < 256) sums[ns++] = s;
    }
    for (int i = 1; i < ns; i++) { double s = sums[i]; int j = i; while (j > 0 && sums[j - 1] > s) { sums[j] = sums[j - 1]; j--; } sums[j] = s; }
    int names[24], nn = 0;
    for (int q = 0; q < b->n; q++) { int n = b->order[q]; if (b->prob[n] && !b->sel[n] && nn < 24) names[nn++] = n; }
    uint8_t *was = malloc((size_t)b->n + 1);
    memcpy(was, b->sel, (size_t)b->n);
    for (int si = 0; si < ns; si++) {
        double s = sums[si];
        Subset *subsets = NULL;
        int nsub = 0, capsub = 0;
        /* every subset of the rate nodes that makes this sum: by size, then in name order */
        for (int r = 1; r <= nn; r++) {
            int pick[24];
            for (int i = 0; i < r; i++) pick[i] = i;
            for (;;) {
                double t = 0.0;
                for (int i = 0; i < r; i++) t += b->rate[names[pick[i]]];
                if (have_sum + t == s) {
                    if (nsub == capsub) { capsub = capsub ? capsub * 2 : 16; subsets = realloc(subsets, (size_t)capsub * sizeof(Subset)); }
                    Subset *x = &subsets[nsub++];
                    x->len = r; x->liked = 0;
                    for (int i = 0; i < r; i++) { x->nodes[i] = names[pick[i]]; if (like && like[names[pick[i]]]) x->liked++; }
                }
                int i = r - 1;
                while (i >= 0 && pick[i] == nn - r + i) i--;
                if (i < 0) break;
                pick[i]++;
                for (int j = i + 1; j < r; j++) pick[j] = pick[j - 1] + 1;
            }
        }
        if (like) {
            for (int i = 1; i < nsub; i++) {
                Subset x = subsets[i];
                int j = i;
                while (j > 0) {
                    const Subset *p = &subsets[j - 1];
                    int after;
                    if (p->liked != x.liked) after = p->liked < x.liked;
                    else if (p->len != x.len) after = p->len > x.len;
                    else after = names_cmp(b, p->nodes, p->len, x.nodes, x.len) > 0;
                    if (!after) break;
                    subsets[j] = subsets[j - 1]; j--;
                }
                subsets[j] = x;
            }
        }
        for (int i = 0; i < nsub && i < 8; i++) {
            int ok = 1;
            for (int q = 0; q < subsets[i].len && ok; q++) {
                int n = subsets[i].nodes[q];
                if (b->sel[n]) continue;
                paths(b, prev, targets);
                if (prev[n] < 0) { ok = 0; break; }
                int len = path_to(b, prev, n, path), crosses = 0;
                for (int z = 0; z < len; z++) if (b->cd[path[z]]) crosses = 1;
                if (crosses || !buy(M, b, path, len)) ok = 0;
            }
            if (ok && level_in_table(b)) { free(subsets); free(was); return 1; }
            drop_new(M, b, was);
        }
        free(subsets);
    }
    free(was);
    return 0;
}

static void choose_levels(Model *M, int repair) {
    for (int bi = 0; bi < M->nb; bi++) {
        Board *b = &M->b[bi];
        if (!b->has_act) continue;
        int counts[256], nc = 0;
        for (int i = 0; i < b->nlevels; i++) {
            int k = b->levels[i].cd_count, dup = 0;
            for (int q = 0; q < nc; q++) if (counts[q] == k) dup = 1;
            if (!dup && nc < 256) counts[nc++] = k;
        }
        for (int i = 1; i < nc; i++) { int k = counts[i], j = i; while (j > 0 && counts[j - 1] > k) { counts[j] = counts[j - 1]; j--; } counts[j] = k; }
        int now_k; double now_s;
        level_of(b, &now_k, &now_s);
        int in_table = level_in_table(b);
        if (in_table && (repair || nc == 1)) continue;
        uint8_t *best = NULL;
        double best_value = 0.0;
        if (in_table) { best_value = objective(M, 1); best = snap(M); }
        for (int ci = 0; ci < nc; ci++) {
            int count = counts[ci];
            if (best && count == now_k) continue;
            uint8_t *s = snap(M);
            if (build_level(M, b, count, b->has_like ? b->like : NULL)) {
                b->held = 1;
                grow(M, b->index, 1);
                b->held = 0;
                double value = objective(M, 1);
                int capped = M->max_resets >= 0 && resets(M) > M->max_resets;
                if (level_in_table(b) && !capped && (!best || value > best_value + EPS)) {
                    free(best);
                    best = snap(M); best_value = value;
                }
            }
            restore(M, s);
            free(s);
        }
        if (best) { restore(M, best); free(best); }
    }
}

/* ------------------------------------------------------------------ starts */
enum { S_OWNED, S_BARE, S_WARM, S_EMPTY };

static int start(Model *M, int kind, const uint8_t *warm) {
    int list[MAXN];
    for (int i = 0; i < M->nb; i++) {
        Board *b = &M->b[i];
        clear_board(M, b);
        int len = 0;
        for (int q = 0; q < b->n; q++) {
            int n = b->order[q], in;
            if (kind == S_WARM && b->in_warm) in = warm[M->start[i] + n] && n != b->root && !b->fix0[n];
            else if (b->view[b->root].flags & F_FIRST) {
                /* Fixed levels: the funded account start or just the required paths. */
                int empty = kind == S_EMPTY || (kind == S_BARE && b->team);
                in = b->view[n].flags & (empty ? F_ACT_PATH : F_FIRST);
            }
            else if (kind == S_EMPTY || (kind == S_BARE && b->team)) in = 0;
            else in = b->owned[n] && !b->fix0[n];
            if (in && !b->sel[n] && n != b->root) list[len++] = n;
        }
        put(M, b, list, len, 1);
        len = 0;
        for (int q = 0; q < b->n; q++) { int n = b->order[q]; if (b->fix1[n] && !b->sel[n]) list[len++] = n; }
        put(M, b, list, len, 1);
    }
    return M->max_resets < 0 || resets(M) <= M->max_resets;
}

static void load(Model *M, const uint8_t *nodes) {
    int list[MAXN];
    for (int i = 0; i < M->nb; i++) {
        Board *b = &M->b[i];
        clear_board(M, b);
        int len = 0;
        for (int n = 0; n < b->n; n++) if (nodes[M->start[i] + n] && !b->sel[n]) list[len++] = n;
        put(M, b, list, len, 1);
    }
}

typedef struct { double value; int kind; uint8_t *sel; } Found;

static void keep(Model *M, Found *found, int *nfound, int kind) {
    double value = objective(M, 0);
    if (!(value > -HUGE_VAL) || *nfound >= MAXFOUND) return;
    found[*nfound].value = value;
    found[*nfound].kind = kind;
    found[*nfound].sel = snap(M);
    (*nfound)++;
}

/* by value, highest first; equal values keep their order */
static void sort_found(Found *found, int n) {
    for (int i = 1; i < n; i++) {
        Found f = found[i];
        int j = i;
        while (j > 0 && found[j - 1].value < f.value) { found[j] = found[j - 1]; j--; }
        found[j] = f;
    }
}

enum { FIX_ACT_PATH = 2 }; /* temporary fix1 mark distinct from the request's 0/1 */

static void construct(Model *M, int repair, int reserve) {
    /* Protect paid paths while members rebid for optional purchases. */
    if (reserve) for (int i = 0; i < M->nb; i++) {
        Board *b = &M->b[i];
        if (!b->has_act || !(b->view[b->root].flags & F_FIRST)) continue;
        for (int n = 0; n < b->n; n++)
            if (!b->fix1[n] && (b->view[n].flags & F_ACT_PATH)) b->fix1[n] = FIX_ACT_PATH;
    }
    grow(M, -1, 1);
    if (reserve) for (int i = 0; i < M->nb; i++) {
        Board *b = &M->b[i];
        if (!b->has_act || !memchr(b->fix1, FIX_ACT_PATH, (size_t)b->n)) continue;
        clear_board(M, b);
        grow(M, i, 1);
        for (int n = 0; n < b->n; n++) if (b->fix1[n] == FIX_ACT_PATH) b->fix1[n] = 0;
        b->ver++; /* recompute refundable leaves after releasing the paths */
    }
    choose_levels(M, repair);
    grow(M, -1, 1);
}

/* ------------------------------------------------------------------ searching */
/* A fixed sequence of numbers in [0, 1): the same plan whatever runs beside it. */
static uint32_t dice_step(uint32_t *state) {
    *state = *state * 1664525u + 1013904223u;
    return *state >> 8;
}
static double dice(uint32_t *state) { return (double)dice_step(state) / 16777216.0; }

/* The plan there is among the best distinct ones of the tries, by value, the earlier first. */
static void near_add(const Model *M, Found *near, int *nnear, double value) {
    int at = *nnear;
    while (at > 0 && near[at - 1].value < value) at--;
    if (at == SEARCH_NEAR) return;
    uint8_t *sel = snap(M);
    for (int i = 0; i < *nnear; i++)
        if (near[i].value == value && !memcmp(near[i].sel, sel, (size_t)M->total_nodes)) { free(sel); return; }
    if (*nnear == SEARCH_NEAR) free(near[--*nnear].sel);
    for (int i = *nnear; i > at; i--) near[i] = near[i - 1];
    near[at] = (Found){value, K_NEAR, sel};
    ++*nnear;
}

/* `path` on the board, paid already, and what is left over spent, the nodes the board gave up for it
 * out of reach meanwhile (the best use of what is left over is often to buy them back); whether the
 * plan is then better than `s` (its objective `before`), which comes back when it is not. */
static int forced(Model *M, Board *b, const int *path, int len, double g, const uint8_t *s, double before) {
    int gone[MAXN], ng = 0;
    const uint8_t *was = s + M->start[b->index];
    put(M, b, path, len, 1);
    for (int n = 0; n < b->n; n++) if (was[n] && !b->sel[n] && !b->fix0[n]) { b->fix0[n] = 1; gone[ng++] = n; }
    grow(M, b->index, 1);
    if (objective(M, 0) > before - FORCE_WHOLE * g) grow(M, -1, 1);
    for (int i = 0; i < ng; i++) b->fix0[gone[i]] = 0;
    int capped = M->max_resets >= 0 && resets(M) > M->max_resets;
    if (!capped && objective(M, 0) > before + EPS) return 1;
    restore(M, s);
    return 0;
}

/* Take off the board the nodes it can give up alone that together cover `points` and lose the least,
 * when that is less than `limit`: whether the path can then be paid. What it took stays off when the
 * answer is no. */
static int cover(Model *M, Board *b, const int *path, int len, int points, double limit) {
    if (points > FORCE_POINTS) return 0;
    uint8_t keep[MAXN];
    memset(keep, 0, (size_t)b->n);
    for (int i = 0; i < len; i++) {
        keep[path[i]] = 1;
        for (int j = 0; j < b->adj_count[path[i]]; j++) {
            int m = b->adj[b->adj_first[path[i]] + j];
            if (b->sel[m]) keep[m] = 1;
        }
    }
    int nodes[MAXN], nn = 0;
    uint32_t took[MAXN];
    double best[FORCE_POINTS + 1];
    best[0] = 0.0;
    for (int j = 1; j <= points; j++) best[j] = HUGE_VAL;
    leaves(b);
    for (int i = 0; i < b->nfree; i++) {
        int n = b->freel[i];
        if (keep[n] || !b->pts[n]) continue;
        double loss = -gain(M, b, &n, 1, -1.0);
        uint32_t row = 0;
        for (int j = points; j > 0; j--) {
            double total = best[j > b->pts[n] ? j - b->pts[n] : 0] + loss;
            if (total < best[j]) { best[j] = total; row |= 1u << j; }
        }
        nodes[nn] = n;
        took[nn++] = row;
    }
    if (!(best[points] < limit)) return 0;
    for (int i = nn - 1, j = points; i >= 0; i--) {
        if (!(took[i] >> j & 1u)) continue;
        int n = nodes[i], free_to_go = 0;
        j = j > b->pts[n] ? j - b->pts[n] : 0;
        /* two nodes that may go alone may hold the board together between them */
        leaves(b);
        for (int q = 0; q < b->nfree; q++) if (b->freel[q] == n) free_to_go = 1;
        if (!free_to_go) return 0;
        put(M, b, &n, 1, -1);
    }
    Short sh;
    short_of(M, b, path, len, &sh);
    return !sh.points && !sh.n;
}

static void units_free(Units *us);

/* Every path a team board wants and cannot pay bought all the same, its funding allowed to lose a
 * little more than the path adds, and what is left over spent: kept when the objective is higher.
 * Paid by the nodes `fund` gives up, then by those that cover its points losing the least, then by one
 * piece of the board that covers them. */
static int force(Model *M) {
    int prev[MAXN], targets[MAXN], path[MAXN], touched[256], kept = 0;
    uint8_t tried[MAXN];
    for (int pass = 0; pass < FORCE_PASSES; pass++) {
        int moved = 0;
        shadow_prices(M, M->lam, M->mu);
        M->lam_set = 1;
        for (int i = 0; i < M->nb; i++) {
            Board *b = &M->b[i];
            if (!b->team) continue;
            memset(tried, 0, (size_t)b->n);
            for (int again = 1; again;) {
                again = 0;
                int nt = paths(b, prev, targets);
                Units us = {0};
                int have = 0;
                for (int t = 0; t < nt; t++) {
                    int n = targets[t];
                    if (tried[n]) continue;
                    tried[n] = 1;
                    int len = path_to(b, prev, n, path);
                    double g;
                    if (!value_of(M, b, path, len, &g) || g <= EPS) continue;
                    Short sh;
                    short_of(M, b, path, len, &sh);
                    if (!sh.points && !sh.n) continue;
                    int lacks = sh.points, only_points = sh.points && !sh.n;
                    uint8_t *s = snap(M);
                    double before = objective(M, 0);
                    int better = 0;
                    if (fund(M, b, path, len, FORCE_LOSS * g, &sh, touched) >= 0)
                        better = forced(M, b, path, len, g, s, before);
                    if (!better && only_points) {
                        if (cover(M, b, path, len, lacks, FORCE_LOSS * g)) better = forced(M, b, path, len, g, s, before);
                        else restore(M, s);
                    }
                    if (!better && only_points) {
                        if (!have) { units_of(M, b, &us); have = 1; }
                        int pick[FORCE_UNITS], np = 0;
                        for (int u = 0; u < us.n; u++) {
                            const Unit *x = &us.u[u];
                            if (x->points < lacks || x->loss >= FORCE_LOSS * g) continue;
                            int j = np < FORCE_UNITS ? np++ : FORCE_UNITS;
                            while (j > 0) {
                                const Unit *y = &us.u[pick[j - 1]];
                                if (!(x->loss < y->loss || (x->loss == y->loss &&
                                      names_cmp(b, x->nodes, x->len, y->nodes, y->len) < 0))) break;
                                if (j < FORCE_UNITS) pick[j] = pick[j - 1];
                                j--;
                            }
                            if (j < FORCE_UNITS) pick[j] = u;
                        }
                        for (int q = 0; q < np && !better; q++) {
                            const Unit *x = &us.u[pick[q]];
                            put(M, b, x->nodes, x->len, -1);
                            /* the way may have hung from the piece, or shared a node with it */
                            int joined = 0;
                            for (int j = 0; j < b->adj_count[path[0]]; j++)
                                if (b->sel[b->adj[b->adj_first[path[0]] + j]]) joined = 1;
                            short_of(M, b, path, len, &sh);
                            if (joined && !sh.points && !sh.n) better = forced(M, b, path, len, g, s, before);
                            else restore(M, s);
                        }
                    }
                    free(s);
                    if (better) { kept++; moved = 1; again = 1; break; }
                }
                units_free(&us);
            }
        }
        if (!moved) break;
    }
    M->lam_set = 0;
    for (int i = 0; i < M->nb; i++) M->mu[i] = 0.0;
    return kept;
}

/* The boards cleared in part and bought again on shadow prices moved a little, `tries` times from
 * the best plan so far; a try is kept when the objective is higher. `near`: the best plans of the
 * tries, kept or not. */
static int search(Model *M, int tries, uint32_t seed, Found *near, int *nnear) {
    double *lam = calloc((size_t)M->ncur + 1, 8), *mu = calloc((size_t)M->nb + 1, 8);
    int kept = force(M), fresh = 1, list[MAXN];
    uint8_t *best = snap(M);
    double value = objective(M, 0);
    uint32_t state = seed;
    for (int t = 0; t < tries; t++) {
        if (fresh) { shadow_prices(M, lam, mu); fresh = 0; }
        double wide = t % 3 == 2 ? 0.6 : 0.25;
        for (int c = 0; c < M->ncur; c++) M->lam[c] = lam[c] * (1.0 - wide + 2.0 * wide * dice(&state));
        for (int i = 0; i < M->nb; i++) M->mu[i] = mu[i] * (1.0 - wide + 2.0 * wide * dice(&state));
        M->lam_set = 1;
        if (t % 3 == 1 && M->ncap) {
            /* one capped term's nodes off every board, to be covered again */
            uint32_t c = (uint32_t)(dice(&state) * M->ncap);
            for (int i = 0; i < M->nb; i++) {
                Board *b = &M->b[i];
                for (int q = 0; q < b->n; q++) {
                    int n = b->order[q], in = 0;
                    if (!b->sel[n]) continue;
                    for (int j = 0; j < b->mem_count[n]; j++) if (M->mem[b->mem_first[n] + j].cap == c) in = 1;
                    if (!in) continue;
                    int len = hanging(b, n, 1, list);
                    if (len > 0) put(M, b, list, len, -1);
                }
            }
        }
        double share = t % 3 == 1 && M->ncap ? 0.0 : t % 4 == 3 ? 1.0 : 0.1 + 0.4 * dice(&state);
        for (int i = 0; i < M->nb; i++) {
            Board *b = &M->b[i];
            if (dice(&state) >= share) continue;
            int len = 0;
            for (int q = 0; q < b->n; q++) {
                int n = b->order[q];
                if (b->sel[n] && !b->fix1[n] && n != b->root && !(b->has_act && t % 2)) list[len++] = n;
            }
            put(M, b, list, len, -1);
        }
        grow(M, -1, 1);
        int off = 0;
        for (int i = 0; i < M->nb; i++) if (M->b[i].has_act && !level_in_table(&M->b[i])) off = 1;
        if (off) { choose_levels(M, 1); grow(M, -1, 1); }
        double now = objective(M, 0);
        int capped = M->max_resets >= 0 && resets(M) > M->max_resets;
        if (!capped && now > -HUGE_VAL) near_add(M, near, nnear, now);
        if (!capped && now > value + EPS) {
            free(best);
            best = snap(M);
            value = now;
            kept++;
            fresh = 1;
        } else restore(M, best);
    }
    M->lam_set = 0;
    for (int i = 0; i < M->nb; i++) M->mu[i] = 0.0;
    if (kept) kept += force(M);
    free(best); free(lam); free(mu);
    return kept;
}

/* ------------------------------------------------------------------ entry */
static int in_span(const HbSpan *s, size_t size, uint32_t bytes) {
    return (uint64_t)s->offset + (uint64_t)s->count * size <= bytes;
}

/* ranks of the names at offsets `names[0..n)` by their strings (the producer writes each
 * distinct name once, so one offset is one name): `rank_of[i]` for each; how many names */
static int ranks(const char *pool, uint32_t pool_bytes, const uint32_t *names, int n, int *rank_of) {
    int *slot = malloc((size_t)(pool_bytes ? pool_bytes : 1) * sizeof(int));
    uint32_t *sorted = malloc((size_t)(n ? n : 1) * sizeof(uint32_t));
    int ns = 0;
    for (uint32_t i = 0; i < pool_bytes; i++) slot[i] = -1;
    for (int i = 0; i < n; i++)
        if (names[i] < pool_bytes && slot[names[i]] < 0) { slot[names[i]] = 0; sorted[ns++] = names[i]; }
    for (int gap = ns / 2; gap > 0; gap /= 2)
        for (int i = gap; i < ns; i++) {
            uint32_t x = sorted[i];
            int j = i;
            while (j >= gap && strcmp(pool + sorted[j - gap], pool + x) > 0) { sorted[j] = sorted[j - gap]; j -= gap; }
            sorted[j] = x;
        }
    for (int j = 0; j < ns; j++) slot[sorted[j]] = j;
    for (int i = 0; i < n; i++) rank_of[i] = names[i] < pool_bytes ? slot[names[i]] : 0;
    free(slot); free(sorted);
    return ns;
}

#ifdef _WIN32
__declspec(dllexport)
#endif
int hb_plan_fast(
    const uint8_t *catalog_bytes, const uint8_t *request_bytes,
    const uint8_t *warm,          /* one byte per request node: in the warm plan; or NULL */
    const uint8_t *warm_boards,   /* one byte per request board: the warm plan names it */
    int32_t infinite_wallet, int32_t flags,   /* 1 reprice, 2 relocate, 4 rebuild, 8 settle */
    int32_t tries,                /* how many times the best plan is bought again in part (0: never) */
    int32_t seed,                 /* the fixed sequence of numbers they are chosen by */
    uint8_t *out_sel, double *out_value, int32_t *out_kind, int32_t max_found,
    int32_t *trace, int32_t trace_cap, int32_t *trace_len)
{
    const HbCatalog *cat = (const HbCatalog *)catalog_bytes;
    const HbRequest *req = (const HbRequest *)request_bytes;
    if (cat->magic != 0x31434248u || req->magic != 0x31504248u || cat->version != 1 || req->version != 1) return -1;
    if (memcmp(cat->generation, req->catalog_generation, 32)) return -2;
    if (!in_span(&cat->boards, sizeof(HbBoard), cat->bytes) || !in_span(&cat->nodes, sizeof(HbNode), cat->bytes) ||
        !in_span(&cat->neighbours, 4, cat->bytes) || !in_span(&cat->node_costs, 4, cat->bytes) ||
        !in_span(&cat->currencies, 4, cat->bytes) || !in_span(&cat->strings, 1, cat->bytes) ||
        !in_span(&req->boards, sizeof(HbBoardView), req->bytes) || !in_span(&req->nodes, sizeof(HbNodeView), req->bytes) ||
        !in_span(&req->wallet, 8, req->bytes) || !in_span(&req->caps, sizeof(HbCap), req->bytes) ||
        !in_span(&req->memberships, sizeof(HbMembership), req->bytes) || !in_span(&req->levels, sizeof(HbLevel), req->bytes))
        return -3;
    const HbBoard *cboards = (const HbBoard *)(catalog_bytes + cat->boards.offset);
    const HbNode *cnodes = (const HbNode *)(catalog_bytes + cat->nodes.offset);
    const uint32_t *cneigh = (const uint32_t *)(catalog_bytes + cat->neighbours.offset);
    const int32_t *ccosts = (const int32_t *)(catalog_bytes + cat->node_costs.offset);
    const char *pool = (const char *)(catalog_bytes + cat->strings.offset);
    const HbBoardView *views = (const HbBoardView *)(request_bytes + req->boards.offset);
    const HbNodeView *nviews = (const HbNodeView *)(request_bytes + req->nodes.offset);
    const int64_t *wallet = (const int64_t *)(request_bytes + req->wallet.offset);
    const HbCap *caps = (const HbCap *)(request_bytes + req->caps.offset);
    const HbLevel *levels = (const HbLevel *)(request_bytes + req->levels.offset);

    Model model = {0}, *M = &model;
    M->nb = (int)req->boards.count;
    M->ncur = (int)cat->currencies.count;
    M->ncap = (int)req->caps.count;
    M->total_nodes = (int)req->nodes.count;
    M->max_resets = req->max_resets;
    M->infinite = infinite_wallet != 0;
    M->mem = (const HbMembership *)(request_bytes + req->memberships.offset);
    M->trace = trace; M->trace_cap = trace_cap; M->trace_len = 0;
    if (M->ncur > MAXCUR || (!M->infinite && (int)req->wallet.count < M->ncur)) return -4;
    M->b = take(M, (size_t)M->nb * sizeof(Board));
    M->start = take(M, (size_t)M->nb * sizeof(int));
    M->by_crank = take(M, (size_t)M->nb * sizeof(int));
    M->wallet = take(M, (size_t)M->ncur * 8);
    M->used = take(M, (size_t)M->ncur * 8);
    M->slope = take(M, (size_t)M->ncap * 8); M->cap = take(M, (size_t)M->ncap * 8); M->total = take(M, (size_t)M->ncap * 8);
    M->lam = take(M, (size_t)M->ncur * 8); M->mu = take(M, (size_t)M->nb * 8);
    M->rates = take(M, (size_t)M->ncur * 8); M->rates_has = take(M, (size_t)M->ncur);
    if (M->failed) { release(M); return -5; }
    M->rates_ver = -1;
    for (int c = 0; c < M->ncur; c++) M->wallet[c] = M->infinite ? 0 : wallet[c];
    for (int i = 0; i < M->ncap; i++) { M->slope[i] = caps[i].slope; M->cap[i] = caps[i].cap; M->total[i] = 0.0; }

    /* names: one rank for every distinct node name, one for every board name */
    uint32_t *node_names = malloc((size_t)(M->total_nodes ? M->total_nodes : 1) * 4);
    int *node_rank = malloc((size_t)(M->total_nodes ? M->total_nodes : 1) * sizeof(int));
    uint32_t *board_names = malloc((size_t)(M->nb ? M->nb : 1) * 4);
    int *board_rank = malloc((size_t)(M->nb ? M->nb : 1) * sizeof(int));
    for (int i = 0; i < M->total_nodes; i++) node_names[i] = cnodes[nviews[i].node].name;
    M->nrank = ranks(pool, cat->strings.count, node_names, M->total_nodes, node_rank);
    for (int i = 0; i < M->nb; i++) board_names[i] = cboards[views[i].board].name;
    ranks(pool, cat->strings.count, board_names, M->nb, board_rank);
    for (int i = 0; i < M->nb; i++) M->by_crank[board_rank[i]] = i;

    int nmat = 0;
    for (int i = 0; i < M->total_nodes; i++) if (!(nviews[i].flags & F_FREE)) nmat += M->ncur;
    M->mat_cur = take(M, (size_t)(nmat + 1) * sizeof(int));
    M->mat_q = take(M, (size_t)(nmat + 1) * sizeof(int));
    nmat = 0;
    int bad = 0;
    for (int i = 0; i < M->nb && !M->failed; i++) {
        Board *b = &M->b[i];
        const HbBoardView *v = &views[i];
        const HbBoard *cb = &cboards[v->board];
        int n = (int)v->node_count;
        if (n > MAXN || n <= 0) { bad = 1; break; }
        b->n = n; b->index = i; b->team = (int)v->team; b->budget = v->budget; b->crank = board_rank[i];
        M->start[i] = (int)v->first_node;
        b->pts = take(M, (size_t)n * sizeof(int)); b->rank = take(M, (size_t)n * sizeof(int));
        b->by_rank = take(M, (size_t)(M->nrank + 1) * sizeof(int)); b->order = take(M, (size_t)n * sizeof(int));
        b->adj_first = take(M, (size_t)n * sizeof(int)); b->adj_count = take(M, (size_t)n * sizeof(int));
        b->mat_first = take(M, (size_t)n * sizeof(int)); b->mat_count = take(M, (size_t)n * sizeof(int));
        b->owned = take(M, (size_t)n); b->fix0 = take(M, (size_t)n); b->fix1 = take(M, (size_t)n);
        b->worthy = take(M, (size_t)n); b->cd = take(M, (size_t)n); b->prob = take(M, (size_t)n);
        b->coef = take(M, (size_t)n * 8); b->rate = take(M, (size_t)n * 8);
        b->mem_first = take(M, (size_t)n * sizeof(int)); b->mem_count = take(M, (size_t)n * sizeof(int));
        b->cds = take(M, (size_t)n * sizeof(int)); b->probs = take(M, (size_t)n * sizeof(int));
        b->sel = take(M, (size_t)n); b->freel = take(M, (size_t)n * sizeof(int));
        b->refund_rate = take(M, (size_t)M->ncur * 8); b->refund_node = take(M, (size_t)M->ncur * sizeof(int));
        b->refund_has = take(M, (size_t)M->ncur);
        b->g_prev = take(M, (size_t)n * sizeof(int)); b->blocked = take(M, (size_t)n); b->like = take(M, (size_t)n);
        if (M->failed) break;
        b->free_ver = -1; b->root = -1;
        b->view = nviews + v->first_node;
        for (int r = 0; r <= M->nrank; r++) b->by_rank[r] = -1;
        /* the global ids of this view's nodes, to filter the catalog's neighbours */
        int nedges = 0;
        for (int q = 0; q < n; q++) {
            const HbNodeView *nv = &nviews[v->first_node + q];
            const HbNode *cn = &cnodes[nv->node];
            b->pts[q] = cn->points;
            b->rank[q] = node_rank[v->first_node + q];
            b->by_rank[b->rank[q]] = q;
            b->owned[q] = !!(nv->flags & F_OWNED); b->fix0[q] = !!(nv->flags & F_FIX0); b->fix1[q] = !!(nv->flags & F_FIX1);
            b->worthy[q] = !!(nv->flags & F_WORTHY); b->cd[q] = !!(nv->flags & F_CD); b->prob[q] = !!(nv->flags & F_PROB);
            b->coef[q] = nv->coefficient; b->rate[q] = nv->act_rate;
            b->mem_first[q] = (int)nv->first_membership; b->mem_count[q] = (int)nv->membership_count;
            if (nv->node == cb->root_node) b->root = q;
            b->mat_first[q] = nmat;
            if (!(nv->flags & F_FREE))
                for (int c = 0; c < M->ncur; c++) {
                    int32_t cost_q = ccosts[cn->first_cost + c];
                    if (cost_q) { M->mat_cur[nmat] = c; M->mat_q[nmat] = cost_q; nmat++; }
                }
            b->mat_count[q] = nmat - b->mat_first[q];
            nedges += (int)cn->neighbour_count;
            if (b->owned[q] && nv->node != cb->root_node) b->owed += b->pts[q];
        }
        if (b->root < 0) { bad = 1; break; }
        b->adj = take(M, (size_t)(nedges + 1) * sizeof(int));
        if (M->failed) break;
        /* the nodes by name */
        for (int q = 0; q < n; q++) b->order[q] = q;
        for (int q = 1; q < n; q++) { int x = b->order[q], j = q; while (j > 0 && b->rank[b->order[j - 1]] > b->rank[x]) { b->order[j] = b->order[j - 1]; j--; } b->order[j] = x; }
        /* neighbours inside the view, by name */
        int at = 0;
        int *local_of = malloc((size_t)(cb->node_count ? cb->node_count : 1) * sizeof(int));
        for (uint32_t g = 0; g < cb->node_count; g++) local_of[g] = -1;
        for (int q = 0; q < n; q++) {
            uint32_t g = nviews[v->first_node + q].node;
            if (g < cb->first_node || g >= cb->first_node + cb->node_count) { bad = 1; break; }
            local_of[g - cb->first_node] = q;
        }
        for (int q = 0; q < n && !bad; q++) {
            const HbNode *cn = &cnodes[nviews[v->first_node + q].node];
            b->adj_first[q] = at;
            for (uint32_t j = 0; j < cn->neighbour_count; j++) {
                uint32_t g = cneigh[cn->first_neighbour + j];
                if (g < cb->first_node || g >= cb->first_node + cb->node_count) continue;
                int m = local_of[g - cb->first_node];
                if (m >= 0) b->adj[at++] = m;
            }
            b->adj_count[q] = at - b->adj_first[q];
            int *a = b->adj + b->adj_first[q];
            for (int x = 1; x < b->adj_count[q]; x++) { int y = a[x], j = x; while (j > 0 && b->rank[a[j - 1]] > b->rank[y]) { a[j] = a[j - 1]; j--; } a[j] = y; }
        }
        free(local_of);
        if (bad) break;
        /* the Act level table of a member board */
        b->nlevels = (int)v->level_count;
        b->levels = levels + v->first_level;
        b->has_act = b->nlevels > 0;
        for (int q = 0; q < n; q++) { if (b->cd[q]) b->cds[b->ncds++] = q; if (b->prob[q]) b->probs[b->nprobs++] = q; }
        if (b->has_act) {
            b->ref = b->levels[0].value;
            for (int q = 1; q < b->nlevels; q++) if (b->levels[q].value < b->ref) b->ref = b->levels[q].value;
        }
        b->in_warm = warm && warm_boards && warm_boards[i];
        b->has_like = 0;
        if (warm && b->has_act && b->in_warm) {
            b->has_like = 1;
            for (int q = 0; q < n; q++) b->like[q] = warm[v->first_node + q] && (b->cd[q] || b->prob[q]);
        }
    }
    free(node_names); free(node_rank); free(board_names); free(board_rank);
    if (bad || M->failed) { release(M); return bad ? -6 : -5; }

    int depth = (int)req->depth;
    int levels_on = depth == D_ONE || depth == D_PLAN;
    Found found[MAXFOUND];
    int nfound = 0;
    if (warm) {
        if (start(M, S_WARM, warm)) { construct(M, !levels_on, 0); keep(M, found, &nfound, K_WARM); }
    } else if (start(M, S_OWNED, NULL)) {
        construct(M, 1, 1);
        keep(M, found, &nfound, K_OWNED);
        uint8_t *s = snap(M);
        double *lam = calloc((size_t)M->ncur + 1, 8), *mu = calloc((size_t)M->nb + 1, 8);
        int priced = 0;
        if (depth != D_SCREEN && (flags & 1)) {
            shadow_prices(M, lam, mu);
            priced = any_positive(lam, M->ncur) || any_positive(mu, M->nb);
        }
        if (priced && start(M, M->max_resets < 0 ? S_EMPTY : S_OWNED, NULL)) {
            memcpy(M->lam, lam, (size_t)M->ncur * 8);
            memcpy(M->mu, mu, (size_t)M->nb * 8);
            M->lam_set = 1;
            construct(M, !levels_on, 0);
            keep(M, found, &nfound, K_PRICED);
            M->lam_set = 0;
            for (int i = 0; i < M->nb; i++) M->mu[i] = 0.0;
        } else if (levels_on) {
            restore(M, s);
            construct(M, 0, 0);
            keep(M, found, &nfound, K_OWNED);
        }
        free(s); free(lam); free(mu);
    }
    if (depth == D_PLAN && !warm && start(M, S_BARE, NULL)) { construct(M, 0, 0); keep(M, found, &nfound, K_BARE); }
    sort_found(found, nfound);
    if (depth != D_SCREEN && !warm && nfound && (flags & 2)) {
        load(M, found[0].sel);
        shadow_prices(M, M->lam, M->mu);
        M->lam_set = 1;
        if (relocate(M)) { keep(M, found, &nfound, K_MOVED); sort_found(found, nfound); }
        if (flags & 4) {
            load(M, found[0].sel);
            if (rebuild(M)) { keep(M, found, &nfound, K_REBUILT); sort_found(found, nfound); }
        }
        M->lam_set = 0;
        for (int i = 0; i < M->nb; i++) M->mu[i] = 0.0;
    }
    if (tries > 0 && nfound) {
        load(M, found[0].sel);
        Found near[SEARCH_NEAR];
        int nnear = 0;
        if (search(M, tries, (uint32_t)seed, near, &nnear)) keep(M, found, &nfound, K_SEARCHED);
        for (int i = 0; i < nnear; i++) {
            if (nfound < MAXFOUND) found[nfound++] = near[i];
            else free(near[i].sel);
        }
        sort_found(found, nfound);
    }
    if (depth != D_SCREEN && nfound && (flags & 8)) {
        load(M, found[0].sel);
        if (settle(M)) {
            /* ahead of the plan it was made from: at an equal objective, the fewer resets */
            if (nfound == MAXFOUND) free(found[--nfound].sel);
            for (int i = nfound; i > 0; i--) found[i] = found[i - 1];
            found[0].value = objective(M, 0);
            found[0].kind = K_SETTLED;
            found[0].sel = snap(M);
            nfound++;
        }
    }
    int n_out = nfound < max_found ? nfound : max_found;
    for (int i = 0; i < n_out; i++) {
        memcpy(out_sel + (size_t)i * (size_t)M->total_nodes, found[i].sel, (size_t)M->total_nodes);
        out_value[i] = found[i].value;
        out_kind[i] = found[i].kind;
    }
    for (int i = 0; i < nfound; i++) free(found[i].sel);
    if (trace_len) *trace_len = M->trace_len;
    release(M);
    return n_out;
}
