/* The pieces of a team purchase (`tools/web/kernel/teambuy.c`) one by one, for the tests to hold each against a
 * reference: built apart from the kernel, from its own source. A search never loads it. */
#include "../../tools/web/kernel/teambuy.c"

/* What a unit of the arm's second amount is worth in the first; the tables follow. */
void hd_piece_rate(Arm *a, float rate) { arm_rate(a, rate); }

/* The arm's table for the classes and the count: the best worth at no more than p points (`value`, 0 to the most
 * points, which it returns) and the second amount of that purchase (`second`; left as it is in an arm with none, or
 * with counted nodes, where a purchase never reads it apart). */
int hd_piece_arm(Arm *a, int root, int own, int count, float *value, float *second) {
    const int row = a->points + 1;
    memcpy(value, arm_table(a, root, own) + count * row, row * sizeof *value);
    if (a->more && !a->units) memcpy(second, arm_second(a, root, own), row * sizeof *second);
    return a->points;
}

/* The list of the green arm under a class, up to `room` of them, in the order `entry` counts; returns how many. */
int hd_piece_green(const GreenArm *a, int root, int room, int *points, int *units, int *held, float *value, uint32_t *nodes) {
    const Greens *g = a->g[a->like[root]];
    for (int i = 0; i < g->n && i < room; i++) {
        points[i] = g->e[i].p;
        units[i] = g->e[i].q;
        held[i] = g->e[i].sub;
        value[i] = g->e[i].val;
        nodes[i] = g->e[i].nodes;
    }
    return g->n;
}

/* The exact deal of `classes` to `slots`; `price`: what one more card of each class is worth. */
void hd_piece_assign(int slots, int classes, const double *worth, const int *stock, int *to, double *price) {
    assign(slots, classes, worth, stock, to, price);
}

/* A search about to begin at those prices (green unit, part of the bonus, power and bonus of the logarithms). */
static Run *run_at(Team *t, const int *k, const double *prices) {
    Run *r = calloc(1, sizeof *r);
    int sing = 0, one = -1;
    r->t = t;
    memset(r->held, 0xff, sizeof r->held);
    memset(r->sets, 0xff, sizeof r->sets);
    for (int i = 0; i < 2; i++) r->greens[i] = calloc(1, sizeof *r->greens[i]);
    r->told.vector = r->home = r->sole = -1;
    for (int b = 0; b < t->armed; b++)
        if (t->b[b].arm[YELLOW]) one = b, sing++;
    if (sing == 1 && t->cap > 0) curve_of(r, one, t->y0);
    r->z = (Prices){prices[0], prices[1], prices[2], prices[3]};
    memcpy(r->k, k, sizeof r->k);
    r->vector = vector_of(t, r->k);
    return r;
}

static void run_over(Run *r) {
    for (int i = 0; i < 2; i++) free(r->greens[i]);
    free(r->curve);
    free(r->drawn);
    free(r);
}

/* A board's worth at the prices under its four classes and its count, its generation nodes among `sets` (a bit per
 * set of them). */
float hd_piece_board(Team *t, int b, const int *cls, const int *k, const double *prices, int sets) {
    Run *r = run_at(t, k, prices);
    r->sets[b] = (uint8_t)sets;
    price_greens(r);
    const float v = board_worth(r, b, cls, r->k[b]);
    run_over(r);
    return v;
}

/* The purchase under those cards and counts, from those prices: `whole` 0 at the part of the bonus given, 1 with
 * that part looked for too. `best` gets the plan, `prices` the ones it was found at and `sets` the sets of
 * generation nodes each board was let hold last. Returns the plan's value; 0: no purchase. */
double hd_piece_points(Team *t, const int *cls, const int *k, double *prices, int whole, Plan *best, uint8_t *sets) {
    Run *r = run_at(t, k, prices);
    int deal[BOARDS][4];
    double asked = 0, value = 0;
    Prices kept = r->z;
    memcpy(deal, cls, sizeof deal);
    memset(best, 0, sizeof *best);
    price_greens(r);
    if (whole) {
        value = finish(r, deal, best, &asked, 0);
        kept = r->z;
    } else {
        split_all(r, deal, 0);
        settle(r, deal, best, &kept, &value, 0);
    }
    prices[0] = kept.price;
    prices[1] = kept.bonus;
    prices[2] = kept.pr;
    prices[3] = kept.yr;
    memcpy(sets, r->sets, sizeof r->sets);
    run_over(r);
    return value;
}
