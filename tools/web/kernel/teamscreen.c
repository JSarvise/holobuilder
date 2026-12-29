/* The team screen: a team's Max on one chart from tables, and the search over leader, members and
 * cooldown nodes that maximises it (`teamscreen.py`, `team_screen.py`).
 *
 * The tables give what each holomem's board adds when it is bought at a price for the material that
 * runs out, so a team's Overall Power is a sum and one team costs a couple of microseconds. It is a
 * SCREEN: it proposes teams, and every one of them is planned and judged by the caller.
 *
 * No state outlives a call, so several threads may search at once. Note rows are single precision,
 * eight sums side by side: the order of the additions is part of the contract (`teamscreen_ref.py`). */
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "board_curve.h"

#define NONE (-1e18)
#define CAP 900.0    /* what a member may take from every generation green, per stat */
#define LEVELS 4     /* cooldown nodes a member's board may hold: 0..3 */
#define ENDS 4096    /* a power of two: the teams a search has tried every level of */

typedef struct {
    int kind, value, count; /* 0 always, 1 at least `count` members of a type, 2 of a generation,
                             * 3 a leader of that generation */
} Gate;

typedef struct {
    int chr, type, gen[4]; /* gen: -1 for none */
    double stat[3];
    Gate active;           /* the ACTIVE's own condition: the skill does nothing when it is not met */
    double rank;           /* the ACTIVE's strength, as a passive that raises the strongest one ranks it */
    Gate active_more;      /* a stronger ACTIVE for a team that meets it: other note rows */
    int active_more_row;
    double more_rank;
    Gate special_more;     /* and the same for the SPECIAL: another row of cue strengths */
    int special_more_row;
    int passive_what;      /* 0-2 one stat, 3 every stat, 4 the ACTIVE's effect, -1 no passive */
    double passive;
    Gate passive_gate;
    int to_kind, to_value, to_count; /* whom it raises: 0 herself, 1 the best of a type, 2 of a generation */
    Gate lift_gate;        /* while the ACTIVE plays it raises every ACTIVE's effect by `lift` */
    double lift;
    int outfit_what;       /* leading: as `passive_what` */
    double outfit;
    int outfit_kind, outfit_value, outfit_count; /* whom: 0 every member, else as a passive's */
    Gate outfit_gate;
    double rider;          /* an outfit's second effect, on the ACTIVEs' effect */
    Gate rider_gate;
    double memory;         /* power no multiplier touches */
    double power[LEVELS];  /* what her board adds as a member with that many cooldown nodes */
    double bonus[LEVELS];  /* and adds to the song's bonus, over her board off the team */
    double kept_power[LEVELS], kept_bonus[LEVELS]; /* the same for a board that keeps her whole bonus */
    int must;              /* she has to be a member */
} Card;

/* A board the leader may be given: `with` is her own card in the team (-1: she leads from outside it)
 * and `level` that card's cooldown nodes. */
typedef struct {
    double power, rate[3], skill, bonus;
    int with, level;
} Lead;

typedef struct {
    int notes, lanes;        /* the chart's notes, and the same padded to a multiple of 8 */
    int gens, apart;         /* apart: no member may be the leader's holomem */
    const Card *card;
    const float *weight;     /* [lanes] */
    const float *active;     /* [row][level][lanes]: the ACTIVE's strength on each note */
    const int *cue_from;     /* [5]: the first note of each SPECIAL cue's window */
    const int *cue_to;       /* [card][5]: the note after its last */
    const float *cue;        /* [row][5]: the SPECIAL's strength at that cue */
    const double *group;     /* [gen][members]: what its boards' greens give each of them, per stat */
    const double *flat;      /* [gen][members]: the rest those boards add to the team */
    double base, up, unit, bonus, cap, weight_sum;
    const int *lead_from;    /* [chr], [chr + 1]: that holomem's boards in `lead` */
    const Lead *lead;
} World;

typedef struct {
    double score, power, walk, skill, bonus;
    int option, keep; /* the leader's board, and which members keep their whole song bonus (bits) */
    int order[5];     /* the member whose SPECIAL plays at each cue */
} Detail;

typedef struct {
    double score;
    int leader, member[5], level[5];
} Team;

/* What one call works with: a buffer of notes, the draw of the search and the caller's stop. */
typedef struct {
    float *live; /* [2 * lanes]: the notes of the team at hand, then a row of zeros */
    unsigned long long draw, *ends;
    const volatile int *stop;
    long evals;
} Run;

/* the sizes `teamscreen.py` checks its own layouts against */
void hd_screen_layout(int *out) {
    out[0] = sizeof(Card);
    out[1] = sizeof(World);
    out[2] = sizeof(Lead);
    out[3] = sizeof(Detail);
    out[4] = sizeof(Team);
}

/* ---------------------------------------------------------------- one team */
/* A team as the gates read it: how many members of each type and generation, and who leads. */
typedef struct {
    int types[8], gens[64];
    const Card *leader;
} Counts;

static int belongs(const Card *c, int kind, int value) {
    if (kind == 1) return c->type == value;
    for (int g = 0; g < 4; g++)
        if (c->gen[g] == value) return 1;
    return 0;
}

static int met(const Gate *g, const Counts *t) {
    if (g->kind == 0) return 1;
    if (g->kind == 3) return belongs(t->leader, 2, g->value);
    return (g->kind == 1 ? t->types[g->value] : t->gens[g->value]) >= g->count;
}

/* A passive's or an outfit's effect on the `count` members of a type or a generation with most of
 * what it raises (`self` >= 0: on that member alone). The ACTIVE's effect goes to `support`; the
 * power a stat gains is returned. */
static double raised(const Card *const *c, const double *rank, int self, int kind, int value, int count,
                     int what, double amount, double *support) {
    double power = 0;
    int open = 31, left = self >= 0 ? 1 : count;
    while (left--) {
        int best = -1;
        double top = -1;
        for (int b = 0; b < 5; b++) {
            if (!(open >> b & 1) || (self >= 0 ? b != self : !belongs(c[b], kind, value))) continue;
            const double *s = c[b]->stat;
            const double v = what == 4 ? rank[b] : what == 3 ? s[0] + s[1] + s[2] : s[what];
            if (v > top) {
                top = v;
                best = b;
            }
        }
        if (best < 0) break;
        open &= ~(1 << best);
        if (what == 4) support[best] += amount;
        else power += amount * top;
    }
    return power;
}

/* What the five SPECIALs add at the best order: each cue's window, over the notes as the ACTIVEs leave
 * them. `m`: the members (how long each SPECIAL lasts); `row`: their rows of cue strengths. */
static double cues(const World *w, const int *m, const int *row, const float *live, int *order) {
    double gain[5][5];
    for (int s = 0; s < 5; s++) {
        double sum = 0;
        int done = w->cue_from[s];
        for (int left = 31; left;) { /* the windows by their end: each one extends the sum before it */
            int next = -1;
            for (int a = 0; a < 5; a++)
                if (left >> a & 1 && (next < 0 || w->cue_to[m[a] * 5 + s] < w->cue_to[m[next] * 5 + s]))
                    next = a;
            const int end = w->cue_to[m[next] * 5 + s];
            float part = 0;
            for (int i = done; i < end; i++) part += live[i];
            if (end > done) {
                sum += part;
                done = end;
            }
            gain[s][next] = sum * w->cue[row[next] * 5 + s];
            left &= ~(1 << next);
        }
    }
    double top[32];
    int from[32];
    top[0] = 0;
    for (int k = 1; k < 32; k++) {
        /* counted by hand: without the POPCNT instruction the builtin calls libgcc, a library no PC
         * without the compiler has */
        const int s = (k & 1) + (k >> 1 & 1) + (k >> 2 & 1) + (k >> 3 & 1) + (k >> 4) - 1;
        top[k] = -1;
        from[k] = 0;
        for (int a = 0; a < 5; a++)
            if (k >> a & 1) {
                const double v = top[k & ~(1 << a)] + gain[s][a];
                if (v > top[k]) {
                    top[k] = v;
                    from[k] = a;
                }
            }
    }
    if (order)
        for (int k = 31, s = 4; s >= 0; s--) {
            order[s] = from[k];
            k &= ~(1 << from[k]);
        }
    return top[31];
}

typedef float v4 __attribute__((vector_size(16)));
typedef int i4 __attribute__((vector_size(16)));
typedef float u4 __attribute__((vector_size(16), aligned(4), may_alias));

static inline v4 choose(i4 which, v4 yes, v4 no) { return (v4)((which & (i4)yes) | (~which & (i4)no)); }

/* The notes' weight, the ACTIVEs' and the SPECIALs' share included: one ACTIVE counts on each note, the
 * strongest. `row`: the members' note rows; `boost`: 1 + what raises each member's effect; `lift`: what
 * each one's ACTIVE adds to every effect while it plays (the largest of those playing counts).
 * `slope`: what one more unit of effect for all of them adds. */
static double walk(const World *w, Run *run, const int *m, const int *row, const int *special,
                   const int *level, const float *boost, const float *lift, int *order, double *slope) {
    const int n = w->lanes;
    const float *r[5], *weight = w->weight;
    v4 b[5];
    for (int a = 0; a < 5; a++) {
        /* an ACTIVE whose condition is not met adds nothing, to a SPECIAL's share neither */
        r[a] = boost[a] > 0 ? w->active + ((size_t)row[a] * LEVELS + level[a]) * n : run->live + n;
        b[a] = (v4){boost[a], boost[a], boost[a], boost[a]};
    }
    float *live = run->live;
    v4 total[2] = {{0}, {0}}, plain[2] = {{0}, {0}}, l[5];
    int lifting = 0;
    for (int a = 0; a < 5; a++) {
        l[a] = (v4){lift[a], lift[a], lift[a], lift[a]};
        lifting |= lift[a] > 0;
    }
    const v4 none = {0};
    for (int i = 0; lifting && i < n; i += 8)
        for (int h = 0; h < 2; h++) {
            const int at = i + 4 * h;
            v4 more = none;
            for (int a = 0; a < 5; a++) {
                const v4 x = choose(*(const u4 *)(r[a] + at) > none, l[a], none);
                more = choose(x > more, x, more);
            }
            v4 own = *(const u4 *)(r[0] + at), v = own * (b[0] + more);
            for (int a = 1; a < 5; a++) {
                const v4 q = *(const u4 *)(r[a] + at), x = q * (b[a] + more);
                const i4 over = x > v;
                own = choose(over, q, own);
                v = choose(over, x, v);
            }
            const v4 u = *(const u4 *)(weight + at), q = own * u;
            *(u4 *)(live + at) = q;
            plain[h] += q;
            total[h] += v * u;
        }
    for (int i = 0; !lifting && i < n; i += 8)
        for (int h = 0; h < 2; h++) {
            const int at = i + 4 * h;
            v4 own = *(const u4 *)(r[0] + at), v = own * b[0];
#define NEXT(a)                                  \
    {                                            \
        const v4 q = *(const u4 *)(r[a] + at);   \
        const v4 x = q * b[a];                   \
        const i4 over = x > v;                   \
        own = choose(over, q, own);              \
        v = choose(over, x, v);                  \
    }
            NEXT(1) NEXT(2) NEXT(3) NEXT(4)
#undef NEXT
            const v4 u = *(const u4 *)(weight + at), q = own * u;
            *(u4 *)(live + at) = q;
            plain[h] += q;
            total[h] += v * u;
        }
    double t = 0, p = 0;
    for (int h = 0; h < 2; h++)
        for (int j = 0; j < 4; j++) {
            t += total[h][j];
            p += plain[h][j];
        }
    *slope = p;
    return w->weight_sum + t + cues(w, m, special, live, order);
}

/* One team's Max from the tables: NONE when the leader has no board for it. */
static double eval(const World *w, Run *run, int leader, const int *m, const int *level, Detail *out) {
    Counts t = {{0}, {0}, w->card + leader};
    const Card *c[5], *const L = t.leader;
    const int *gens = t.gens;
    double sum[3] = {0};
    run->evals++;
    for (int a = 0; a < 5; a++) {
        c[a] = w->card + m[a];
        t.types[c[a]->type]++;
        for (int g = 0; g < 4 && c[a]->gen[g] >= 0; g++) t.gens[c[a]->gen[g]]++;
        for (int s = 0; s < 3; s++) sum[s] += c[a]->stat[s];
    }
    double power = sum[0] + sum[1] + sum[2], memory = 0;
    int row[5], special[5];
    double rank[5];
    for (int a = 0; a < 5; a++) {
        const Card *q = c[a];
        const int more = q->active_more.kind && met(&q->active_more, &t);
        row[a] = more ? q->active_more_row : m[a];
        rank[a] = more ? q->more_rank : q->rank;
        special[a] = q->special_more.kind && met(&q->special_more, &t) ? q->special_more_row : m[a];
    }
    double support[5] = {0}, all = 0;
    if (L->outfit_what >= 0 && met(&L->outfit_gate, &t)) {
        if (L->outfit_kind)
            power += raised(c, rank, -1, L->outfit_kind, L->outfit_value, L->outfit_count, L->outfit_what,
                            L->outfit, support);
        else if (L->outfit_what == 4) all += L->outfit;
        else power += L->outfit * (L->outfit_what == 3 ? sum[0] + sum[1] + sum[2] : sum[L->outfit_what]);
    }
    if (L->rider > 0 && met(&L->rider_gate, &t)) all += L->rider;
    int with = -1, choice[5], choices = 0;
    double bonus = w->bonus;
    for (int a = 0; a < 5; a++) {
        const Card *p = c[a];
        const int k = level[a];
        memory += p->memory;
        if (p->chr == L->chr) with = a;
        else {
            power += p->power[k];
            bonus += p->bonus[k];
            if (p->kept_bonus[k] > p->bonus[k] + 1e-9) choice[choices++] = a;
        }
        double amount = 0;
        for (int g = 0; g < 4 && p->gen[g] >= 0; g++) amount += w->group[p->gen[g] * 6 + gens[p->gen[g]]];
        power += 3 * (amount < CAP ? amount : CAP);
        if (p->passive_what >= 0 && met(&p->passive_gate, &t))
            power += raised(c, rank, p->to_kind ? -1 : a, p->to_kind, p->to_value, p->to_count,
                            p->passive_what, p->passive, support);
    }
    for (int g = 0; g < w->gens; g++) power += w->flat[g * 6 + (gens[g] < 5 ? gens[g] : 5)];
    /* past its cap the song's bonus is worth nothing, so some members give up theirs for other nodes:
     * once for the whole team, whichever of them it is */
    double less[32] = {0}, more[32] = {0};
    int who[32] = {0};
    for (int s = 1; s < 1 << choices; s++) {
        const int b = __builtin_ctz(s), a = choice[b], q = s & (s - 1), k = level[a];
        less[s] = less[q] + c[a]->kept_power[k] - c[a]->power[k];
        more[s] = more[q] + c[a]->kept_bonus[k] - c[a]->bonus[k];
        who[s] = who[q] | 1 << a;
    }
    double best = NONE, slope = 0, base = 0, at = 0;
    const int from = w->lead_from[L->chr], to = w->lead_from[L->chr + 1];
    int order[5] = {0}, walked = 0;
    for (int o = from; o < to; o++) {
        const Lead *l = w->lead + o;
        if (l->with != (with < 0 ? -1 : m[with]) || (with >= 0 && l->level != level[with])) continue;
        if (!walked) { /* walked at the first board; the others along its tangent */
            float boost[5], lift[5];
            for (int a = 0; a < 5; a++) {
                const int plays = met(&c[a]->active, &t);
                boost[a] = plays ? (float)(1 + all + l->skill + support[a]) : 0;
                lift[a] = plays && c[a]->lift > 0 && met(&c[a]->lift_gate, &t) ? (float)c[a]->lift : 0;
            }
            base = walk(w, run, m, row, special, level, boost, lift, order, &slope);
            at = l->skill;
            walked = 1;
        }
        const double red = l->rate[0] * sum[0] + l->rate[1] * sum[1] + l->rate[2] * sum[2];
        const double p0 = w->up * (w->base + power + l->power + red) + memory;
        const double notes = base + (l->skill - at) * slope;
        double p = 0, y = 0, top = NONE;
        int keep = 0;
        for (int s = 0; s < 1 << choices; s++) {
            const double q = p0 + w->up * less[s];
            double z = bonus + more[s] + l->bonus;
            if (z > w->cap) z = w->cap;
            if (q * (1 + z) > top) {
                top = q * (1 + z);
                p = q;
                y = z;
                keep = who[s];
            }
        }
        const double v = w->unit * p * (1 + y) * notes + w->notes * 0.5; /* each note is rounded up */
        if (v > best) {
            best = v;
            if (out) {
                *out = (Detail){v, p, notes, l->skill, y, o, keep, {0}};
                memcpy(out->order, order, sizeof order);
            }
        }
    }
    return best;
}

/* ---------------------------------------------------------------- the cooldown nodes of a team */
static double levels(const World *w, Run *run, int leader, const int *m, int *level) {
    double now = eval(w, run, leader, m, level, 0);
    for (int again = 1; again;) {
        again = 0;
        for (int a = 0; a < 5; a++)
            for (int k = 0; k < LEVELS; k++) {
                const int was = level[a];
                if (k == was) continue;
                level[a] = k;
                const double v = eval(w, run, leader, m, level, 0);
                if (v > now + 1e-6) {
                    now = v;
                    again = 1;
                } else level[a] = was;
            }
        if (again) continue;
        for (int a = 0; a < 5; a++)
            for (int b = a + 1; b < 5; b++)
                for (int k = 0; k < LEVELS * LEVELS; k++) {
                    const int p = level[a], q = level[b];
                    if (k % LEVELS == p || k / LEVELS == q) continue;
                    level[a] = k % LEVELS;
                    level[b] = k / LEVELS;
                    const double v = eval(w, run, leader, m, level, 0);
                    if (v > now + 1e-6) {
                        now = v;
                        again = 1;
                    } else {
                        level[a] = p;
                        level[b] = q;
                    }
                }
    }
    return now;
}

/* The best of every combination: the windows' timing makes optima no change of two members leaves. */
static double settled(const World *w, Run *run, int leader, const int *m, int *level) {
    double now = levels(w, run, leader, m, level);
    int best = -1, k[5];
    for (int c = 0; c < 1024; c++) {
        for (int a = 0; a < 5; a++) k[a] = c >> 2 * a & 3;
        const double v = eval(w, run, leader, m, k, 0);
        if (v > now + 1e-6) {
            now = v;
            best = c;
        }
    }
    if (best >= 0)
        for (int a = 0; a < 5; a++) level[a] = best >> 2 * a & 3;
    return now;
}

/* ---------------------------------------------------------------- the search */
/* Whether a climb has ended at this team before; it is remembered from now on. */
static int ended(Run *run, int leader, const int *m) {
    unsigned long long key = 0;
    for (int a = 0; a < 5; a++) { /* the same team in any order */
        unsigned long long x = (unsigned long long)m[a] * 0x9E3779B97F4A7C15ull + 1;
        x ^= x >> 29;
        x *= 0xBF58476D1CE4E5B9ull;
        key += x ^ x >> 32;
    }
    key = (key ^ (unsigned long long)leader * 0x94D049BB133111EBull) | 1;
    for (int i = key >> 20 & (ENDS - 1), t = 0; t < 64; t++, i = (i + 1) & (ENDS - 1)) {
        if (run->ends[i] == key) return 1;
        if (!run->ends[i]) {
            run->ends[i] = key;
            return 0;
        }
    }
    return 0;
}

/* The best teams seen, distinct by leader and members, best first. */
typedef struct {
    int room, held;
    Team *top;
} Best;

static void keep(Best *b, double v, int leader, const int *m, const int *level) {
    if (v <= NONE || (b->held == b->room && v <= b->top[b->held - 1].score)) return;
    Team t = {v, leader, {0}, {0}};
    int used = 0;
    for (int i = 0; i < 5; i++) { /* the members in ascending order, their levels with them */
        int at = -1;
        for (int a = 0; a < 5; a++)
            if (!(used >> a & 1) && (at < 0 || m[a] < m[at])) at = a;
        used |= 1 << at;
        t.member[i] = m[at];
        t.level[i] = level[at];
    }
    int old = -1;
    for (int i = 0; i < b->held && old < 0; i++)
        if (b->top[i].leader == leader && !memcmp(b->top[i].member, t.member, sizeof t.member)) old = i;
    if (old >= 0) {
        if (b->top[old].score >= v) return;
    } else old = b->held < b->room ? b->held++ : b->held - 1;
    while (old > 0 && b->top[old - 1].score < v) {
        b->top[old] = b->top[old - 1];
        old--;
    }
    b->top[old] = t;
}

static unsigned draw(Run *run) {
    run->draw ^= run->draw << 13;
    run->draw ^= run->draw >> 7;
    run->draw ^= run->draw << 17;
    return (unsigned)(run->draw >> 11);
}

/* Whether card `c` cannot take place `but` of the team: its holomem is there already (or leads, `apart`). */
static int clash(const World *w, int leader, const int *m, int but, int c) {
    const int chr = w->card[c].chr;
    if (w->apart && w->card[leader].chr == chr) return 1;
    for (int a = 0; a < 5; a++)
        if (a != but && w->card[m[a]].chr == chr) return 1;
    return 0;
}

static int stopped(const Run *run) { return run->stop && *run->stop; }

/* The best swap of one member (with her cooldown nodes), until none helps. `reach`: per card of `pool`,
 * the best team it was seen in. */
static double climb(const World *w, Run *run, int leader, int *m, int *level, const int *pool, int n,
                    Best *b, double *reach) {
    double now = levels(w, run, leader, m, level);
    keep(b, now, leader, m, level);
    while (!stopped(run)) {
        double top = now;
        int ta = -1, tc = 0, tk = 0;
        for (int a = 0; a < 5; a++) {
            const int was = m[a], old = level[a];
            if (w->card[was].must) continue;
            for (int i = 0; i < n; i++) {
                const int c = pool[i];
                if (c == was || clash(w, leader, m, a, c)) continue;
                m[a] = c;
                for (int k = 0; k < LEVELS; k++) {
                    level[a] = k;
                    const double v = eval(w, run, leader, m, level, 0);
                    if (reach && v > reach[i]) reach[i] = v;
                    if (v > top) {
                        top = v;
                        ta = a;
                        tc = c;
                        tk = k;
                    }
                    if (v > now * 0.99) keep(b, v, leader, m, level);
                }
            }
            m[a] = was;
            level[a] = old;
        }
        if (ta < 0) {
            if (ended(run, leader, m)) return now;
            const double v = settled(w, run, leader, m, level);
            if (v <= now + 1e-6) return now;
            now = v;
            keep(b, now, leader, m, level);
            continue;
        }
        m[ta] = tc;
        level[ta] = tk;
        now = levels(w, run, leader, m, level);
        keep(b, now, leader, m, level);
    }
    return now;
}

/* The cards that, in the place of one member of the first `teams` best teams, stay within `slack` of the
 * best; the whole pool when they are too few. */
static int shortlist(const World *w, Run *run, const Best *b, int teams, double slack, const int *pool,
                     int n, int *some) {
    int m[5], level[5], k = 0;
    for (int i = 0; i < n; i++) {
        double v = NONE;
        for (int t = 0; t < teams && t < b->held; t++)
            for (int a = 0; a < 5; a++) {
                const Team *q = b->top + t;
                memcpy(m, q->member, sizeof m);
                memcpy(level, q->level, sizeof level);
                if (w->card[m[a]].must || clash(w, q->leader, m, a, pool[i])) continue;
                m[a] = pool[i];
                for (int z = 0; z < LEVELS; z += LEVELS - 1) {
                    level[a] = z;
                    const double x = eval(w, run, q->leader, m, level, 0);
                    if (x > v) v = x;
                }
            }
        if (b->held && v > b->top[0].score * (1 - slack)) some[k++] = pool[i];
    }
    if (k >= 10) return k;
    memcpy(some, pool, n * sizeof *some);
    return n;
}

/* A legal team drawn from `some`, the members it must have first; a place no draw fills takes the first
 * card of the pool that fits. 0 when there is none. */
static int drawn(const World *w, Run *run, int leader, int *m, const int *some, int left, const int *pool,
                 int n) {
    int a = 0;
    for (int i = 0; i < n && a < 5; i++)
        if (w->card[pool[i]].must) {
            if (w->apart && w->card[leader].chr == w->card[pool[i]].chr) return 0; /* she may not lead */
            m[a++] = pool[i];
        }
    for (; a < 5; a++) {
        int found = -1;
        for (int t = 0; t < 1000 + n && found < 0; t++) {
            const int c = t < 1000 ? some[draw(run) % left] : pool[t - 1000];
            int bad = w->apart && w->card[leader].chr == w->card[c].chr;
            for (int q = 0; q < a; q++) bad |= w->card[m[q]].chr == w->card[c].chr;
            if (!bad) found = c;
        }
        if (found < 0) return 0;
        m[a] = found;
    }
    return 1;
}

/* What `ended` has seen marks two more things of a team: that it was climbed from over the whole pool, and
 * (twice this) that every change of two of its members was tried. No leader's position is as high. */
enum { WHOLE = 1 << 20 };

/* The best team of one leader so far. */
typedef struct {
    double v;
    int m[5], level[5];
} Own;

static void better(Own *own, double v, const int *m, const int *level) {
    if (v <= own->v) return;
    own->v = v;
    memcpy(own->m, m, sizeof own->m);
    memcpy(own->level, level, sizeof own->level);
}

/* Every change of two members of the `which`-th best team, among the cards near the best: a gate two cards open
 * together, or two that ask for other cooldown nodes than the ones they replace. A pair is first tried with
 * the same nodes for both; the best `PAIRS` get nodes of their own, and the best `NEXT` of those a climb.
 * `some`, `outside`: room for `n` cards. */
static void pairs(const World *w, Run *run, Best *b, int which, double slack, const int *pool, int n, int *some,
                  int *outside) {
    enum { PAIRS = 64, NEXT = 8 };
    const Team t = b->top[which];
    Team next[PAIRS];
    double low[PAIRS];
    for (int i = 0; i < PAIRS; i++) low[i] = NONE;
    /* wider than the kicks' list: a card whose gate asks for a partner is worth little alone */
    const int left = shortlist(w, run, b, 1, slack * 4 / 3, pool, n, some);
    /* and none of the team's own: with one of those a pair is a single change, or none */
    int others = 0, worst = 0;
    for (int i = 0; i < left; i++) {
        int in = 0;
        for (int a = 0; a < 5; a++) in |= t.member[a] == some[i];
        if (!in) outside[others++] = some[i];
    }
    for (int a = 0; a < 5; a++)
        for (int c = a + 1; c < 5 && !stopped(run); c++) {
            if (w->card[t.member[a]].must || w->card[t.member[c]].must) continue;
            for (int i = 0; i < others; i++) {
                Team q = t;
                if (clash(w, t.leader, t.member, a, outside[i]) &&
                    w->card[outside[i]].chr != w->card[t.member[c]].chr)
                    continue;
                q.member[a] = outside[i];
                for (int j = i + 1; j < others; j++) { /* the two the other way round are the same team */
                    if (clash(w, t.leader, q.member, c, outside[j])) continue;
                    q.member[c] = outside[j];
                    double v = NONE;
                    int at = 0;
                    for (int k = 0; k < LEVELS; k++) {
                        q.level[a] = q.level[c] = k;
                        const double x = eval(w, run, t.leader, q.member, q.level, 0);
                        if (x > v) {
                            v = x;
                            at = k;
                        }
                    }
                    if (v <= low[worst]) continue;
                    q.level[a] = q.level[c] = at;
                    low[worst] = v;
                    next[worst] = q;
                    for (int z = 0; z < PAIRS; z++)
                        if (low[z] < low[worst]) worst = z;
                }
            }
        }
    for (int i = 0; i < PAIRS && !stopped(run); i++) {
        if (low[i] <= NONE) continue;
        low[i] = levels(w, run, t.leader, next[i].member, next[i].level);
        keep(b, low[i], t.leader, next[i].member, next[i].level);
    }
    for (int g = 0; g < NEXT && !stopped(run); g++) {
        int i = 0;
        for (int z = 1; z < PAIRS; z++)
            if (low[z] > low[i]) i = z;
        if (low[i] <= NONE) break;
        low[i] = NONE;
        climb(w, run, t.leader, next[i].member, next[i].level, some, left, b, 0);
    }
}

/* The best teams for one of `leader`, their members from `pool` (positions in `card`).
 *
 * 1. a climb from each team given in `top` (`*held` of them); 2. `starts` climbs per leader, the first
 * from the best team so far, the others from teams drawn among the cards the first left within `slack`
 * of its best; 3. each leader's best team with one of her own cards in it; 4. `kicks` climbs from a
 * good team with two or three members changed, or from a new one; 5. every change of two members of the
 * best three; 6. the best cooldown nodes of every team kept, and a climb over the whole pool from each
 * of the best; 5 and 6 again when they leave others there; 7. a leader with no team among those kept
 * has her best one there. `top` (`room` of them) and `*held` receive the best teams. Returns the teams
 * evaluated, or -1 out of memory. A set `*stop` ends it early with the teams found so far. Without a leader,
 * a pool or room for a team there is none. */
long hd_screen_search(const World *w, int leaders, const int *leader, int n, const int *pool, int starts,
                      int kicks, double slack, unsigned long long seed, int room, Team *top, int *held,
                      const volatile int *stop) {
    if (leaders < 1 || n < 1 || room < 1) {
        *held = 0;
        return 0;
    }
    Best b = {room, 0, top};
    const int given = *held;
    Run run = {calloc(2 * (size_t)w->lanes, sizeof(float)), seed, calloc(ENDS, sizeof(unsigned long long)), stop, 0};
    Team *first = malloc((given + 1) * sizeof *first);
    double *reach = malloc((n + 1) * sizeof *reach);
    int *some = malloc((n + 1) * sizeof *some), *outside = malloc((n + 1) * sizeof *outside);
    Own *own = malloc((leaders + 1) * sizeof *own);
    Team *last = malloc(room * sizeof *last);
    long answer = -1;
    if (!run.live || !run.ends || !first || !reach || !some || !outside || !own || !last) goto done;
    memcpy(first, top, given * sizeof *first);
    for (int l = 0; l < leaders; l++) own[l].v = NONE;
    for (int g = 0; g < given && !stopped(&run); g++) {
        Team *t = first + g;
        int legal = 1;
        for (int a = 0; a < 5; a++) legal &= !clash(w, t->leader, t->member, a, t->member[a]);
        if (!legal) continue;
        const double v = climb(w, &run, t->leader, t->member, t->level, pool, n, &b, 0);
        for (int l = 0; l < leaders; l++)
            if (leader[l] == t->leader) better(own + l, v, t->member, t->level);
    }
    for (int l = 0; l < leaders; l++) {
        double best = NONE;
        int left = n;
        memcpy(some, pool, n * sizeof *some);
        for (int i = 0; i < n; i++) reach[i] = NONE;
        for (int s = 0; s < starts && !stopped(&run); s++) {
            int m[5], level[5] = {2, 2, 2, 2, 2};
            int ready = 0;
            if (s == 0 && l && b.held) { /* the best team so far under this leader, when she may lead it */
                memcpy(m, top[0].member, sizeof m);
                memcpy(level, top[0].level, sizeof level);
                ready = 1;
                for (int a = 0; a < 5; a++) ready &= !clash(w, leader[l], m, a, m[a]);
            }
            if (!ready && !drawn(w, &run, leader[l], m, some, left, pool, n)) break;
            const double v = climb(w, &run, leader[l], m, level, some, left, &b, s ? 0 : reach);
            if (v > best) best = v;
            better(own + l, v, m, level);
            if (s == 0) {
                int k = 0;
                for (int i = 0; i < n; i++)
                    if (reach[i] > best * (1 - slack)) some[k++] = pool[i];
                if (k >= 10) left = k;
                else memcpy(some, pool, n * sizeof *some);
            }
        }
    }
    /* a card of the leading holomem in the team: her two boards are bought once, so no single swap shows
     * its worth */
    for (int l = 0; kicks && l < leaders; l++)
        for (int i = 0; i < n && !stopped(&run); i++) {
            if (w->card[pool[i]].chr != w->card[leader[l]].chr || own[l].v <= NONE) continue;
            int at = -1, m[5], level[5];
            double v = NONE;
            for (int a = 0; a < 5; a++) {
                memcpy(m, own[l].m, sizeof m);
                memcpy(level, own[l].level, sizeof level);
                if (w->card[m[a]].must || clash(w, leader[l], m, a, pool[i])) continue;
                m[a] = pool[i];
                level[a] = 2;
                const double x = eval(w, &run, leader[l], m, level, 0);
                if (x > v) {
                    v = x;
                    at = a;
                }
            }
            if (at < 0) continue;
            memcpy(m, own[l].m, sizeof m);
            memcpy(level, own[l].level, sizeof level);
            m[at] = pool[i];
            level[at] = 2;
            v = climb(w, &run, leader[l], m, level, pool, n, &b, 0);
            better(own + l, v, m, level);
        }
    memcpy(some, pool, n * sizeof *some);
    int left = n;
    if (kicks) left = shortlist(w, &run, &b, 3, slack, pool, n, some);
    for (int s = 0; s < kicks && b.held && !stopped(&run); s++) {
        /* by turns: one of the six best teams, the best team of each leader, and a team made anew */
        int m[5], level[5];
        const int from = draw(&run) % (b.held < 6 ? b.held : 6), l = s / 2 % leaders, fresh = s % 4 == 2;
        int lead = top[from].leader;
        if (s % 2 && own[l].v > NONE) {
            lead = leader[l];
            memcpy(m, own[l].m, sizeof m);
            memcpy(level, own[l].level, sizeof level);
        } else {
            memcpy(m, top[from].member, sizeof m);
            memcpy(level, top[from].level, sizeof level);
        }
        if (fresh) lead = leader[draw(&run) % leaders];
        for (int c = fresh ? 5 : 2 + draw(&run) % 2; c--;) {
            const int a = fresh ? c : (int)(draw(&run) % 5);
            if (w->card[m[a]].must) continue;
            for (int t = 0; t < 100; t++) {
                const int q = some[draw(&run) % left];
                if (!clash(w, lead, m, a, q)) {
                    m[a] = q;
                    level[a] = 2;
                    break;
                }
            }
        }
        int legal = 1; /* another leader (`fresh`) may not lead a member left in place */
        for (int a = 0; a < 5; a++) legal &= !clash(w, lead, m, a, m[a]);
        if (!legal) continue;
        const double v = climb(w, &run, lead, m, level, some, left, &b, 0);
        for (int q = 0; q < leaders; q++)
            if (leader[q] == lead) better(own + q, v, m, level);
    }
    /* the two-member changes of the best three teams and then the last climbs, which may leave others in their
     * place: until the changes of those have been tried too */
    enum { BASES = 3, SCANS = 8 };
    for (int turn = 0, scans = 0;; turn++) {
        const int before = scans;
        for (int k = 0; kicks && k < BASES && k < b.held && scans < SCANS && !stopped(&run);) {
            if (ended(&run, top[k].leader + 2 * WHOLE, top[k].member)) {
                k++;
                continue;
            }
            pairs(w, &run, &b, k, slack, pool, n, some, outside);
            scans++;
            k = 0;
        }
        if (turn && scans == before) break;
        /* A team is kept as a climb passed it, one member away from another and with the nodes of that moment.
         * Each is put in order by the best of its own; where a climb ended, they are already. And it may be one
         * change from a better one, as a climb among the shortlist may end where another card would go on: the
         * best are climbed from over the whole pool, until each of them has been (`WHOLE` marks those) */
        enum { CLIMBED = 24, MOST = 10 * CLIMBED };
        for (int climbs = 0, again = 1; again && !stopped(&run);) {
            again = 0;
            const int kept = b.held;
            memcpy(last, top, kept * sizeof *last);
            for (int i = 0; i < kept && !stopped(&run); i++) {
                Team *t = last + i;
                if (ended(&run, t->leader, t->member)) continue;
                const double v = settled(w, &run, t->leader, t->member, t->level);
                keep(&b, v, t->leader, t->member, t->level);
            }
            for (int i = 0; kicks && climbs < MOST && i < b.held && i < CLIMBED && !stopped(&run);) {
                Team t = top[i];
                if (ended(&run, t.leader + WHOLE, t.member)) {
                    i++;
                    continue;
                }
                if (!ended(&run, t.leader, t.member))
                    keep(&b, settled(w, &run, t.leader, t.member, t.level), t.leader, t.member, t.level);
                climb(w, &run, t.leader, t.member, t.level, pool, n, &b, 0);
                climbs++;
                again = 1;
                i = 0;
            }
        }
    }
    /* a leader none of whose teams is among the best has her best one in place of a last team of another */
    for (int l = 0; l < leaders; l++) {
        int at = 0;
        while (at < b.held && top[at].leader != leader[l]) at++;
        if (own[l].v <= NONE || at < b.held) continue;
        for (at = b.held - 1; b.held == room && at > 0; at--)
            for (int i = 0; i < at; i++)
                if (top[i].leader == top[at].leader) {
                    memmove(top + at, top + at + 1, (--b.held - at) * sizeof *top);
                    break;
                }
        keep(&b, own[l].v, leader[l], own[l].m, own[l].level);
    }
    *held = b.held;
    answer = run.evals;
done:
    free(run.live);
    free(run.ends);
    free(first);
    free(reach);
    free(some);
    free(outside);
    free(own);
    free(last);
    return answer;
}

/* ---------------------------------------------------------------- the calls the oracle checks */
/* `n` teams of eleven numbers (leader, members, levels): each one's value and detail (`full` may be
 * null). Returns 0, or -1 out of memory. */
int hd_screen_eval(const World *w, int n, const int *teams, double *out, Detail *full) {
    Run run = {calloc(2 * (size_t)w->lanes, sizeof(float)), 0, 0, 0, 0};
    if (!run.live) return -1;
    for (int i = 0; i < n; i++) {
        const int *t = teams + i * 11;
        out[i] = eval(w, &run, t[0], t + 1, t + 6, full ? full + i : 0);
    }
    free(run.live);
    return 0;
}

/* The best cooldown nodes of one team, in place of the ones given; its value, or NONE. */
double hd_screen_settled(const World *w, int leader, const int *member, int *level) {
    Run run = {calloc(2 * (size_t)w->lanes, sizeof(float)), 0, 0, 0, 0};
    if (!run.live) return NONE;
    const double v = settled(w, &run, leader, member, level);
    free(run.live);
    return v;
}

int hd_board_arm(int n, const int *pts, const double *val, const int *cd, const int *prev_start,
                 const int *prev, const int *last, int points, double *best, unsigned long long *low,
                 unsigned long long *high) {
    return bc_arm(n, pts, val, cd, prev_start, prev, last, points, best, low, high);
}

void hd_board_join(int points, const double *a, const double *b, double *out, int *cut) {
    bc_join(points, a, b, out, cut);
}
