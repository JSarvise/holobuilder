/* The best connected purchase of one arm of a Holomem Board (what hangs from its root socket), for
 * every number of points and of cooldown nodes at once.
 *
 * A sweep over the arm's nodes in a given order. It keeps, for the nodes bought or left out so far
 * that still have neighbours to come, which are bought and joined to which; two ways to the same
 * state keep the better one at each number of points. Exact: no purchase is left out. */
#ifndef BOARD_CURVE_H
#define BOARD_CURVE_H
#include <stdlib.h>
#include <string.h>

typedef unsigned long long bc_u64;
typedef unsigned __int128 bc_u128;
#define BC_NO (-1e18)
#define BC_SLOTS 16384 /* a power of two; a layer never fills half of it (`BC_WIDEST`) */
#define BC_WIDEST 8000
#define BC_FRONT 14    /* nodes open at once: 4 bits of a state's key each, 56 in all */

/* The states of one step: `val` and `mask` hold, per state, a row of `points + 1`. */
typedef struct {
    bc_u64 *key;
    double *val;
    bc_u128 *mask;
    int *slot;
    int states, room, points, failed;
} bc_layer;

static int bc_open(bc_layer *l, int points) {
    l->points = points;
    l->states = 0;
    l->failed = 0;
    l->room = 256;
    l->key = malloc(l->room * sizeof *l->key);
    l->val = malloc((size_t)l->room * (points + 1) * sizeof *l->val);
    l->mask = malloc((size_t)l->room * (points + 1) * sizeof *l->mask);
    l->slot = malloc(BC_SLOTS * sizeof *l->slot);
    return l->key && l->val && l->mask && l->slot;
}

static void bc_close(bc_layer *l) {
    free(l->key);
    free(l->val);
    free(l->mask);
    free(l->slot);
}

static void bc_clear(bc_layer *l) {
    l->states = 0;
    memset(l->slot, -1, BC_SLOTS * sizeof *l->slot);
}

static int bc_grow(bc_layer *l) {
    const int room = l->room * 2;
    const size_t row = l->points + 1;
    bc_u64 *key = realloc(l->key, room * sizeof *key);
    if (key) l->key = key;
    double *val = realloc(l->val, room * row * sizeof *val);
    if (val) l->val = val;
    bc_u128 *mask = realloc(l->mask, room * row * sizeof *mask);
    if (mask) l->mask = mask;
    if (!key || !val || !mask) return 0;
    l->room = room;
    return 1;
}

/* The row of the state `key`, added empty when it is new; -1 (and `failed`) past what a layer holds. */
static int bc_find(bc_layer *l, bc_u64 key) {
    unsigned h = (unsigned)((key * 0x9E3779B97F4A7C15ull) >> 50) & (BC_SLOTS - 1);
    while (l->slot[h] >= 0) {
        if (l->key[l->slot[h]] == key) return l->slot[h];
        h = (h + 1) & (BC_SLOTS - 1);
    }
    if (l->states == BC_WIDEST || (l->states == l->room && !bc_grow(l))) {
        l->failed = 1;
        return -1;
    }
    const int at = l->states++;
    l->slot[h] = at;
    l->key[at] = key;
    double *val = l->val + (size_t)at * (l->points + 1);
    for (int p = 0; p <= l->points; p++) val[p] = BC_NO;
    return at;
}

/* `n` nodes in sweep order, node 0 the root (bought, free). Per node: its price in points `pts`, its
 * worth `val`, whether it is a cooldown node `cd`, its earlier neighbours (`prev` from `prev_start`)
 * and the position of its last neighbour. Out, per cooldown count k (0..3) and points p, a row of
 * `points + 1`: `best[k][p]` of exactly p points spent (BC_NO: none) and the nodes bought, a bit each
 * (`low`, `high`). A state's key: 4 bits a label per open node (0 not bought, 1 joined to the root,
 * 2.. a group still to be joined), k at bit 60, and at bit 62 whether the root's group is closed (no
 * node can join it any more). Returns 0, or -1 when the sweep is too wide or out of memory. */
static int bc_arm(int n, const int *pts, const double *val, const int *cd, const int *prev_start,
                  const int *prev, const int *last, int points, double *best, bc_u64 *low, bc_u64 *high) {
    bc_layer a, b;
    int front[BC_FRONT + 2], f = 0, answer = -1;
    const size_t row = points + 1;
    if (n < 1 || n > 128) return -1;
    const int opened = bc_open(&a, points), also = bc_open(&b, points);
    if (!opened || !also) goto done;
    bc_clear(&a);
    bc_clear(&b);
    const int s0 = bc_find(&a, n > 1 ? 1ull : 1ull << 62);
    a.val[s0 * row] = 0;
    a.mask[s0 * row] = 1;
    if (n > 1) front[f++] = 0;
    for (int v = 1; v < n; v++) {
        int next[BC_FRONT + 2], g = 0, stay[BC_FRONT + 2];
        for (int i = 0; i < f; i++) {
            stay[i] = last[front[i]] > v;
            if (stay[i]) next[g++] = front[i];
        }
        stay[f] = last[v] > v;
        if (stay[f]) next[g++] = v;
        if (g > BC_FRONT) goto done;
        bc_clear(&b);
        for (int s = 0; s < a.states; s++) {
            const bc_u64 key = a.key[s];
            const int k = key >> 60 & 3, closed = key >> 62 & 1;
            int lab[BC_FRONT + 2];
            for (int i = 0; i < f; i++) lab[i] = key >> (4 * i) & 15;
            for (int take = 0; take < 2; take++) {
                int now[BC_FRONT + 2], k2 = k, shut = closed;
                memcpy(now, lab, sizeof now);
                now[f] = 0;
                if (take) {
                    if (closed || pts[v] > points) continue;
                    int to = 16;
                    for (int q = prev_start[v]; q < prev_start[v + 1]; q++)
                        for (int i = 0; i < f; i++)
                            if (front[i] == prev[q] && lab[i] && lab[i] < to) to = lab[i];
                    if (to == 16) { /* joined to nothing yet: a group of its own */
                        if (!stay[f]) continue;
                        to = 15;
                    } else
                        for (int q = prev_start[v]; q < prev_start[v + 1]; q++)
                            for (int i = 0; i < f; i++)
                                if (front[i] == prev[q] && lab[i] && lab[i] != to)
                                    for (int j = 0; j < f; j++)
                                        if (lab[j] == lab[i]) now[j] = to;
                    now[f] = to;
                    k2 += cd[v];
                    if (k2 > 3) continue;
                }
                /* a group whose last open node closes here is never joined to the root */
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
                /* the labels renamed in order, so that one state has one key */
                bc_u64 to_key = (bc_u64)k2 << 60 | (bc_u64)shut << 62;
                int name[16] = {0}, used = 1, at = 0;
                name[1] = 1;
                for (int i = 0; i <= f; i++)
                    if (stay[i]) {
                        const int l = now[i];
                        if (l && !name[l]) name[l] = ++used;
                        to_key |= (bc_u64)(l ? name[l] : 0) << (4 * at++);
                    }
                const int t = bc_find(&b, to_key);
                if (t < 0) goto done;
                const double *from = a.val + s * row;
                const bc_u128 *from_mask = a.mask + s * row;
                double *to_val = b.val + t * row;
                bc_u128 *to_mask = b.mask + t * row;
                const int d = take ? pts[v] : 0;
                const double w = take ? val[v] : 0;
                const bc_u128 bit = take ? (bc_u128)1 << v : 0;
                for (int p = 0; p + d <= points; p++)
                    if (from[p] > BC_NO / 2 && from[p] + w > to_val[p + d]) {
                        to_val[p + d] = from[p] + w;
                        to_mask[p + d] = from_mask[p] | bit;
                    }
            }
        }
        const bc_layer swap = a;
        a = b;
        b = swap;
        memcpy(front, next, sizeof front);
        f = g;
    }
    for (int k = 0; k < 4; k++) {
        double *out = best + k * row;
        for (int p = 0; p <= points; p++) {
            out[p] = BC_NO;
            low[k * row + p] = high[k * row + p] = 0;
        }
        for (int s = 0; s < a.states; s++) {
            if ((int)(a.key[s] >> 60 & 3) != k) continue;
            for (int p = 0; p <= points; p++) {
                const double v = a.val[s * row + p];
                if (v > out[p]) {
                    const bc_u128 m = a.mask[s * row + p];
                    out[p] = v;
                    low[k * row + p] = (bc_u64)m;
                    high[k * row + p] = (bc_u64)(m >> 64);
                }
            }
        }
    }
    answer = 0;
done:
    bc_close(&a);
    bc_close(&b);
    return answer;
}

/* Two arms on one budget: out[p] = the best a[q] + b[p - q], and the q it takes. */
static void bc_join(int points, const double *a, const double *b, double *out, int *cut) {
    for (int p = 0; p <= points; p++) {
        double top = BC_NO;
        int at = 0;
        for (int q = 0; q <= p; q++) {
            const double v = a[q] + b[p - q];
            if (v > top) {
                top = v;
                at = q;
            }
        }
        out[p] = top;
        cut[p] = at;
    }
}
#endif
