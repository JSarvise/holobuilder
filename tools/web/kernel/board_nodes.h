/* The nodes of a Holomem Board: `hbuilder.domain.board_optimizer`'s `choose_nodes` and
 * `cheapest_paths`. Included by connect.c, whose `hd_py_sum` the sums here are taken with.
 *
 * The caller numbers a tree's nodes in the order of their names, so comparing two numbers is
 * comparing two names: every tie of the Python (between two nodes, between two paths of one
 * cost) is decided here by the same order. A sum over a path is taken in that order too, a
 * path is handed back in the order it is walked.
 */
#define BN_NODES 512  /* a tree's nodes */
#define BN_EDGES 4096 /* its adjacency, both ways */

static int64_t bn_cost[BN_NODES]; /* the cheapest way found to each node, -1 when none */
static int32_t bn_from[BN_NODES]; /* the unbought node before it on that way, -1 when none */
static uint8_t bn_done[BN_NODES];
static int64_t bn_heap[BN_EDGES + BN_NODES]; /* cost * BN_NODES + node */
static int bn_heap_n;

static void bn_push(int64_t key) {
    int i = bn_heap_n++;
    while (i > 0) {
        int up = (i - 1) / 2;
        if (bn_heap[up] <= key) break;
        bn_heap[i] = bn_heap[up];
        i = up;
    }
    bn_heap[i] = key;
}

static int64_t bn_pop(void) {
    int64_t top = bn_heap[0], last = bn_heap[--bn_heap_n];
    int i = 0;
    for (;;) {
        int k = 2 * i + 1;
        if (k >= bn_heap_n) break;
        if (k + 1 < bn_heap_n && bn_heap[k + 1] < bn_heap[k]) k++;
        if (bn_heap[k] >= last) break;
        bn_heap[i] = bn_heap[k];
        i = k;
    }
    bn_heap[i] = last;
    return top;
}

/* the unbought nodes from the selection to `node`, in the order they are walked */
static int bn_path(int node, int32_t *out) {
    int n = 0;
    for (int i = node; i >= 0; i = bn_from[i]) n++;
    int k = n;
    for (int i = node; i >= 0; i = bn_from[i]) out[--k] = i;
    return n;
}

/* whether the way to a node through `a` comes before the one through `b` (-1: from the
   selection itself), both of the same cost: the two tuples of names, compared */
static int bn_before(int a, int b, int node) {
    static int32_t x[BN_NODES + 1], y[BN_NODES + 1];
    int nx = bn_path(a, x), ny = bn_path(b, y);
    x[nx++] = node;
    y[ny++] = node;
    for (int i = 0; i < nx && i < ny; i++)
        if (x[i] != y[i]) return x[i] < y[i];
    return nx < ny;
}

/* `_cheapest_bundles` for the nodes that cost at most `room`: `bn_cost`, `bn_from`, `bn_done` */
static void bn_reach(int n, const int32_t *start, const int32_t *adj, const int32_t *cost,
                     const uint8_t *open, const uint8_t *selected, int64_t room) {
    bn_heap_n = 0;
    for (int i = 0; i < n; i++) {
        bn_done[i] = 0;
        bn_from[i] = -1;
        bn_cost[i] = selected[i] ? 0 : -1;
        if (selected[i]) bn_push(i);
    }
    if (room < 0) return;
    while (bn_heap_n) {
        int64_t key = bn_pop();
        int node = (int)(key % BN_NODES);
        if (bn_done[node]) continue;
        bn_done[node] = 1;
        int via = selected[node] ? -1 : node;
        for (int e = start[node]; e < start[node + 1]; e++) {
            int to = adj[e];
            if (bn_done[to] || selected[to] || !open[to]) continue;
            int64_t c = bn_cost[node] + cost[to];
            if (c > room) continue;
            if (bn_cost[to] < 0 || c < bn_cost[to]) {
                bn_cost[to] = c;
                bn_from[to] = via;
                bn_push(c * BN_NODES + to);
            } else if (c == bn_cost[to] && bn_before(via, bn_from[to], to)) {
                bn_from[to] = via;
            }
        }
    }
}

/* what a path adds: the sum of its nodes' values in the order of their names */
static double bn_worth(const int32_t *path, int n, const double *value) {
    static int32_t order[BN_NODES];
    static double terms[BN_NODES];
    for (int k = 0; k < n; k++) {
        int j = k;
        while (j > 0 && order[j - 1] > path[k]) {
            order[j] = order[j - 1];
            j--;
        }
        order[j] = path[k];
    }
    for (int k = 0; k < n; k++) terms[k] = value[order[k]];
    return hd_py_sum(terms, n);
}

/* `choose_nodes`: with `buy`, the best value per point each step; then, with `prefer`, the
 * nodes of it the points left still pay for. `selected`, `spent` and `total` are updated; the
 * steps' nodes go to `out_node` one step after another, each step's length to `out_len`, and
 * how many of them were bought (the rest are kept) to `out_bought`. Returns the steps. */
int hd_board_nodes(int n, const int32_t *start, const int32_t *adj, const int32_t *cost,
                   const uint8_t *open, const double *value, const uint8_t *prefer, int any_prefer,
                   int buy, int64_t budget, uint8_t *selected, int64_t *spent, double *total,
                   int32_t *out_node, int32_t *out_len, int32_t *out_bought) {
    static int32_t path[BN_NODES], best[BN_NODES];
    static uint8_t keepable[BN_NODES];
    if (n > BN_NODES || start[n] > BN_EDGES) return -1;
    int steps = 0;
    while (buy) {
        int best_n = 0, best_liked = 0;
        double best_ratio = 0.0, best_gain = 0.0;
        bn_reach(n, start, adj, cost, open, selected, budget - *spent);
        for (int i = 0; i < n; i++) {
            if (!bn_done[i] || selected[i]) continue;
            int len = bn_path(i, path);
            double gained = bn_worth(path, len, value);
            if (gained <= 0.0) continue;
            double ratio = bn_cost[i] > 0 ? gained / (double)bn_cost[i] : INFINITY;
            if (ratio < best_ratio) continue;
            int liked = 0;
            if (any_prefer)
                for (int k = 0; k < len; k++) liked += prefer[path[k]];
            if (ratio > best_ratio || (ratio == best_ratio && best_n && liked > best_liked)) {
                best_ratio = ratio;
                best_gain = gained;
                best_liked = liked;
                best_n = len;
                memcpy(best, path, (size_t)len * sizeof *path);
            }
        }
        if (!best_n) break;
        *spent += bn_cost[best[best_n - 1]];
        *total += best_gain;
        for (int k = 0; k < best_n; k++) {
            selected[best[k]] = 1;
            *out_node++ = best[k];
        }
        out_len[steps++] = best_n;
    }
    *out_bought = steps;
    if (!any_prefer) return steps;
    for (int i = 0; i < n; i++) keepable[i] = open[i] && prefer[i];
    for (;;) {
        int chosen = -1;
        double chosen_worth = 0.0;
        bn_reach(n, start, adj, cost, keepable, selected, budget - *spent);
        for (int i = 0; i < n; i++) {
            if (!bn_done[i] || selected[i]) continue;
            if (chosen >= 0 && bn_cost[i] > bn_cost[chosen]) continue;
            double worth = bn_worth(path, bn_path(i, path), value);
            if (chosen < 0 || bn_cost[i] < bn_cost[chosen] || worth > chosen_worth) {
                chosen = i;
                chosen_worth = worth;
            }
        }
        if (chosen < 0) break;
        int len = bn_path(chosen, path);
        *spent += bn_cost[chosen];
        *total += chosen_worth;
        for (int k = 0; k < len; k++) {
            selected[path[k]] = 1;
            *out_node++ = path[k];
        }
        out_len[steps++] = len;
    }
    return steps;
}

/* `cheapest_paths`: the points and the nodes that take the selection to each of `wanted`
 * (`out_len` 0 for one it cannot reach or already has). Returns the nodes written, or -1. */
int hd_board_paths(int n, const int32_t *start, const int32_t *adj, const int32_t *cost,
                   const uint8_t *open, const uint8_t *selected, int n_wanted, const int32_t *wanted,
                   int64_t *out_cost, int32_t *out_len, int32_t *out_node) {
    if (n > BN_NODES || start[n] > BN_EDGES) return -1;
    int written = 0;
    bn_reach(n, start, adj, cost, open, selected, INT64_MAX / (4 * BN_NODES));
    for (int w = 0; w < n_wanted; w++) {
        int i = wanted[w];
        out_len[w] = 0;
        if (!bn_done[i] || selected[i]) continue;
        out_cost[w] = bn_cost[i];
        out_len[w] = bn_path(i, out_node + written);
        written += out_len[w];
    }
    return written;
}
