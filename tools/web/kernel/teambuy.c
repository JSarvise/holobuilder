/* A team's Holomem Boards and Connect cards bought together, from exact tables per branch
 * (`teambuy.py`, `tools/web/team_buy.py`).
 *
 * A board is a root socket with four arms (green, blue, yellow, red). What an arm gives is one number
 * (power, song bonus or skill effect up; the blue one also a count of cooldown nodes), so its best
 * purchase for every number of points is a table: `arm_run` sweeps the arm once. The green arm also
 * pays the one material an account runs out of, so its table keeps every worthwhile (points, green
 * units, generation nodes held). `hd_buy_team` joins the arms of the team's boards under one price of
 * the green units, deals the Connect cards by class and ends with the exact product. It is a search: the
 * tables are exact, and what it answers is a legal purchase, not a proven best one.
 *
 * The caller scores the plan and checks it against the rules of the request; no value computed here is
 * reported. No state outlives a call but the arms' own tables, which are worked out when first read: an
 * arm belongs to one thread at a time. Tables and prices are single precision, the final product double.
 * No fused operations.
 *
 * The loops over points run several at a time only where the compiler is let weigh each one (`O3`): half the
 * time, the same comparisons and the same sums. */
#pragma GCC optimize("O3")

#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "score_batch.h"

#define NO (-1e30f) /* no purchase */
#define FRONT 14    /* the most nodes of an arm open at once */
#define NODES 128   /* the most nodes of an arm */
#define ENTRIES 1024 /* the most worthwhile purchases of a green arm under one class of card */

/* ---------------------------------------------------------------- one arm */

typedef struct {
    int n;
    int *states;   /* per node, the states once it is decided */
    int **start;   /* per node and state, where its ways in begin */
    int **way;     /* previous state * 2 + (node bought) */
    int widest;
} Sweep;

void hd_buy_sweep_free(Sweep *t) {
    if (!t) return;
    for (int v = 0; v < t->n; v++) {
        free(t->start[v]);
        free(t->way[v]);
    }
    free(t->start);
    free(t->way);
    free(t->states);
    free(t);
}

static int find_key(uint64_t *keys, int *n, uint64_t key) {
    for (int i = 0; i < *n; i++)
        if (keys[i] == key) return i;
    keys[*n] = key;
    return (*n)++;
}

/* The arm's sweep, once per shape of arm: `n` nodes in order, node 0 the root (bought); per node its
 * earlier neighbours and the position of its last one. A state is, per open node, 0 (not bought), 1
 * (joined to the root) or a group still to be joined. NULL for an arm with too many open nodes or
 * states. */
Sweep *hd_buy_sweep(int n, const int *prev_start, const int *prev, const int *last) {
    enum { MOST = 6000 };
    if (n > NODES) return 0;
    Sweep *t = calloc(1, sizeof *t);
    uint64_t *a = malloc(MOST * 2 * sizeof *a), *b = malloc(MOST * 2 * sizeof *b);
    int (*link)[2] = malloc(MOST * 4 * sizeof *link);
    int front[FRONT + 2], f = 0, na = 0;
    t->n = n;
    t->widest = 1;
    t->states = calloc(n, sizeof(int));
    t->start = calloc(n, sizeof(int *));
    t->way = calloc(n, sizeof(int *));
    a[na++] = n > 1 ? 1ull : 1ull << 62;
    t->states[0] = 1;
    if (n > 1) front[f++] = 0;
    for (int v = 1; v < n; v++) {
        int next[FRONT + 2], g = 0, stay[FRONT + 2], nb = 0, links = 0;
        for (int i = 0; i < f; i++) {
            stay[i] = last[front[i]] > v;
            if (stay[i]) next[g++] = front[i];
        }
        stay[f] = last[v] > v;
        if (stay[f]) next[g++] = v;
        if (g > FRONT || na > MOST) goto bad;
        for (int s = 0; s < na; s++) {
            const uint64_t key = a[s];
            const int closed = key >> 62 & 1;
            int lab[FRONT + 2];
            for (int i = 0; i < f; i++) lab[i] = key >> (4 * i) & 15;
            for (int take = 0; take < 2; take++) {
                int now[FRONT + 2], shut = closed;
                memcpy(now, lab, sizeof now);
                now[f] = 0;
                if (take) {
                    if (closed) continue;
                    int to = 16;
                    for (int q = prev_start[v]; q < prev_start[v + 1]; q++)
                        for (int i = 0; i < f; i++)
                            if (front[i] == prev[q] && lab[i] && lab[i] < to) to = lab[i];
                    if (to == 16) {
                        if (!stay[f]) continue;
                        to = 15;
                    } else
                        for (int q = prev_start[v]; q < prev_start[v + 1]; q++)
                            for (int i = 0; i < f; i++)
                                if (front[i] == prev[q] && lab[i] && lab[i] != to)
                                    for (int j = 0; j < f; j++)
                                        if (lab[j] == lab[i]) now[j] = to;
                    now[f] = to;
                }
                int lost = 0, rootgone = !closed, others = 0;
                for (int i = 0; i <= f; i++)
                    if (stay[i] && now[i]) {
                        if (now[i] == 1) rootgone = 0;
                        else others = 1;
                    }
                for (int i = 0; i <= f && !lost; i++)
                    if (!stay[i] && now[i] > 1) {
                        int seen = 0;
                        for (int j = 0; j <= f; j++)
                            if (stay[j] && now[j] == now[i]) seen = 1;
                        lost = !seen;
                    }
                if (lost || (rootgone && others)) continue;
                if (rootgone) shut = 1;
                uint64_t to_key = (uint64_t)shut << 62;
                int name[16] = {0}, used = 1, at = 0;
                name[1] = 1;
                for (int i = 0; i <= f; i++)
                    if (stay[i]) {
                        const int l = now[i];
                        if (l && !name[l]) name[l] = ++used;
                        to_key |= (uint64_t)(l ? name[l] : 0) << (4 * at++);
                    }
                link[links][0] = find_key(b, &nb, to_key);
                link[links++][1] = s * 2 + take;
                if (nb > MOST) goto bad;
            }
        }
        t->states[v] = nb;
        if (nb > t->widest) t->widest = nb;
        t->start[v] = calloc(nb + 1, sizeof(int));
        t->way[v] = malloc(links * sizeof(int));
        for (int i = 0; i < links; i++) t->start[v][link[i][0] + 1]++;
        for (int i = 0; i < nb; i++) t->start[v][i + 1] += t->start[v][i];
        int *fill = malloc(nb * sizeof(int));
        memcpy(fill, t->start[v], nb * sizeof(int));
        for (int i = 0; i < links; i++) t->way[v][fill[link[i][0]]++] = link[i][1];
        free(fill);
        uint64_t *swap = a;
        a = b;
        b = swap;
        na = nb;
        memcpy(front, next, sizeof front);
        f = g;
    }
    free(a);
    free(b);
    free(link);
    return t;
bad:
    free(a);
    free(b);
    free(link);
    hd_buy_sweep_free(t);
    return 0;
}

/* The best purchase for every `u` (0..units, a second amount: cooldown nodes) and number of points
 * (0..points): `out[u * (points + 1) + p]`, exactly p points. Per node: its points, its `units`, its worth
 * and whether it must be bought (1) or cannot be (2). With `bought`, the nodes of the purchase
 * (`want_u`, `want_p`), a byte per node. */
static int arm_run(const Sweep *t, int points, int units, const int *pts, const int *us, const float *val,
                   const uint8_t *must, float *out, int want_u, int want_p, uint8_t *bought) {
    const size_t row = points + 1, size = row * (units + 1);
    const int layers = bought ? t->n : 2;
    float **at = malloc(layers * sizeof *at);
    int *tops = malloc(t->n * 2 * sizeof *tops), *topu = tops + t->n;
    for (int i = 0; i < layers; i++) at[i] = malloc((bought ? t->states[i] : t->widest) * size * sizeof(float));
    for (size_t i = 0; i < size; i++) at[0][i] = NO;
    at[0][0] = 0;
    tops[0] = topu[0] = 0;
    float *cur = at[0];
    for (int v = 1; v < t->n; v++) {
        float *nx = bought ? at[v] : at[v & 1];
        const int cp = tops[v - 1], cu = topu[v - 1], d = pts[v], du = us[v];
        const int np = tops[v] = cp + (must[v] == 2 ? 0 : d) < points ? cp + (must[v] == 2 ? 0 : d) : points;
        const int nu = topu[v] = cu + (must[v] == 2 ? 0 : du) < units ? cu + (must[v] == 2 ? 0 : du) : units;
        const float w = val[v];
        for (int s = 0; s < t->states[v]; s++) {
            float *restrict to = nx + s * size;
            for (int u = 0; u <= nu; u++)
                for (int p = 0; p <= np; p++) to[u * row + p] = NO;
            for (int i = t->start[v][s]; i < t->start[v][s + 1]; i++) {
                const int take = t->way[v][i] & 1;
                if (must[v] == (take ? 2 : 1)) continue;
                const float *restrict from = cur + (t->way[v][i] >> 1) * size;
                if (!take)
                    for (int u = 0; u <= cu; u++) {
                        const float *restrict a = from + u * row;
                        float *restrict b = to + u * row;
                        for (int p = 0; p <= cp; p++) b[p] = a[p] > b[p] ? a[p] : b[p];
                    }
                else
                    for (int u = 0; u <= cu && u + du <= units; u++) {
                        const float *restrict a = from + u * row;
                        float *restrict b = to + (u + du) * row + d;
                        const int most = cp < points - d ? cp : points - d;
                        for (int p = 0; p <= most; p++) {
                            const float x = a[p] + w;
                            b[p] = x > b[p] ? x : b[p];
                        }
                    }
            }
        }
        cur = nx;
    }
    const int end = t->n - 1, cp = tops[end], cu = topu[end];
    for (size_t i = 0; i < size; i++) out[i] = NO;
    for (int s = 0; s < t->states[end]; s++)
        for (int u = 0; u <= cu; u++)
            for (int p = 0; p <= cp; p++) {
                const float x = cur[s * size + u * row + p];
                if (x > NO / 2 && x > out[u * row + p]) out[u * row + p] = x;
            }
    int answer = 0;
    if (bought) {
        int u = want_u, p = want_p, s = 0;
        for (int i = 1; i < t->states[end]; i++)
            if (at[end][i * size + u * row + p] > at[end][s * size + u * row + p]) s = i;
        float here = at[end][s * size + u * row + p];
        memset(bought, 0, t->n);
        bought[0] = 1;
        if (here < NO / 2) answer = -1;
        for (int v = end; v > 0 && !answer; v--) {
            int found = 0;
            for (int i = t->start[v][s]; !found && i < t->start[v][s + 1]; i++) { /* `s` is the node before's once found */
                const int take = t->way[v][i] & 1, from = t->way[v][i] >> 1;
                if (must[v] == (take ? 2 : 1)) continue;
                const int p2 = p - (take ? pts[v] : 0), u2 = u - (take ? us[v] : 0);
                if (p2 < 0 || u2 < 0 || p2 > tops[v - 1] || u2 > topu[v - 1]) continue;
                const float x = at[v - 1][from * size + u2 * row + p2];
                if (x < NO / 2 || (take ? x + val[v] : x) != here) continue;
                bought[v] = take;
                here = x;
                s = from;
                p = p2;
                u = u2;
                found = 1;
            }
            if (!found) answer = -2;
        }
    }
    for (int i = 0; i < layers; i++) free(at[i]);
    free(at);
    free(tops);
    return answer;
}

/* ---------------------------------------------------------------- the green arm */

typedef struct {
    float val;
    int16_t p, q;
    uint8_t sub; /* which of the generation's nodes (a bit each) */
    uint32_t nodes;
} Green; /* one worthwhile purchase of the green arm */

typedef struct {
    int n;
    int from[9]; /* per `sub`, its entries, by points */
    Green *e;
} Greens;

/* One way into a state: the purchases it brings, `by` points and `du` units further on. */
typedef struct {
    const Green *e, *end;
    int by, du;
    float w;
    uint32_t bit;
} Source;

/* The purchases of those ways that no other one beats at no more points and units, by points and then units, onto
 * `out`; returns how many, -1 for more at one number of points than it holds. `tie`: how much more than another one
 * a purchase must give. */
static int best_of(Source *from, int n, int points, int units, int sub, float tie, float *top, Green *out) {
    int made = 0;
    for (int u = 0; u <= units; u++) top[u] = NO;
    for (;;) {
        Green some[512];
        int p = points + 1, m = 0;
        for (int i = 0; i < n; i++)
            if (from[i].e < from[i].end && from[i].e->p + from[i].by < p) p = from[i].e->p + from[i].by;
        if (p > points) return made;
        for (int i = 0; i < n; i++)
            for (; from[i].e < from[i].end && from[i].e->p + from[i].by == p; from[i].e++) {
                const Green g = {from[i].e->val + from[i].w, (int16_t)p, (int16_t)(from[i].e->q + from[i].du), (uint8_t)sub, from[i].e->nodes | from[i].bit};
                int at = m;
                if (g.q > units || g.val <= top[g.q]) continue;
                if (m == 512) return -1;
                for (; at && (some[at - 1].q > g.q || (some[at - 1].q == g.q && some[at - 1].val < g.val)); at--) some[at] = some[at - 1];
                some[at] = g;
                m++;
            }
        for (int i = 0; i < m; i++) {
            if (some[i].val <= top[some[i].q] + tie) continue;
            out[made++] = some[i];
            for (int u = some[i].q; u <= units && top[u] < some[i].val; u++) top[u] = some[i].val;
        }
    }
}

/* Every purchase of the green arm no other one with the same generation nodes beats: `mark` gives each of
 * those nodes its bit (0: none). A kept purchase carries its nodes, a bit each. Per state and set of those nodes, a
 * list: the purchases worth a place are a few hundred of the hundred thousand pairs of points and units. NULL for an
 * arm that needs more room than this has. */
static Greens *greens_new(const Sweep *t, int points, int units, const int *pts, const int *us, const float *val,
                          const uint8_t *mark, const uint8_t *must) {
    const int most = (points + 1) * (units + 1);
    int room = 1 << 11, *from = calloc(t->widest * 8 + 1, sizeof *from), *next = calloc(t->widest * 8 + 1, sizeof *next);
    Green *now = malloc(room * sizeof *now), *to = malloc(room * sizeof *to), *one = malloc(most * sizeof *one);
    float *top = malloc((units + 1) * sizeof *top);
    now[0] = (Green){0, 0, 0, 0, 1};
    for (int i = 1; i <= t->widest * 8; i++) from[i] = 1;
    int full = 0;
    for (int v = 1; v <= t->n && !full; v++) {
        const int end = v == t->n, states = end ? 1 : t->states[v]; /* at the end, every state is as good */
        int made = 0;
        for (int s = 0; s < states && !full; s++)
            for (int b = 0; b < 8 && !full; b++) {
                Source ways[256];
                int n = 0;
                const int low = end ? 0 : t->start[v][s], high = end ? t->states[v - 1] : t->start[v][s + 1];
                for (int i = low; i < high && !full; i++) {
                    const int take = end ? 0 : t->way[v][i] & 1, at = end ? i : t->way[v][i] >> 1;
                    if (!end && must[v] == (take ? 2 : 1)) continue;
                    for (int c = take ? 0 : b; c <= b; c++) {
                        const int x = at * 8 + c;
                        if ((take ? c | mark[v] : c) != b || from[x] == from[x + 1]) continue;
                        if (n == 256) {
                            full = 1;
                            break;
                        }
                        ways[n++] = (Source){now + from[x], now + from[x + 1], take ? pts[v] : 0, take ? us[v] : 0, take ? val[v] : 0, take ? 1u << v : 0};
                    }
                }
                next[s * 8 + b] = made;
                const int got = n && !full ? best_of(ways, n, points, units, b, end ? 1e-4f : 0, top, one) : 0;
                if (got < 0) full = 1;
                if (full) break;
                if (made + got > room) {
                    while (made + got > room) room *= 2;
                    now = realloc(now, room * sizeof *now);
                    to = realloc(to, room * sizeof *to);
                }
                memcpy(to + made, one, got * sizeof *to);
                made += got;
            }
        if (full) break;
        for (int i = states * 8; i <= t->widest * 8; i++) next[i] = made;
        Green *swap = now;
        now = to;
        to = swap;
        int *place = from;
        from = next;
        next = place;
    }
    Greens *g = 0;
    if (full || from[8] > ENTRIES) free(now);
    else {
        g = calloc(1, sizeof *g);
        memcpy(g->from, from, 9 * sizeof *from);
        g->n = from[8];
        g->e = now;
    }
    free(to);
    free(one);
    free(top);
    free(from);
    free(next);
    return g;
}

/* The arm's tables per (root card class, own socket's card class), worked out when first read. A class
 * adds to a node its own amount; class 0 is no card. The two cards of an arm never reach one node. */
typedef struct {
    const Sweep *t;
    int nc, points, units, socket;
    int *pts, *us;
    float *base, *root, *own; /* per class and node, what the card adds */
    uint8_t *must;
    int *root_like, *own_like; /* the first class that does the same; -1: reaches nothing of worth */
    float **table;
    float *more; /* a second amount per node, the same three rows as the worths, at `rate` in the worth */
    float **second, rate, next;
} Arm;

void hd_buy_arm_free(Arm *a) {
    if (!a) return;
    for (int i = 0; i < a->nc * a->nc; i++) {
        free(a->table[i]);
        free(a->second[i]);
    }
    free(a->table);
    free(a->second);
    free(a->more);
    free(a->pts);
    free(a->us);
    free(a->base);
    free(a->root);
    free(a->own);
    free(a->must);
    free(a->root_like);
    free(a->own_like);
    free(a);
}

static void *copied(const void *from, size_t bytes) {
    void *to = malloc(bytes);
    memcpy(to, from, bytes);
    return to;
}

static int *alike(const float *adds, int nc, int n) {
    int *like = malloc(nc * sizeof *like);
    for (int c = 0; c < nc; c++) {
        int some = 0;
        for (int i = 0; i < n; i++) some |= adds[c * n + i] != 0;
        like[c] = some ? c : c ? -1 : 0;
        for (int d = 1; d < c && some; d++)
            if (!memcmp(adds + d * n, adds + c * n, n * sizeof *adds)) {
                like[c] = d;
                break;
            }
    }
    return like;
}

Arm *hd_buy_arm(const Sweep *t, int points, int units, int nc, int socket, const int *pts, const int *us,
                    const float *base, const float *root, const float *own, const uint8_t *must) {
    Arm *a = calloc(1, sizeof *a);
    const int n = t->n;
    a->t = t;
    a->nc = nc;
    a->points = points;
    a->units = units;
    a->socket = socket;
    a->pts = copied(pts, n * sizeof *pts);
    a->us = copied(us, n * sizeof *us);
    a->base = copied(base, n * sizeof *base);
    a->root = copied(root, n * nc * sizeof *root);
    a->own = copied(own, n * nc * sizeof *own);
    a->must = copied(must, n);
    a->root_like = alike(a->root, nc, n);
    a->own_like = alike(a->own, nc, n);
    a->table = calloc(nc * nc, sizeof *a->table);
    a->second = calloc(nc * nc, sizeof *a->second);
    return a;
}

/* A second amount: per node its base, then per class what the root's card adds and what the own one does. */
void hd_buy_arm_more(Arm *a, const float *base, const float *root, const float *own) {
    const int n = a->t->n, nc = a->nc;
    a->more = malloc((2 * nc + 1) * n * sizeof *a->more);
    memcpy(a->more, base, n * sizeof *base);
    memcpy(a->more + n, root, n * nc * sizeof *root);
    memcpy(a->more + n + n * nc, own, n * nc * sizeof *own);
    /* the classes compared by both amounts */
    float *both = malloc(2 * n * nc * sizeof *both);
    for (int w = 0; w < 2; w++) {
        for (int c = 0; c < nc; c++) {
            memcpy(both + 2 * c * n, (w ? a->own : a->root) + c * n, n * sizeof *both);
            memcpy(both + 2 * c * n + n, (w ? own : root) + c * n, n * sizeof *both);
        }
        int **like = w ? &a->own_like : &a->root_like;
        free(*like);
        *like = alike(both, nc, 2 * n);
    }
    free(both);
}

/* What the second amount is worth in the first; the tables made at another rate are dropped. */
static void arm_rate(Arm *a, float rate) {
    a->rate = rate;
    for (int i = 0; i < a->nc * a->nc; i++) {
        free(a->table[i]);
        free(a->second[i]);
        a->table[i] = a->second[i] = 0;
    }
}

/* The best worth for every number of points, and the second amount of the purchase that gives it. */
static void arm_pair(const Sweep *t, int points, const int *pts, const float *val, const float *sec,
                     const uint8_t *must, float *out, float *also) {
    const int row = points + 1;
    float *mem = malloc(4 * (size_t)t->widest * row * sizeof *mem), *v0 = mem, *v1 = mem + t->widest * row;
    float *s0 = v1 + t->widest * row, *s1 = s0 + t->widest * row;
    int cp = 0;
    v0[0] = s0[0] = 0;
    for (int v = 1; v < t->n; v++) {
        const int d = pts[v], np = must[v] == 2 ? cp : cp + d < points ? cp + d : points;
        for (int s = 0; s < t->states[v]; s++) {
            for (int p = 0; p <= np; p++) v1[s * row + p] = NO;
            for (int i = t->start[v][s]; i < t->start[v][s + 1]; i++) {
                const int take = t->way[v][i] & 1, from = t->way[v][i] >> 1, by = take ? d : 0;
                if (must[v] == (take ? 2 : 1)) continue;
                const float *restrict fv = v0 + from * row, *restrict fs = s0 + from * row;
                float *restrict tv = v1 + s * row + by, *restrict ts = s1 + s * row + by;
                const float w = take ? val[v] : 0, x = take ? sec[v] : 0;
                const int most = cp < points - by ? cp : points - by;
                for (int p = 0; p <= most; p++) {
                    const float z = fv[p] + w, y = fs[p] + x;
                    const int better = z > tv[p];
                    ts[p] = better ? y : ts[p];
                    tv[p] = better ? z : tv[p];
                }
            }
        }
        float *a = v0;
        v0 = v1;
        v1 = a;
        a = s0;
        s0 = s1;
        s1 = a;
        cp = np;
    }
    for (int p = 0; p < row; p++) {
        out[p] = NO;
        also[p] = 0;
    }
    for (int s = 0; s < t->states[t->n - 1]; s++)
        for (int p = 0; p <= cp; p++)
            if (v0[s * row + p] > out[p]) {
                out[p] = v0[s * row + p];
                also[p] = s0[s * row + p];
            }
    for (int p = 1; p < row; p++)
        if (out[p - 1] > out[p]) {
            out[p] = out[p - 1];
            also[p] = also[p - 1];
        }
    free(mem);
}

static void arm_values(const Arm *a, int r, int c, float *val, uint8_t *must) {
    const int n = a->t->n;
    memcpy(must, a->must, n);
    for (int i = 0; i < n; i++) val[i] = a->base[i] + a->root[r * n + i] + a->own[c * n + i];
    if (a->more)
        for (int i = 0; i < n; i++)
            val[i] += a->rate * (a->more[i] + a->more[(1 + r) * n + i] + a->more[(1 + a->nc + c) * n + i]);
    if (c) must[a->socket] = 1; /* a card asks for its socket */
}

/* The best worth at no more than p points, per count of units: rows of `points + 1`. */
static const float *arm_table(Arm *a, int r, int c) {
    r = a->root_like[r] < 0 ? 0 : a->root_like[r];
    c = a->own_like[c] < 0 ? 0 : a->own_like[c];
    float **at = &a->table[r * a->nc + c];
    if (!*at) {
        float val[NODES];
        uint8_t must[NODES];
        const int row = a->points + 1;
        arm_values(a, r, c, val, must);
        *at = malloc(row * (a->units + 1) * sizeof(float));
        arm_run(a->t, a->points, a->units, a->pts, a->us, val, must, *at, 0, 0, 0);
        for (int u = 0; u <= a->units; u++)
            for (int p = 1; p < row; p++) {
                float *x = *at + u * row + p;
                if (x[-1] > x[0]) x[0] = x[-1];
            }
    }
    return *at;
}
/* The second amount of the table's purchases, worked out when first read. */
static const float *arm_second(Arm *a, int r, int c) {
    r = a->root_like[r] < 0 ? 0 : a->root_like[r];
    c = a->own_like[c] < 0 ? 0 : a->own_like[c];
    float **at = &a->second[r * a->nc + c];
    if (!*at) {
        const int n = a->t->n, row = a->points + 1;
        float val[NODES], sec[NODES], *first = malloc(row * sizeof *first);
        uint8_t must[NODES];
        arm_values(a, r, c, val, must);
        for (int i = 0; i < n; i++)
            sec[i] = a->more[i] + a->more[(1 + r) * n + i] + a->more[(1 + a->nc + c) * n + i];
        *at = malloc(row * sizeof **at);
        arm_pair(a->t, a->points, a->pts, val, sec, must, first, *at);
        free(first);
    }
    return *at;
}

/* The nodes of the table's purchase at most `p` points: a byte per node of the arm. */
int hd_buy_arm_nodes(Arm *a, int r, int c, int u, int p, uint8_t *bought) {
    const float *t = arm_table(a, r, c) + u * (a->points + 1);
    r = a->root_like[r] < 0 ? 0 : a->root_like[r];
    c = a->own_like[c] < 0 ? 0 : a->own_like[c];
    if (p > a->points) p = a->points;
    while (p && t[p - 1] == t[p]) p--;
    float val[NODES], *out = malloc((a->points + 1) * (a->units + 1) * sizeof *out);
    uint8_t must[NODES];
    arm_values(a, r, c, val, must);
    const int bad = arm_run(a->t, a->points, a->units, a->pts, a->us, val, must, out, u, p, bought);
    free(out);
    return bad;
}

/* The green arm of a board, per class of its root card. NULL for more nodes than a mask holds (32), or more
 * worthwhile purchases than a board's list. */
typedef struct {
    int nc, points;
    int *like;
    Greens **g;
} GreenArm;

void hd_buy_green_free(GreenArm *a);

GreenArm *hd_buy_green(const Sweep *t, int points, int units, int nc, const int *pts, const int *us, const float *base,
                      const float *root, const uint8_t *mark, const uint8_t *must) {
    const int n = t->n;
    if (n > 32) return 0;
    GreenArm *a = calloc(1, sizeof *a);
    a->nc = nc;
    a->points = points;
    a->like = alike(root, nc, n);
    a->g = calloc(nc, sizeof *a->g);
    for (int c = 0; c < nc; c++) {
        if (a->like[c] < 0) a->like[c] = 0;
        if (a->like[c] != c) continue;
        float val[32];
        for (int i = 0; i < n; i++) val[i] = base[i] + root[c * n + i];
        a->g[c] = greens_new(t, points, units, pts, us, val, mark, must);
        if (!a->g[c]) {
            hd_buy_green_free(a);
            return 0;
        }
    }
    return a;
}

void hd_buy_green_free(GreenArm *a) {
    if (!a) return;
    for (int c = 0; c < a->nc; c++) {
        if (a->g[c]) free(a->g[c]->e);
        free(a->g[c]);
    }
    free(a->g);
    free(a->like);
    free(a);
}

/* ---------------------------------------------------------------- the team */

enum { BOARDS = 64, GENS = 5, CLASSES = 96, SLOTS = 96, POINTS = 400, DIGITS = 5, SINGERS = 16, PLACES = 37 };
enum { UNIT = 1000000 };
/* How far the search goes. The values are in millionths of the score, as every worth here (`UNIT`).
 * EXPLORE cooldown vectors are bought at most, each while it promises no less than PROBES below the one at
 * hand; those within CLOSE of the best promise are weighed with their own slope in the skill effect. TURNS
 * deals of the cards per vector, LUMPS sums of the song bonus dealt again; MARGIN: a deal further than this
 * below the best plan is left. */
enum { EXPLORE = 24, PROBES = 600, CLOSE = 3000, TURNS = 8, LUMPS = 8, MARGIN = 2000 };
enum { BLUE, YELLOW, RED };

typedef struct {
    int budget, digit; /* its place in the vector of cooldown counts, its blue arm then with three of them, or -1 */
    GreenArm *green;
    Arm *arm[3];
    double group[8][GENS]; /* per set of its generation nodes, what each set of members gets */
} Board;

typedef struct {
    int nb, nc, ng, digits, units; /* the boards with arms of their own come first */
    int armed;
    int stock[CLASSES];
    double p0, y0, cap, group0[GENS], group_cap, group_step, group_worth[GENS];
    /* W per vector (4 per digit, the first digit the slowest) is a line in the skill effect up: its value at
     * `s0`, and its slope (0: not known yet), which `walk` tells from `moves` at `s1` */
    double s0, s1;
    double *w, *slope;
    int (*walk)(const HbMove *, int32_t, int32_t, double *, uint64_t *, uint64_t *, HbChartResult *);
    const HbMove *moves; /* per vector, at `s0` */
    int notes;
    double unit; /* W's unit in what `walk` answers */
    /* the Expected: what a unit of an ACTIVE's rate is worth depends on the vector. Per ACTIVE the board
     * whose blue arm raises it (-1: none), and the leader's own rate node in the red arm */
    int expected, actives, blue_of[GENS], lead_node;
    double lead_rate;
    double p_real, rate0[GENS]; /* `p0` before the rates' part, and the rates the moves hold */
    Board b[BOARDS];
} Team;

typedef struct {
    int cls[BOARDS][4]; /* the root's card and the arms' */
    int k[BOARDS], p[BOARDS][4]; /* points of green, blue, yellow, red at most */
    int q[BOARDS], entry[BOARDS];
    double value, power, bonus, skill;
} Plan;

typedef struct {
    double price, bonus; /* of a green unit; the part of the song bonus that counts */
    double pr, yr;       /* where the logarithms are taken */
} Prices;

typedef struct {
    float value[POINTS], power[POINTS], bonus[POINTS], skill[POINTS];
    int16_t p[POINTS][3];
} Rest; /* a board without its green arm: per number of points at most, the best split at the prices */

typedef struct {
    int n;
    float v[ENTRIES]; /* the green purchase with the best rest beside it, at the prices but the green one */
    int16_t q[ENTRIES], entry[ENTRIES];
} List;

typedef struct {
    Team *t;
    Prices z;
    int k[BOARDS], vector;
    int held[BOARDS][2], arm_held; /* the only class its root and its slot of arm `arm_held` may take (-1: any) */
    uint8_t sets[BOARDS]; /* the sets of generation nodes each board may hold, a bit each */
    struct Priced {
        double price, pr;
        uint8_t sets[BOARDS];
        int same[BOARDS]; /* the first board with the same arm and sets: one table for them all */
        float f[BOARDS][CLASSES][POINTS];
    } *greens[2], *green; /* the green arm's worth at the prices, per root class: `green`, one of the two */
    int home; /* which of them is kept (-1: none) */
    /* the last deal's worths, and what they were told at: a board's hold while its cards do */
    double *worths;
    struct Told { Prices z; int vector, sole, cls[BOARDS][4], held[BOARDS][2]; uint8_t sets[BOARDS]; } told;
    Rest rest[BOARDS];
    List list[BOARDS];
    int twin[BOARDS]; /* the first board whose list is the same (its own number: none before it) */
    float slope[BOARDS * 64]; /* `find_price`'s steps */
    int16_t gain[BOARDS * 64];
    /* the one board whose yellow arm is weighed by the capped bonus itself (-1: none), what the others give, and
     * its rows, made when first asked for */
    int sole;
    int near; /* the deal was made for an amount of bonus: no part of it is looked for, each board is weighed by the bonus itself */
    double others;
    float *curve;
    uint8_t *drawn;
    uint8_t found[1 << (2 * DIGITS)]; /* per vector, whether it was tried */
} Run;

/* W of a vector at a skill effect up, ACTIVE `a`'s rate moved by `more` (-1: none). */
static double walked(Team *t, int vector, double skill, int a, double more) {
    HbMove m = t->moves[vector];
    HbActive active[GENS];
    HbChartJob *jobs = malloc(m.noutcomes * sizeof *jobs);
    double *room = malloc(3 * t->notes * sizeof *room);
    HbChartResult got = {0};
    memcpy(jobs, m.outcomes, m.noutcomes * sizeof *jobs);
    memcpy(active, m.active, m.nactive * sizeof *active);
    for (int o = 0; o < m.noutcomes; o++) jobs[o].skill_up = skill;
    if (a >= 0) active[a].team_rate += more;
    m.outcomes = jobs;
    m.active = active;
    t->walk(&m, 1, t->notes, room, (uint64_t *)(room + t->notes), (uint64_t *)(room + 2 * t->notes), &got);
    free(jobs);
    free(room);
    return got.total / t->unit;
}

static double slope_of(Team *t, int vector) {
    if (t->slope[vector] == 0 && t->s1 != t->s0)
        t->slope[vector] = (walked(t, vector, t->s1, -1, 0) - t->w[vector]) / (t->s1 - t->s0);
    return t->slope[vector];
}

static double log_w(const Team *t, int vector, double s) {
    return log(t->w[vector] + (s - t->s0) * slope_of((Team *)t, vector));
}

static int digit_of(const Team *t, int vector, int b) {
    return t->b[b].digit < 0 ? 0 : vector >> (2 * (t->digits - 1 - t->b[b].digit)) & 3;
}

static int vector_of(const Team *t, const int *k) {
    int v = 0;
    for (int b = 0; b < t->nb; b++)
        if (t->b[b].digit >= 0) v += k[b] << (2 * (t->digits - 1 - t->b[b].digit));
    return v;
}

static const Greens *greens_of(const Team *t, int b, int cls) {
    return t->b[b].green->g[t->b[b].green->like[cls]];
}

/* The green arm's worth of a board under that root class, per number of points at most. */
static const float *green_row(const Run *r, int b, int cls) {
    return r->green->f[r->green->same[b]][r->t->b[b].green->like[cls]];
}

static void price_greens(Run *r) {
    const Team *t = r->t;
    const float w = (float)(UNIT / r->z.pr), price = (float)r->z.price;
    int to = r->home == 0;
    for (int i = 0; i < 2; i++) {
        const struct Priced *g = r->greens[i];
        if (g->price != r->z.price || g->pr != r->z.pr || memcmp(g->sets, r->sets, sizeof r->sets)) continue;
        r->green = r->greens[i];
        return;
    }
    r->green = r->greens[to];
    r->greens[to]->price = r->z.price;
    r->greens[to]->pr = r->z.pr;
    memcpy(r->greens[to]->sets, r->sets, sizeof r->sets);
    for (int b = 0; b < t->nb; b++) {
        const GreenArm *a = t->b[b].green;
        const int top = a->points < POINTS ? a->points : POINTS - 1;
        int *same = r->green->same;
        for (same[b] = 0; same[b] < b; same[b]++)
            if (t->b[same[b]].green == a && r->sets[same[b]] == r->sets[b]) break;
        if (same[b] < b) continue;
        for (int c = 0; c < t->nc; c++) {
            if (a->like[c] != c) continue;
            float *f = r->green->f[b][c];
            for (int p = 0; p < POINTS; p++) f[p] = NO;
            const Greens *g = a->g[c];
            for (int i = 0; i < g->n; i++) {
                const Green *e = g->e + i;
                if (e->p > top || !(r->sets[b] >> e->sub & 1)) continue;
                const float v = e->val * w - price * e->q;
                if (v > f[e->p]) f[e->p] = v;
            }
            for (int p = 1; p < POINTS; p++)
                if (f[p - 1] > f[p]) f[p] = f[p - 1];
        }
    }
}

/* out[p] = the best a[p - q] + w * b[q], q up to `points` */
static void join(const float *restrict a, const float *restrict b, float w, int points, int top,
                 float *restrict out) {
    for (int p = 0; p <= top; p++) out[p] = NO;
    for (int q = 0; q <= points && q <= top; q++) {
        if (b[q] < NO / 2 || (q && b[q] == b[q - 1])) continue;
        const float x = w * b[q];
        float *restrict o = out + q;
        for (int p = 0; p <= top - q; p++) {
            const float v = a[p] + x;
            o[p] = v > o[p] ? v : o[p];
        }
    }
}

static float meet(const float *restrict a, const float *restrict b, float w, int points, int top) {
    float best = NO;
    for (int q = 0; q <= points && q <= top; q++) {
        if (b[q] < NO / 2) continue;
        const float v = a[top - q] + w * b[q];
        best = v > best ? v : best;
    }
    return best;
}

static void curve_of(Run *r, int b, double others) {
    const Team *t = r->t;
    if (b >= 0 && b == r->sole && others == r->others) return;
    r->sole = b;
    r->others = others;
    if (!r->curve) r->curve = malloc((size_t)t->nc * t->nc * POINTS * sizeof *r->curve);
    if (!r->drawn) r->drawn = malloc((size_t)t->nc * t->nc);
    memset(r->drawn, 0, (size_t)t->nc * t->nc);
}

/* The arm's row at the prices and its weight there. The red one goes through W itself with `mine`. */
static const float *arm_row(Run *r, int b, int a, int root, int c, int k, float *w, float *mine) {
    Team *t = r->t;
    Arm *arm = t->b[b].arm[a];
    const float *f = arm_table(arm, root, c);
    if (a == BLUE) {
        *w = (float)(UNIT / r->z.pr);
        return f + k * (arm->points + 1);
    }
    if (a == YELLOW && b == r->sole) {
        const int i = (arm->root_like[root] < 0 ? 0 : arm->root_like[root]) * t->nc + (arm->own_like[c] < 0 ? 0 : arm->own_like[c]);
        float *y = r->curve + (size_t)i * POINTS;
        if (!r->drawn[i]) {
            const double none = log(1 + fmin(r->others, t->cap));
            for (int p = 0; p <= arm->points; p++)
                y[p] = f[p] < NO / 2 ? NO : p && f[p] == f[p - 1] ? y[p - 1] : (float)(UNIT * (log(1 + fmin(r->others + f[p], t->cap)) - none));
            r->drawn[i] = 1;
        }
        *w = 1;
        return y;
    }
    if (a == YELLOW) {
        *w = (float)(r->z.bonus * UNIT / (1 + r->z.yr));
        return f;
    }
    if (!mine) {
        *w = (float)(UNIT / r->z.pr);
        return f;
    }
    const double none = log_w(t, r->vector, 0);
    const float *s = arm_second(arm, root, c);
    for (int p = 0; p <= arm->points; p++)
        mine[p] = f[p] < NO / 2 ? NO : p && f[p] == f[p - 1] ? mine[p - 1]
                                       : (float)(UNIT * ((f[p] - arm->rate * s[p]) / r->z.pr +
                                                         log_w(t, r->vector, s[p]) - none));
    *w = 1;
    return mine;
}

/* The board's worth at the prices with everything but arm `skip`, for every number of points. */
static const float *rest_of(Run *r, int b, const int *cls, int k, int skip, float *x, float *y) {
    const Board *bd = &r->t->b[b];
    const int top = bd->budget;
    float *now = x, *next = y;
    memcpy(now, green_row(r, b, cls[0]), (top + 1) * sizeof *now);
    for (int a = 0; a < 3; a++) {
        if (!bd->arm[a] || a == skip) continue;
        float w;
        const float *f = arm_row(r, b, a, cls[0], cls[a + 1], k, &w, 0);
        join(now, f, w, bd->arm[a]->points, top, next);
        float *swap = now;
        now = next;
        next = swap;
    }
    return now;
}

static float board_worth(Run *r, int b, const int *cls, int k) {
    const Board *bd = &r->t->b[b];
    int last = -1;
    for (int a = 0; a < 3; a++)
        if (bd->arm[a]) last = a;
    if (last < 0) return green_row(r, b, cls[0])[bd->budget];
    float x[POINTS], y[POINTS], w;
    const float *rest = rest_of(r, b, cls, k, last, x, y);
    const float *f = arm_row(r, b, last, cls[0], cls[last + 1], k, &w, 0);
    return meet(rest, f, w, bd->arm[last]->points, bd->budget);
}

/* The best deal of the classes (columns, `stock` cards each; class 0 without end) to the slots (rows):
 * each slot takes its best class, and where one runs out the shortest chain of changes frees a card. */
static void assign(int n, int nc, const double *worth, const int *stock, int *to, double *price) {
    double u[SLOTS], v[CLASSES];
    int left[CLASSES], held[CLASSES][SLOTS], holds[CLASSES] = {0}, todo[SLOTS], nt = 0;
    memcpy(left, stock, nc * sizeof *left);
    left[0] = n;
    for (int c = 0; c < nc; c++) v[c] = 0;
    for (int i = 0; i < n; i++) {
        int at = 0;
        for (int c = 1; c < nc; c++)
            if (stock[c] > 0 && worth[i * nc + c] > worth[i * nc + at]) at = c;
        u[i] = -worth[i * nc + at];
        if (left[at] > 0) {
            left[at]--;
            to[i] = at;
            held[at][holds[at]++] = i;
        } else {
            to[i] = -1;
            todo[nt++] = i;
        }
    }
    for (int x = 0; x < nt; x++) {
        double least[CLASSES];
        int way[CLASSES], done[CLASSES] = {0}, order[CLASSES], no = 0;
        double base = 0;
        for (int c = 0; c < nc; c++) {
            least[c] = stock[c] || !c ? -worth[todo[x] * nc + c] - u[todo[x]] - v[c] : 1e300;
            way[c] = todo[x];
        }
        int end = -1;
        while (end < 0) {
            int c = -1;
            for (int d = 0; d < nc; d++)
                if (!done[d] && (c < 0 || least[d] < least[c])) c = d;
            base = least[c];
            if (left[c] > 0) {
                end = c;
                break;
            }
            done[c] = 1;
            order[no++] = c;
            for (int h = 0; h < holds[c]; h++) {
                const int i = held[c][h];
                /* the row's own column is tight: leaving it costs nothing but the others' reduced cost */
                for (int d = 0; d < nc; d++) {
                    if (done[d] || (d && !stock[d])) continue;
                    const double l = base - worth[i * nc + d] - u[i] - v[d];
                    if (l < least[d]) {
                        least[d] = l;
                        way[d] = i;
                    }
                }
            }
        }
        u[todo[x]] += base;
        for (int o = 0; o < no; o++) {
            const int c = order[o];
            const double d = base - least[c];
            for (int h = 0; h < holds[c]; h++) u[held[c][h]] += d;
            v[c] -= d;
        }
        left[end]--;
        for (int c = end;;) {
            const int i = way[c], from = to[i];
            to[i] = c;
            held[c][holds[c]++] = i;
            if (from < 0) break;
            for (int h = 0; h < holds[from]; h++)
                if (held[from][h] == i) {
                    held[from][h] = held[from][--holds[from]];
                    break;
                }
            c = from;
        }
    }
    for (int c = 0; price && c < nc; c++) price[c] = -v[c];
}

typedef struct {
    int n, board[SLOTS], arm[SLOTS]; /* arm -1: the root */
} Slots;

static Slots slots_of(const Team *t) {
    Slots s = {0};
    for (int b = 0; b < t->nb; b++) {
        s.board[s.n] = b;
        s.arm[s.n++] = -1;
        for (int a = 0; a < 3; a++)
            if (t->b[b].arm[a] && t->b[b].arm[a]->socket >= 0) {
                s.board[s.n] = b;
                s.arm[s.n++] = a;
            }
    }
    return s;
}

/* Whether a class in the root does anything for some arm of the board. */
static int root_does(const Board *bd, int c) {
    int some = bd->green->like[c] > 0;
    for (int j = 0; j < 3; j++)
        if (bd->arm[j]) some |= bd->arm[j]->root_like[c] > 0;
    return some;
}

/* Per slot and class, the board's worth with that class there and the rest of its cards as they are. */
static void slot_worths(Run *r, const Slots *s, int (*cls)[4], double *d) {
    Team *t = r->t;
    const int nc = t->nc;
    float x[POINTS], y[POINTS], w;
    struct Told *o = &r->told;
    const int same = o->vector == r->vector && o->z.price == r->z.price && o->z.bonus == r->z.bonus &&
                     o->z.pr == r->z.pr && o->z.yr == r->z.yr && o->sole == r->sole && !memcmp(o->sets, r->sets, sizeof r->sets);
    for (int i = 0; i < s->n; i++) {
        const int b = s->board[i], a = s->arm[i], k = r->k[b];
        if (same && !memcmp(o->cls[b], cls[b], sizeof cls[b]) && !memcmp(o->held[b], r->held[b], sizeof r->held[b])) continue;
        const Board *bd = &t->b[b];
        double *row = d + i * nc;
        if (a < 0) {
            const int armed = bd->arm[0] || bd->arm[1] || bd->arm[2];
            for (int c = 0; c < nc; c++) {
                int like = -1; /* a class already seen that does the same in every arm */
                for (int d = 0; d < c && like < 0; d++) {
                    int same = t->stock[d] && bd->green->like[d] == bd->green->like[c];
                    for (int j = 0; j < 3 && same; j++)
                        if (bd->arm[j]) same = bd->arm[j]->root_like[d] == bd->arm[j]->root_like[c];
                    if (same) like = d;
                }
                if (c && (!root_does(bd, c) || !t->stock[c])) row[c] = -1e18;
                else if (like >= 0) row[c] = row[like];
                else if (armed) row[c] = board_worth(r, b, (int[4]){c, cls[b][1], cls[b][2], cls[b][3]}, k);
                else row[c] = green_row(r, b, c)[bd->budget];
            }
            if (r->held[b][0] >= 0)
                for (int c = 0; c < nc; c++)
                    if (c != r->held[b][0]) row[c] = -1e18;
        } else {
            const float *rest = rest_of(r, b, cls[b], k, a, x, y);
            for (int c = 0; c < nc; c++) {
                const int like = bd->arm[a]->own_like[c];
                if (c && (like < 0 || !t->stock[c])) row[c] = -1e18;
                else if (a == r->arm_held && r->held[b][1] >= 0 && r->held[b][1] != c) row[c] = -1e18;
                else if (like != c && t->stock[like]) row[c] = row[like];
                else {
                    const float *f = arm_row(r, b, a, cls[b][0], c, k, &w, 0);
                    row[c] = meet(rest, f, w, bd->arm[a]->points, bd->budget);
                }
            }
        }
    }
    o->vector = r->vector;
    o->sole = r->sole;
    o->z = r->z;
    memcpy(o->sets, r->sets, sizeof r->sets);
    memcpy(o->cls, cls, sizeof o->cls);
    memcpy(o->held, r->held, sizeof o->held);
}

static double boards_worth(Run *r, int (*cls)[4]) {
    double v = 0;
    for (int b = 0; b < r->t->nb; b++) v += board_worth(r, b, cls[b], r->k[b]);
    return v;
}

/* The cards dealt again at the prices, until no better deal is found. */
static double deal(Run *r, const Slots *s, int (*cls)[4], int rounds) {
    Team *t = r->t;
    const int nc = t->nc;
    double *d = r->worths;
    double now = boards_worth(r, cls);
    for (int turn = 0; turn < rounds; turn++) {
        slot_worths(r, s, cls, d);
        int to[SLOTS], next[BOARDS][4], changed = 0;
        assign(s->n, nc, d, t->stock, to, 0);
        memcpy(next, cls, sizeof next);
        for (int i = 0; i < s->n; i++) {
            changed |= cls[s->board[i]][s->arm[i] + 1] != to[i];
            next[s->board[i]][s->arm[i] + 1] = to[i];
        }
        if (!changed) break;
        double v = boards_worth(r, next);
        if (v <= now + 1e-1) {
            /* the slots of one board share its points: the best single change or exchange instead */
            int left[CLASSES], bi = -1, bj = -1, bc = 0;
            double best = 1;
            memcpy(left, t->stock, sizeof left);
            for (int i = 0; i < s->n; i++) left[cls[s->board[i]][s->arm[i] + 1]]--;
            for (int i = 0; i < s->n; i++) {
                const int ci = cls[s->board[i]][s->arm[i] + 1];
                const double here = d[i * nc + ci];
                for (int c = 0; c < nc; c++)
                    if (c != ci && (!c || left[c] > 0) && d[i * nc + c] - here > best) {
                        best = d[i * nc + c] - here;
                        bi = i;
                        bj = -1;
                        bc = c;
                    }
                for (int j = i + 1; j < s->n; j++) {
                    const int cj = cls[s->board[j]][s->arm[j] + 1];
                    if (s->board[i] == s->board[j] || ci == cj) continue;
                    const double g = d[i * nc + cj] - here + d[j * nc + ci] - d[j * nc + cj];
                    if (g > best) {
                        best = g;
                        bi = i;
                        bj = j;
                    }
                }
            }
            if (bi < 0) break;
            memcpy(next, cls, sizeof next);
            if (bj < 0)
                next[s->board[bi]][s->arm[bi] + 1] = bc;
            else {
                next[s->board[bi]][s->arm[bi] + 1] = cls[s->board[bj]][s->arm[bj] + 1];
                next[s->board[bj]][s->arm[bj] + 1] = cls[s->board[bi]][s->arm[bi] + 1];
            }
            v = boards_worth(r, next);
            if (v <= now + 1e-1) break;
        }
        memcpy(cls, next, sizeof next);
        now = v;
    }
    return now;
}

/* ---- the points and the green units, the cards and the cooldown counts given ---- */

static void rest_split(Run *r, int b, const int *cls, int k, Rest *o) {
    const Board *bd = &r->t->b[b];
    const int top = bd->budget;
    float mine[POINTS];
    memset(o, 0, sizeof *o);
    for (int a = 0; a < 3; a++) {
        if (!bd->arm[a]) continue;
        const int points = bd->arm[a]->points < top ? bd->arm[a]->points : top;
        float w;
        const float *raw = arm_table(bd->arm[a], cls[0], cls[a + 1]) + (a == BLUE ? k * (bd->arm[a]->points + 1) : 0);
        const float *f = arm_row(r, b, a, cls[0], cls[a + 1], k, &w, mine);
        const float *s = a == RED ? arm_second(bd->arm[a], cls[0], cls[a + 1]) : 0;
        Rest n;
        int32_t at[POINTS];
        for (int p = 0; p <= top; p++) {
            n.value[p] = NO;
            at[p] = 0;
        }
        for (int q = 0; q <= points; q++) {
            if (f[q] < NO / 2 || (q && f[q] == f[q - 1])) continue;
            const float x = w * f[q];
            const float *restrict from = o->value;
            float *restrict to = n.value + q;
            int32_t *restrict ta = at + q;
            for (int p = 0; p <= top - q; p++) {
                const float v = from[p] + x;
                const int better = v > to[p];
                ta[p] = better ? q : ta[p];
                to[p] = better ? v : to[p];
            }
        }
        for (int p = 0; p <= top; p++) {
            const int q = at[p];
            n.power[p] = o->power[p - q] + (a == BLUE ? raw[q] : a == RED ? raw[q] - bd->arm[a]->rate * s[q] : 0);
            n.bonus[p] = o->bonus[p - q] + (a == YELLOW ? raw[q] : 0);
            n.skill[p] = o->skill[p - q] + (a == RED ? s[q] : 0);
            for (int i = 0; i < 3; i++) n.p[p][i] = i == a ? (int16_t)q : o->p[p - q][i];
        }
        memcpy(o->value, n.value, (top + 1) * sizeof(float));
        memcpy(o->power, n.power, (top + 1) * sizeof(float));
        memcpy(o->bonus, n.bonus, (top + 1) * sizeof(float));
        memcpy(o->skill, n.skill, (top + 1) * sizeof(float));
        memcpy(o->p, n.p, (top + 1) * sizeof n.p[0]);
    }
}

/* `yellow`: only the boards a new part of the bonus moves. */
static void split_all(Run *r, int (*cls)[4], int yellow) {
    for (int b = 0; b < r->t->armed; b++)
        if (!yellow || r->t->b[b].arm[YELLOW]) rest_split(r, b, cls[b], r->k[b], &r->rest[b]);
}

/* Per board, each green purchase with the best of the rest in the points it leaves. */
static void lists(Run *r, int (*cls)[4]) {
    const Team *t = r->t;
    const float w = (float)(UNIT / r->z.pr);
    for (int b = 0; b < t->nb; b++) {
        const Greens *g = greens_of(t, b, cls[b][0]);
        List *l = &r->list[b];
        int *same = &r->twin[b];
        const GreenArm *a = t->b[b].green;
        const int room = t->b[b].budget < a->points ? t->b[b].budget : a->points;
        for (*same = t->armed; *same < b; ++*same) {
            const Board *o = &t->b[*same];
            if (o->green == a && r->sets[*same] == r->sets[b] && a->like[cls[*same][0]] == a->like[cls[b][0]] &&
                (o->budget < a->points ? o->budget : a->points) == room)
                break;
        }
        if (*same < b) continue;
        *same = b;
        l->n = 0;
        for (int i = 0; i < g->n && l->n < ENTRIES; i++) {
            const Green *e = g->e + i;
            const int p = t->b[b].budget - e->p;
            if (p < 0 || !(r->sets[b] >> e->sub & 1) || (b < t->armed && r->rest[b].value[p] < NO / 2)) continue;
            l->v[l->n] = e->val * w + (b < t->armed ? r->rest[b].value[p] : 0);
            l->q[l->n] = e->q;
            l->entry[l->n++] = (int16_t)i;
        }
    }
}

/* Which generation nodes each board holds: at the prices, the best sum of the boards' worths and of the
 * generations' own, each up to its cap. Sets of members that share a board are weighed together; a place
 * per sum of what they get, in steps of `t->group_step`. Returns whether a board changed. */
static int choose_groups(Run *r, int (*cls)[4]) {
    const Team *t = r->t;
    const float w = (float)(UNIT / r->z.pr), price = (float)r->z.price;
    const int cap = (int)(t->group_cap / t->group_step + 0.5), side = cap + 1;
    float worth[BOARDS][8];
    uint8_t sets[BOARDS];
    int team[GENS];
    for (int g = 0; g < t->ng; g++) team[g] = g;
    for (int b = 0; b < t->nb; b++) {
        int first = -1;
        sets[b] = 0xff;
        for (int g = 0; g < t->ng; g++) {
            if (t->b[b].group[7][g] <= 0) continue;
            if (first < 0) first = team[g];
            else
                for (int h = 0, old = team[g]; h < t->ng; h++)
                    if (team[h] == old) team[h] = first;
        }
        if (first < 0) continue;
        const Greens *g = greens_of(t, b, cls[b][0]);
        for (int i = 0; i < 8; i++) worth[b][i] = NO;
        for (int i = 0; i < g->n; i++) {
            const Green *e = g->e + i;
            const int p = t->b[b].budget - e->p;
            if (p < 0) continue;
            const float v = e->val * w - price * e->q + (b < t->armed ? r->rest[b].value[p] : 0);
            if (v > worth[b][e->sub]) worth[b][e->sub] = v;
        }
    }
    for (int own = 0; own < t->ng; own++) {
        int dim[GENS], nd = 0, size = 1, some[BOARDS], n = 0;
        for (int g = 0; g < t->ng; g++)
            if (team[g] == own && nd < 3) {
                dim[nd++] = g;
                size *= side;
            }
        if (!nd) continue;
        for (int b = 0; b < t->nb; b++)
            for (int d = 0; d < nd; d++)
                if (t->b[b].group[7][dim[d]] > 0) {
                    some[n++] = b;
                    break;
                }
        if (!n) continue;
        float *now = malloc(2 * size * sizeof *now), *next = now + size, *mem = now;
        int8_t *way = malloc((size_t)n * size);
        int *from = malloc((size_t)n * size * sizeof *from);
        int start = 0;
        for (int d = 0; d < nd; d++) {
            const int x = (int)(t->group0[dim[d]] / t->group_step + 0.5);
            start = start * side + (x < cap ? x : cap);
        }
        for (int i = 0; i < size; i++) now[i] = NO;
        now[start] = 0;
        for (int j = 0; j < n; j++) {
            const int b = some[j];
            for (int i = 0; i < size; i++) next[i] = NO;
            int step[8][3];
            for (int x = 0; x < 8; x++)
                for (int d = 0; d < nd; d++) step[x][d] = (int)(t->b[b].group[x][dim[d]] / t->group_step + 0.5);
            for (int i = 0; i < size; i++) {
                if (now[i] < NO / 2) continue;
                int at[3];
                for (int d = nd - 1, rest = i; d >= 0; d--, rest /= side) at[d] = rest % side;
                for (int x = 0; x < 8; x++) {
                    if (worth[b][x] < NO / 2) continue;
                    int to = 0;
                    for (int d = 0; d < nd; d++) {
                        const int y = at[d] + step[x][d];
                        to = to * side + (y < cap ? y : cap);
                    }
                    const float v = now[i] + worth[b][x];
                    if (v > next[to]) {
                        next[to] = v;
                        way[j * size + to] = (int8_t)x;
                        from[j * size + to] = i;
                    }
                }
            }
            float *swap = now;
            now = next;
            next = swap;
        }
        int best = -1;
        float top = NO;
        for (int i = 0; i < size; i++) {
            if (now[i] < NO / 2) continue;
            float v = now[i];
            for (int d = nd - 1, rest = i; d >= 0; d--, rest /= side)
                v += (float)(w * t->group_worth[dim[d]] * t->group_step) * (rest % side);
            if (v > top) {
                top = v;
                best = i;
            }
        }
        for (int j = n - 1; j >= 0 && best >= 0; j--) {
            const int x = way[j * size + best], b = some[j];
            sets[b] = 0;
            for (int y = 0; y < 8; y++) { /* the sets that give the same */
                int same = 1;
                for (int g = 0; g < t->ng; g++) same &= t->b[b].group[y][g] == t->b[b].group[x][g];
                sets[b] |= (uint8_t)(same << y);
            }
            best = from[j * size + best];
        }
        free(mem);
        free(way);
        free(from);
    }
    const int changed = memcmp(sets, r->sets, t->nb) != 0;
    memcpy(r->sets, sets, t->nb);
    return changed;
}

/* The best purchase of each board at the green price, of those worth the same the one of fewest units (what the
 * price is found with: `find_price`'s hulls); returns the units they ask for. */
static int choose(const Run *r, float price, int *at) {
    int q = 0;
    for (int b = 0; b < r->t->nb; b++) {
        const List *l = &r->list[r->twin[b]];
        float best = -1e30f;
        if (r->twin[b] != b) {
            at[b] = at[r->twin[b]];
            q += l->q[at[b]];
            continue;
        }
        for (int i = 0; i < l->n; i++) {
            const float v = l->v[i] - price * l->q[i];
            if (v > best || (v == best && l->q[i] < l->q[at[b]])) {
                best = v;
                at[b] = i;
            }
        }
        q += l->q[at[b]];
    }
    return q;
}

/* The lowest green price at which the units fit: only the corners of each list's hull are ever chosen, so
 * the price is found on them, one step of a corner at a time. Returns 0 where not even the least each board can ask
 * for fits: the sets of generation nodes are chosen before the units are counted. */
static int find_price(Run *r, int *at) {
    const Team *t = r->t;
    float *slope = r->slope;
    int16_t *gain = r->gain;
    int n = 0, asked = 0, least = 0, from[BOARDS], many[BOARDS], ask[BOARDS], low[BOARDS];
    r->z.price = 0;
    for (int b = 0; b < t->nb; b++) {
        const List *l = &r->list[r->twin[b]];
        const int same = r->twin[b];
        if (same != b) {
            many[b] = many[same] < BOARDS * 64 - n ? many[same] : BOARDS * 64 - n;
            asked += ask[b] = ask[same];
            least += low[b] = low[same];
            memcpy(slope + n, slope + from[same], many[b] * sizeof *slope);
            memcpy(gain + n, gain + from[same], many[b] * sizeof *gain);
            n += many[b];
            continue;
        }
        float best[256];
        int16_t hull[256];
        int most = 0, h = 0;
        for (int q = 0; q < 256; q++) best[q] = NO;
        for (int i = 0; i < l->n; i++) {
            if (l->v[i] > best[l->q[i]]) best[l->q[i]] = l->v[i];
            if (l->q[i] > most) most = l->q[i];
        }
        for (int q = 0; q <= most; q++) {
            if (best[q] < NO / 2 || (h && best[q] <= best[hull[h - 1]])) continue;
            while (h > 1 && (best[hull[h - 1]] - best[hull[h - 2]]) * (q - hull[h - 1]) <=
                                (best[q] - best[hull[h - 1]]) * (hull[h - 1] - hull[h - 2]))
                h--;
            hull[h++] = (int16_t)q;
        }
        if (!h) return 0;
        asked += ask[b] = hull[h - 1];
        least += low[b] = hull[0];
        from[b] = n;
        for (int i = 1; i < h && n < BOARDS * 64; i++) {
            slope[n] = (best[hull[i]] - best[hull[i - 1]]) / (hull[i] - hull[i - 1]);
            gain[n++] = (int16_t)(hull[i] - hull[i - 1]);
        }
        many[b] = n - from[b];
    }
    if (least > t->units) return 0;
    if (asked > t->units) {
        /* the steps under the price are given back: the lowest price that gives back enough */
        float low = 0, high = 0;
        for (int i = 0; i < n; i++) high = slope[i] > high ? slope[i] : high;
        for (int turn = 0; turn < 40; turn++) {
            const float mid = (low + high) / 2;
            int left = asked;
            float under = 0, over = 1e30f;
            for (int i = 0; i < n; i++) {
                const int out = slope[i] <= mid;
                left -= out ? gain[i] : 0;
                under = out && slope[i] > under ? slope[i] : under;
                over = !out && slope[i] < over ? slope[i] : over;
            }
            if (left > t->units) low = over; /* the next step must go too */
            else high = under;
            if (low >= high) break;
        }
        r->z.price = high + 1e-3f * high + 1e-3f;
    }
    if (choose(r, (float)r->z.price, at) > t->units && asked > t->units) {
        for (int turn = 0; choose(r, (float)r->z.price, at) > t->units; turn++) {
            if (turn == 1100) return 0;
            r->z.price *= turn < 1000 ? 1.001 : 1.5;
        }
    }
    return 1;
}

/* The plan's exact numbers: `at` each board's place in its list. */
static double judge(const Run *r, int (*cls)[4], const int *at, double *power, double *bonus, double *skill,
                    double *groups) {
    const Team *t = r->t;
    *power = t->p0;
    *bonus = t->y0;
    *skill = 0;
    for (int g = 0; g < t->ng; g++) groups[g] = t->group0[g];
    for (int b = 0; b < t->nb; b++) {
        const Green *e = greens_of(t, b, cls[b][0])->e + r->list[r->twin[b]].entry[at[b]];
        *power += e->val;
        if (b < t->armed) {
            const int p = t->b[b].budget - e->p;
            *power += r->rest[b].power[p];
            *bonus += r->rest[b].bonus[p];
            *skill += r->rest[b].skill[p];
        }
        for (int g = 0; g < t->ng; g++) groups[g] += t->b[b].group[e->sub][g];
    }
    for (int g = 0; g < t->ng; g++) *power += t->group_worth[g] * fmin(groups[g], t->group_cap);
    return UNIT * (log(*power) + log(1 + fmin(*bonus, t->cap)) + log_w(t, r->vector, *skill));
}

/* The best purchase of all the boards within the units, their lists' worths added up: starting from what the
 * price gives (`at`), a place per number of units gained or given back on the way, and only the purchases
 * that could still beat it. */
static void spend(const Run *r, int *at) {
    enum { WIDE = 48, MOST = 1024 };
    const Team *t = r->t;
    const float price = (float)r->z.price;
    if (r->z.price <= 0) return;
    int spent = 0, base[BOARDS];
    for (int b = 0; b < t->nb; b++) spent += base[b] = r->list[r->twin[b]].q[at[b]];
    const int over = t->units - spent;
    const float gap = price * over + 1e-2f;
    /* boards alike change their purchase at one price, all of them: `over` may be large */
    const int row = 2 * WIDE + 1 + over < MOST ? 2 * WIDE + 1 + over : MOST;
    float mem[2][MOST], *now = mem[0], *next = mem[1];
    int16_t way[BOARDS][MOST];
    int low = WIDE, high = WIDE;
    for (int u = 0; u < row; u++) now[u] = NO;
    now[WIDE] = 0;
    for (int b = 0; b < t->nb; b++) {
        const List *l = &r->list[r->twin[b]];
        const float top = l->v[at[b]] - price * base[b];
        int far = low, near = high;
        for (int u = 0; u < row; u++) next[u] = NO;
        for (int i = 0; i < l->n; i++) {
            const float lost = top - (l->v[i] - price * l->q[i]);
            if (lost > gap) continue;
            const int d = l->q[i] - base[b];
            const int from = low + d < 0 ? -d : low, to = high + d >= row ? row - 1 - d : high;
            float *restrict tv = next + d;
            int16_t *restrict tw = way[b] + d;
            for (int u = from; u <= to; u++) {
                const float v = now[u] - lost;
                const int better = v > tv[u];
                tw[u] = better ? (int16_t)i : tw[u];
                tv[u] = better ? v : tv[u];
            }
            if (from <= to) {
                if (from + d < far) far = from + d;
                if (to + d > near) near = to + d;
            }
        }
        low = far;
        high = near;
        float *swap = now;
        now = next;
        next = swap;
    }
    int best = -1;
    float value = NO;
    for (int u = low; u <= high && u - WIDE <= over; u++)
        if (now[u] > NO / 2 && now[u] + price * (u - WIDE) > value) {
            value = now[u] + price * (u - WIDE);
            best = u;
        }
    for (int b = t->nb - 1; b >= 0 && best >= 0; b--) {
        at[b] = way[b][best];
        best -= r->list[r->twin[b]].q[at[b]] - base[b];
    }
}

static int left_over(const Run *r, const int *at) {
    int left = r->t->units;
    for (int b = 0; b < r->t->nb; b++) left -= r->list[r->twin[b]].q[at[b]];
    return left;
}

/* The purchase at the splits as they are, judged by the product itself: `plan` and `kept` (its prices) are
 * bettered in place. Returns the song bonus the price's own purchase asks for. */
static double settle(Run *r, int (*cls)[4], Plan *plan, Prices *kept, double *best, double floor) {
    Team *t = r->t;
    double power, bonus = 0, skill, groups[GENS];
    int at[BOARDS];
    for (int again = 0; again < 4; again++) {
        if (!choose_groups(r, cls) && again) break;
        lists(r, cls);
        double price = r->z.price;
        for (int dear = 0; !find_price(r, at); dear++) { /* the sets chosen ask for too much: chosen dearer, then any */
            if (dear > 24) return bonus;
            r->z.price = price = price * 1.4 + 1;
            if (dear < 24) choose_groups(r, cls);
            else memset(r->sets, 0xff, sizeof r->sets);
            lists(r, cls);
        }
    }
    for (int exact = 0; exact < 2; exact++) {
        /* what the units left over could pay at the price, at most */
        if (exact && judge(r, cls, at, &power, &bonus, &skill, groups) + r->z.price * left_over(r, at) <= fmax(*best, floor)) break;
        if (exact) spend(r, at);
        const double v = judge(r, cls, at, &power, &bonus, &skill, groups);
        if (v <= *best) continue;
        *best = v;
        *kept = r->z;
        kept->pr = power;
        kept->yr = fmin(bonus, t->cap);
        plan->value = v;
        plan->power = power;
        plan->bonus = bonus;
        plan->skill = skill;
        memcpy(plan->cls, cls, sizeof plan->cls);
        memcpy(plan->k, r->k, sizeof plan->k);
        for (int b = 0; b < t->nb; b++) {
            const List *l = &r->list[r->twin[b]];
            const Green *e = greens_of(t, b, cls[b][0])->e + l->entry[at[b]];
            plan->entry[b] = l->entry[at[b]];
            plan->q[b] = e->q;
            plan->p[b][0] = e->p;
            for (int a = 0; a < 3; a++) plan->p[b][a + 1] = b < t->armed ? r->rest[b].p[t->b[b].budget - e->p][a] : 0;
        }
    }
    return bonus;
}

/* What each board gives of the song bonus under the plan; returns the sum. */
static double bonuses(const Team *t, const Plan *plan, double *gives) {
    double total = t->y0;
    for (int b = 0; b < t->armed; b++) {
        Arm *y = t->b[b].arm[YELLOW];
        gives[b] = 0;
        if (!y) continue;
        const int p = plan->p[b][YELLOW + 1] < y->points ? plan->p[b][YELLOW + 1] : y->points;
        gives[b] = arm_table(y, plan->cls[b][0], plan->cls[b][YELLOW + 1])[p];
        total += gives[b];
    }
    return total;
}

/* The best points and green units under those cards and cooldown counts: the parts of the bonus and of the
 * generations that count are looked for, and each one's purchase is judged. */
static double finish(Run *r, int (*cls)[4], Plan *plan, double *asked, double floor) {
    Team *t = r->t;
    double low = 0, high = 1, best = 0, gives[BOARDS];
    Prices kept = r->z;
    split_all(r, cls, 0);
    for (int turn = 0; turn < 14; turn++) {
        const double bonus = settle(r, cls, plan, &kept, &best, floor);
        if (!turn) *asked = bonus;
        if (t->cap <= 0 || r->sole >= 0 || r->near) break;
        if (bonus > t->cap) high = r->z.bonus;
        else if (r->z.bonus >= 1) break;
        else low = r->z.bonus;
        if (high - low < 0.03) break;
        r->z.bonus = (low + high) / 2;
        split_all(r, cls, 1);
    }
    if (best <= 0) { /* nothing fits the units: `plan` was not written */
        r->z = kept;
        return 0;
    }
    /* several boards give the bonus: each by the capped bonus itself, what the others give held */
    if (t->cap > 0 && r->sole < 0 && (r->near || best > floor - MARGIN)) {
        int still = 0;
        for (int b = 0, n = 0; n < 3 * t->armed && still < t->armed; n++, b = (b + 1) % t->armed) {
            still++;
            if (!t->b[b].arm[YELLOW]) continue;
            const double was = best, total = bonuses(t, plan, gives);
            r->z = kept;
            curve_of(r, b, total - gives[b]);
            split_all(r, cls, 1);
            settle(r, cls, plan, &kept, &best, floor);
            if (best > was) still = 0;
        }
        r->sole = -1;
    }
    r->z = kept;
    return best;
}

/* The Expected: the blue arms' tables, and the leader's rate node, at what a unit of each ACTIVE's rate is
 * worth in power at the vector. */
static void rate_actives(Run *r, double power) {
    Team *t = r->t;
    double lead = 0, given = 0;
    if (!t->expected) return;
    r->told.vector = -1;
    for (int b = 0; b < t->armed; b++)
        if (t->b[b].arm[BLUE]) t->b[b].arm[BLUE]->next = 0;
    for (int a = 0; a < t->actives; a++) {
        const double here = t->w[r->vector], step = 0.1;
        const double worth = power * (walked(t, r->vector, t->s0, a, step) - here) / (here * step);
        lead += worth;
        given += worth * t->rate0[a];
        if (t->blue_of[a] >= 0) t->b[t->blue_of[a]].arm[BLUE]->next += (float)worth;
    }
    for (int b = 0; b < t->armed; b++) {
        Arm *blue = t->b[b].arm[BLUE], *red = t->b[b].arm[RED];
        if (blue && blue->more && fabs(blue->next - blue->rate) > 0.02 * fabs(blue->next)) arm_rate(blue, blue->next);
        if (red && t->lead_node >= 0) {
            red->base[t->lead_node] = (float)(lead * t->lead_rate);
            arm_rate(red, red->rate);
        }
    }
    t->p0 = t->p_real - given; /* the moves hold those rates already */
}

/* The red arms' tables at what a unit of skill effect up is worth in power there. */
static int rate_skill(Run *r, double power, double skill) {
    const Team *t = r->t;
    int changed = 0;
    if (t->s1 == t->s0) return 0;
    const double h = 0.1;
    const double rate = power * (log_w(t, r->vector, skill + h) - log_w(t, r->vector, skill - h)) / (2 * h);
    for (int b = 0; b < t->armed; b++) {
        Arm *a = t->b[b].arm[RED];
        if (!a || fabs(a->rate - rate) < 0.03 * rate) continue;
        arm_rate(a, (float)rate);
        changed = 1;
    }
    if (changed) r->told.vector = -1;
    return changed;
}

/* The best purchase at the vector: the part of the bonus that counts is looked for with the cards dealt again
 * at each. `best` and `kept` (its prices) are bettered in place. */
static double by_parts(Run *r, const Slots *s, int (*cls)[4], Plan *best, Prices *kept, int turns, double floor) {
    const Team *t = r->t;
    double v = 0, low = 0, high = 1, asked = 0;
    Plan mine;
    for (int turn = 0; turn < turns; turn++) {
        int was[BOARDS][4];
        const double part = r->z.bonus;
        memcpy(was, cls, sizeof was);
        price_greens(r);
        deal(r, s, cls, 6);
        const int same = !memcmp(was, cls, sizeof was);
        double got;
        got = finish(r, cls, &mine, &asked, floor);
        if (got > v) v = got;
        if (floor > 0 && got < floor - MARGIN) break;
        if (got > best->value) {
            *best = mine;
            *kept = r->z;
            kept->bonus = part;
        }
        r->z.bonus = part;
        const int parts = t->cap > 0 && r->sole < 0;
        if (parts && asked > t->cap) high = part;
        else if (parts && part < 1) low = part;
        else if (same && turn) break;
        else continue;
        if (part >= 1) r->z.bonus = 0.7;
        else if (part >= high) r->z.bonus = low > 0 ? (low + high) / 2 : 0.7 * part;
        else r->z.bonus = high < 1 ? (low + high) / 2 : fmin(1, 1.2 * part);
        if (high - low < 0.02) break;
    }
    return v;
}

/* Cards named for some slots, the rest of the deal as it is: whatever other slot holds one of them gives it up.
 * 0: more of a class than there are. */
static int name_cards(const Team *t, const Slots *s, int (*cls)[4], const int *board, const int *slot, const int *c, int n) {
    int mine[SLOTS] = {0};
    for (int j = 0; j < n; j++) {
        cls[board[j]][slot[j]] = 0;
        for (int o = 0; o < s->n; o++) mine[o] |= s->board[o] == board[j] && s->arm[o] + 1 == slot[j];
    }
    for (int j = 0; j < n; j++) {
        if (!c[j]) continue;
        int asked = 0, free = t->stock[c[j]];
        for (int i = 0; i < n; i++) asked += c[i] == c[j];
        for (int o = 0; o < s->n; o++) free -= !mine[o] && cls[s->board[o]][s->arm[o] + 1] == c[j];
        if (asked > t->stock[c[j]]) return 0;
        for (int o = 0; o < s->n && free < asked; o++)
            if (!mine[o] && cls[s->board[o]][s->arm[o] + 1] == c[j]) {
                cls[s->board[o]][s->arm[o] + 1] = 0;
                free++;
            }
    }
    for (int j = 0; j < n; j++) cls[board[j]][slot[j]] = c[j];
    return 1;
}

enum { STEPS = 400, ROOMY = 520 }; /* past the cap too: deals that pass it by different amounts are different deals */
typedef struct {
    float v, gives;
    int16_t root, own, bare; /* `bare`: the slot of another arm left empty with it, for the deal to fill (0: none) */
} Way;

/* The boards that give the song bonus: a card reaches several of its nodes and the bonus stops at a cap, so its
 * sum moves in lumps no price tells apart. Per board and per amount of bonus (a STEPS-th of the cap), the best
 * root's card and yellow's card, what they are worth elsewhere taken off; the boards' ways are added up exactly,
 * and the rest is dealt again around the most promising sums. */
static int singers(Run *r, const Slots *s, Plan *best, Prices *kept) {
    Team *t = r->t;
    const double was = best->value, unit = t->cap / STEPS;
    const Plan from = *best;
    const Prices at = *kept;
    int cls[BOARDS][4], to[SLOTS], who[SINGERS], m = 0;
    double price[CLASSES];
    r->home = -1;
    r->z = at;
    price_greens(r);
    r->home = r->green == r->greens[1];
    memcpy(cls, from.cls, sizeof cls);
    slot_worths(r, s, cls, r->worths);
    assign(s->n, t->nc, r->worths, t->stock, to, price);
    for (int b = 0; b < t->armed && m < SINGERS; b++)
        if (t->b[b].arm[YELLOW]) who[m++] = b;
    Way (*way)[ROOMY + 1] = malloc(m * sizeof *way);
    float (*sum)[ROOMY + 1] = malloc((m + 1) * sizeof *sum);
    float (*real)[ROOMY + 1] = malloc((m + 1) * sizeof *real); /* the sums themselves: a step is only their place */
    int16_t (*part)[ROOMY + 1] = malloc(m * sizeof *part), (*back)[ROOMY + 1] = malloc(m * sizeof *back);
    for (int i = 0; i < m; i++) {
        const int b = who[i], *now = from.cls[b];
        const Board *bd = &t->b[b];
        Arm *y = bd->arm[YELLOW];
        for (int u = 0; u <= ROOMY; u++) way[i][u] = (Way){NO, 0, 0, 0, 0};
        for (int x = 0; x < t->nc; x++) {
            if (x && (!t->stock[x] || !(root_does(bd, x) || x == now[0]))) continue;
            /* another root may ask for no card in another arm, whose nodes it leaves out of reach */
            for (int bare = 0; bare < 4; bare++) {
                if (bare == YELLOW + 1 || (bare && (x == now[0] || !now[bare]))) continue;
                float one[POINTS], two[POINTS];
                int mine[4] = {x, now[1], now[2], now[3]};
                if (bare) mine[bare] = 0;
                const float *rest = rest_of(r, b, mine, from.k[b], YELLOW, one, two);
                for (int c = 0; c < t->nc; c++) {
                    if (c && (y->socket < 0 || y->own_like[c] < 0 || !t->stock[c] || (x == c && t->stock[c] < 2))) continue;
                    const float *f = arm_table(y, x, c);
                    for (int q = 0; q <= y->points && q <= bd->budget; q++) {
                        if (f[q] < NO / 2 || (q && f[q] == f[q - 1])) continue;
                        int u = (int)(f[q] / unit + 1e-3);
                        if (u > ROOMY) u = ROOMY;
                        const float v = (float)(rest[bd->budget - q] - price[x] - price[c]);
                        if (v > way[i][u].v) way[i][u] = (Way){v, f[q], (int16_t)x, (int16_t)c, (int16_t)bare};
                    }
                }
            }
        }
    }
    for (int u = 0; u <= ROOMY; u++) sum[0][u] = NO;
    int start = (int)(t->y0 / unit + 1e-3);
    sum[0][start < ROOMY ? start : ROOMY] = 0;
    real[0][start < ROOMY ? start : ROOMY] = (float)t->y0;
    for (int i = 0; i < m; i++) {
        for (int u = 0; u <= ROOMY; u++) sum[i + 1][u] = NO;
        for (int u = 0; u <= ROOMY; u++) {
            if (way[i][u].v < NO / 2) continue;
            for (int w = 0; w <= ROOMY; w++) {
                if (sum[i][w] < NO / 2) continue;
                const float gives = real[i][w] + way[i][u].gives;
                const int whole = (int)(gives / unit + 1e-3), all = whole < ROOMY ? whole : ROOMY;
                const float v = sum[i][w] + way[i][u].v;
                if (v > sum[i + 1][all]) {
                    sum[i + 1][all] = v;
                    real[i + 1][all] = gives;
                    part[i][all] = (int16_t)u;
                    back[i][all] = (int16_t)w;
                }
            }
        }
    }
    float top = NO;
    for (int u = 0; u <= ROOMY; u++) {
        if (sum[m][u] < NO / 2) continue;
        sum[m][u] += (float)(UNIT * log(1 + fmin(real[m][u], t->cap)));
        top = sum[m][u] > top ? sum[m][u] : top;
    }
    int seen[64][3 * SINGERS], ns = 0;
    for (int tries = 0; tries < LUMPS && ns < 64; ) {
        int u = 0;
        for (int w = 1; w <= ROOMY; w++)
            if (sum[m][w] > sum[m][u]) u = w;
        if (sum[m][u] < NO / 2 || sum[m][u] < top - MARGIN) break;
        sum[m][u] = NO;
        int board[2 * SINGERS], slot[2 * SINGERS], c[3 * SINGERS], w = u;
        for (int i = m - 1; i >= 0; i--) {
            const int mine = part[i][w];
            board[2 * i] = board[2 * i + 1] = who[i];
            slot[2 * i] = 0;
            slot[2 * i + 1] = YELLOW + 1;
            c[2 * i] = way[i][mine].root;
            c[2 * i + 1] = way[i][mine].own;
            c[2 * m + i] = way[i][mine].bare;
            w = back[i][w];
        }
        int same = 0;
        for (int k = 0; k < ns && !same; k++) same = !memcmp(seen[k], c, 3 * m * sizeof *c);
        if (same) continue;
        memcpy(seen[ns++], c, 3 * m * sizeof *c);
        memcpy(cls, from.cls, sizeof cls);
        if (!name_cards(t, s, cls, board, slot, c, 2 * m)) continue;
        for (int i = 0; i < m; i++)
            if (c[2 * m + i]) cls[who[i]][c[2 * m + i]] = 0;
        if (!memcmp(cls, from.cls, sizeof cls)) continue;
        tries++;
        r->arm_held = YELLOW;
        for (int i = 0; i < m; i++) {
            r->held[who[i]][0] = c[2 * i];
            r->held[who[i]][1] = c[2 * i + 1];
        }
        r->z = at;
        r->near = 1;
        by_parts(r, s, cls, best, kept, 2, best->value);
        r->near = 0;
        for (int i = 0; i < m; i++) r->held[who[i]][0] = r->held[who[i]][1] = -1;
    }
    /* a board without its own yellow card, the others to make up for it: what a card is worth elsewhere is told
     * with the deal as it is, and the rest of the deal changes with this */
    for (int i = 0; m > 1 && i < m; i++) {
        const int b = who[i];
        if (!best->cls[b][YELLOW + 1]) continue;
        memcpy(cls, best->cls, sizeof cls);
        cls[b][YELLOW + 1] = 0;
        r->arm_held = YELLOW;
        r->held[b][0] = cls[b][0];
        r->held[b][1] = 0;
        r->z = at;
        r->near = 1;
        by_parts(r, s, cls, best, kept, 2, best->value);
        r->near = 0;
        r->held[b][0] = r->held[b][1] = -1;
    }
    free(way);
    free(sum);
    free(real);
    free(part);
    free(back);
    return best->value > was;
}

/* Whether the team is within what a purchase holds: a board of the vector needs a row of its blue table for every
 * count, 0 to 3, and every arm the team's classes. */
static int readable(const Team *t, const int *k0) {
    int slots = t->nb, sing = 0;
    if (t->nb < 0 || t->nb > BOARDS || t->armed < 0 || t->armed > t->nb || t->nc < 1 || t->nc > CLASSES) return 0;
    if (t->ng < 0 || t->ng > GENS || t->digits < 0 || t->digits > DIGITS || t->actives < 0 || t->actives > GENS) return 0;
    if (t->ng && !(t->group_step > 0 && t->group_cap / t->group_step + 0.5 < PLACES)) return 0;
    for (int b = 0; b < t->nb; b++) {
        const Board *bd = &t->b[b];
        if (bd->budget < 0 || bd->budget >= POINTS || !bd->green || bd->green->nc != t->nc) return 0;
        for (int a = 0; a < 3; a++) {
            const Arm *arm = bd->arm[a];
            if (!arm) continue;
            if (b >= t->armed || arm->nc != t->nc || arm->points >= POINTS) return 0;
            slots += arm->socket >= 0;
            sing += a == YELLOW;
        }
        if (bd->digit >= t->digits || k0[b] < 0 || k0[b] > (bd->digit < 0 ? 0 : 3)) return 0;
        if (bd->digit >= 0 && (!bd->arm[BLUE] || bd->arm[BLUE]->units < 3)) return 0;
    }
    return slots <= SLOTS && sing <= SINGERS;
}

/* The team's purchase: `best` its boards and cards, `power_guess` the power the logarithms are first taken
 * at, `k0` the cooldown nodes each board begins with. Returns the logarithm of the product, in millionths; 0:
 * no purchase, or a team past what one holds (`readable`). */
double hd_buy_team(Team *t, Plan *best, double power_guess, const int *k0) {
    if (!readable(t, k0)) return 0;
    Run *r = calloc(1, sizeof *r);
    const Slots s = slots_of(t);
    int cls[BOARDS][4] = {{0}};
    Prices kept;
    r->t = t;
    memset(r->held, 0xff, sizeof r->held);
    for (int i = 0; i < 2; i++) r->greens[i] = calloc(1, sizeof *r->greens[i]);
    r->worths = malloc(s.n * t->nc * sizeof *r->worths);
    r->told.vector = -1;
    r->home = -1;
    int sing = 0, one = -1;
    r->sole = -1;
    for (int b = 0; b < t->armed; b++)
        if (t->b[b].arm[YELLOW]) one = b, sing++;
    if (sing == 1 && t->cap > 0) curve_of(r, one, t->y0);
    r->z.bonus = 1;
    r->z.pr = power_guess;
    r->z.yr = t->cap / 2;
    r->z.price = 60;
    memset(r->sets, 0xff, sizeof r->sets);
    memcpy(r->k, k0, sizeof r->k);
    memset(best, 0, sizeof *best);
    kept = r->z;
    r->vector = vector_of(t, r->k);
    rate_skill(r, power_guess, t->s0);
    int tried = 0;
    const int vectors = 1 << (2 * t->digits);
    /* what the vectors promise leans on the cards: once those of the best plan are bettered, they are weighed again,
     * and those that promise more are bought */
    for (int round = 0; round < 3; round++) {
        const double began = best->value;
        uint8_t swapped[BOARDS][BOARDS] = {{0}};
        for (int first = round > 0; tried < EXPLORE; first = 0) {
            double v = 0;
            r->vector = vector_of(t, r->k);
            rate_actives(r, best->value ? best->power : power_guess);
            if (!first) v = by_parts(r, &s, cls, best, &kept, round ? 3 : TURNS, 0);
            if (!tried && rate_skill(r, best->power, best->skill)) { /* once more with the red arm at its own rate */
                tried++;
                continue;
            }
            r->found[r->vector] = 1;
            tried += !first;
            if (v < best->value) { /* on from the best plan, not from this one */
                memcpy(cls, best->cls, sizeof cls);
                memcpy(r->k, best->k, sizeof r->k);
                r->vector = vector_of(t, best->k);
                r->z = kept;
                rate_actives(r, best->power);
            }
            /* the vector that promises most from here, among those not tried */
            price_greens(r);
            double each[BOARDS][4], next = -1e300, here = 0;
            for (int b = 0; b < t->armed; b++)
                for (int k = 0; k < (t->b[b].digit < 0 ? 1 : 4); k++) each[b][k] = board_worth(r, b, cls[b], k);
            int to = -1;
            /* a vector not walked twice is taken to lean on the skill effect as this one, for its W */
            const double lean = slope_of(t, r->vector) / t->w[r->vector] * (best->skill - t->s0);
            double promise[1 << (2 * DIGITS)], most = -1e300;
            for (int w = 0; w < vectors; w++) {
                const double value = t->slope[w] ? t->w[w] + t->slope[w] * (best->skill - t->s0) : t->w[w] * (1 + lean);
                promise[w] = UNIT * log(value);
                for (int b = 0; b < t->armed; b++) promise[w] += each[b][digit_of(t, w, b)];
                most = fmax(most, promise[w]);
            }
            for (int w = 0; w < vectors; w++) {
                /* near the best, its own slope */
                if (!t->slope[w] && t->s1 != t->s0 && best->skill != t->s0 && promise[w] > most - CLOSE) {
                    promise[w] -= UNIT * log(t->w[w] * (1 + lean));
                    promise[w] += UNIT * log(t->w[w] + slope_of(t, w) * (best->skill - t->s0));
                }
                if (w == r->vector) here = promise[w];
                if (!r->found[w] && promise[w] > next) {
                    next = promise[w];
                    to = w;
                }
            }
            int one = -1, two = -1;
            /* ...and with the cards of two members' boards exchanged along with their counts */
            for (int i = 0; round && i < t->armed; i++)
                for (int j = i + 1; j < t->armed; j++) {
                    if (t->b[i].digit < 0 || t->b[j].digit < 0 || swapped[i][j]) continue;
                    double x[4], y[4];
                    for (int k = 0; k < 4; k++) {
                        x[k] = board_worth(r, i, (int[4]){cls[j][0], cls[j][1], cls[i][2], cls[i][3]}, k) - each[i][k];
                        y[k] = board_worth(r, j, (int[4]){cls[i][0], cls[i][1], cls[j][2], cls[j][3]}, k) - each[j][k];
                    }
                    for (int w = 0; w < vectors; w++) {
                        const double got = promise[w] + x[digit_of(t, w, i)] + y[digit_of(t, w, j)];
                        if (got > next && got > here + 1) {
                            next = got;
                            to = w;
                            one = i;
                            two = j;
                        }
                    }
                }
            if (to < 0 || next < here + (round ? 1 : -PROBES)) break;
            for (int b = 0; b < t->nb; b++) r->k[b] = digit_of(t, to, b);
            if (one >= 0) {
                swapped[one][two] = 1;
                for (int a = 0; a < 2; a++) {
                    const int c = cls[one][a];
                    cls[one][a] = cls[two][a];
                    cls[two][a] = c;
                }
            }
        }
        if (round && best->value <= began) break;
        const double bought = best->value;
        memcpy(r->k, best->k, sizeof r->k);
        r->vector = vector_of(t, r->k);
        rate_actives(r, best->power);
        for (int again = 0; again < 4; again++) {
            int some = 0;
            if (t->cap > 0) some |= singers(r, &s, best, &kept);
            if (t->s1 != t->s0) {
                memcpy(cls, best->cls, sizeof cls);
                r->z = kept;
                if (rate_skill(r, best->power, best->skill)) {
                    const double was = best->value;
                    by_parts(r, &s, cls, best, &kept, TURNS, 0);
                    some |= best->value > was;
                }
            }
            if (!some) break;
        }
        if (best->value <= bought && round) break;
        memcpy(cls, best->cls, sizeof cls);
        memcpy(r->k, best->k, sizeof r->k);
        memset(r->found, 0, sizeof r->found);
        r->z = kept;
    }
    for (int i = 0; i < 2; i++) free(r->greens[i]);
    free(r->worths);
    free(r->curve);
    free(r->drawn);
    free(r);
    return best->value;
}

/* The sizes of the structures the caller fills, for it to check its own against, and the bounds of a team. */
void hd_buy_layout(int *out) {
    const int all[] = {sizeof(Team), sizeof(Plan), sizeof(Board), BOARDS, GENS, CLASSES, SLOTS, POINTS, DIGITS, SINGERS, PLACES};
    memcpy(out, all, sizeof all);
}

/* The nodes of a green purchase, a bit each; 0: no such purchase. */
uint32_t hd_buy_green_nodes(const GreenArm *a, int c, int entry) {
    if (c < 0 || c >= a->nc || entry < 0 || entry >= a->g[a->like[c]]->n) return 0;
    return a->g[a->like[c]]->e[entry].nodes;
}
