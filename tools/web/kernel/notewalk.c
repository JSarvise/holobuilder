/* The per-song note walk of `hbuilder.domain.song.score_song_detailed`, in C.
 *
 * This is the SEPARABLE fast path only (power order-invariant, no note reachable
 * from two different slots by two different members' SPECIALs) -- the caller
 * checks both conditions in Python, exactly as the Python path does, and keeps
 * the Python walk for the rest.
 *
 * BIT-IDENTITY IS THE CONTRACT. Every expression below is written in the same
 * order as the Python it replaces, on IEEE-754 doubles:
 *   - build with -O2 -ffp-contract=off and WITHOUT -ffast-math, so the compiler
 *     neither fuses a*b+c into an FMA nor re-associates;
 *   - `py_sum` reproduces CPython >= 3.12's `sum()` over floats, which is
 *     Neumaier-compensated and NOT a plain left fold;
 *   - the E[max] walk sorts by magnitude descending with a STABLE sort, as
 *     `sorted(..., key=-magnitude)` is.
 * tools/web/kernel/test_notewalk.py holds it to `==` against the Python.
 *
 * Live sets are 64-bit masks (up to 64 terms): the SPECIAL activation-rate riders
 * add one term per boosted ACTIVE window (`song._rider_terms`), ~10 a team and up
 * to 25 -- past the 32 a uint32 could hold.
 */
#include <math.h>
#include <stdint.h>
#include <string.h>
#if defined(__SSE2__)
#include <emmintrin.h>
#endif

#define MAX_TERMS 64
#define SLOTS 5
/* the memo of `combined`: 2^MEMO_BITS slots; a team has ~100-1000 distinct live sets on one
 * board. A file that includes this one may ask for more (cdvar.c: one memo for every variant) */
#ifndef MEMO_BITS
#define MEMO_BITS 12
#endif
#define MEMO (1 << MEMO_BITS)

typedef struct {
    int32_t bucket;      /* first-appearance order decides the summation order */
    int32_t is_boost;    /* joins B (the boost maximum) rather than the ratio */
    int32_t owner;       /* member index owning a ratio term, -1 if none */
    int32_t has_target;  /* a boost with a count-targeted recipient set */
    uint32_t target_mask;/* bit i = member i is a recipient */
    int32_t rider;       /* a SPECIAL rider's ACTIVE term, counted from 1; 0 for any other term */
    double magnitude;
    double occupancy;
    double active_boost;
} Term;

/* CPython's builtin sum() for a list of floats (bltinmodule.c, 3.12+). */
static double py_sum(const double *x, int n) {
    if (n == 0) return 0.0;
    double f = 0.0 + x[0];
    double c = 0.0;
    for (int i = 1; i < n; i++) {
        double v = x[i];
        double t = f + v;
        if (fabs(f) >= fabs(v)) c += (f - t) + v;
        else c += (v - t) + f;
        f = t;
    }
    if (c != 0.0 && isfinite(c)) f += c;
    return f;
}

/* `ExpectedMaximumActiveSkill.combine` over (bucket, magnitude, occupancy),
 * every term non-exclusive (the per-song path always passes exclusive=False). */
static double emax_combine(const int32_t *bucket, const double *mag, const double *occ, int n) {
    /* each bucket's terms, by magnitude descending, equals in the order they came */
    int32_t seen[MAX_TERMS];
    uint8_t order[MAX_TERMS][MAX_TERMS], held[MAX_TERMS];
    int nb = 0;
    for (int i = 0; i < n; i++) {
        int b = 0;
        while (b < nb && seen[b] != bucket[i]) b++;
        if (b == nb) { seen[nb] = bucket[i]; held[nb++] = 0; }
        int j = held[b]++;
        while (j > 0 && mag[order[b][j - 1]] < mag[i]) { order[b][j] = order[b][j - 1]; j--; }
        order[b][j] = (uint8_t)i;
    }
    double total = 0.0;
    for (int b = 0; b < nb; b++) {
        double freep = 1.0, used = 0.0, group = 0.0;
        for (int i = 0; i < held[b]; i++) {
            int32_t k = order[b][i];
            group += mag[k] * occ[k] * freep * (1.0 - used);
            freep *= 1.0 - occ[k];
        }
        total += group;
    }
    return total;
}

/* `scoring._score_up_pool` for the terms whose bit is set in `live`. */
static double pool_conditioned(const Term *terms, int nterms, uint64_t live, double skill_effect_up,
                               uint64_t rolled, uint64_t fired, double boost) {
    int32_t rb[MAX_TERMS], bb[MAX_TERMS];
    double rm[MAX_TERMS], ro[MAX_TERMS], bm[MAX_TERMS], bo[MAX_TERMS];
    int32_t rowner[MAX_TERMS], btarget[MAX_TERMS];
    uint32_t bmask[MAX_TERMS];
    int nr = 0, nbst = 0, any_target = 0;
    for (uint64_t left = live; left; left &= left - 1) {
        int i = __builtin_ctzll(left);
        if (i >= nterms) break;
        const Term *t = &terms[i];
        if (t->is_boost) {
            bb[nbst] = t->bucket; bm[nbst] = t->magnitude; bo[nbst] = t->occupancy;
            btarget[nbst] = t->has_target; bmask[nbst] = t->target_mask;
            if (t->has_target) any_target = 1;
            nbst++;
        } else {
            uint64_t bit = UINT64_C(1) << i;
            if (t->active_boost && !(rolled & bit)) {
                double p = t->occupancy;
                double miss = p < 1.0 ? pool_conditioned(terms, nterms, live, skill_effect_up,
                                              rolled | bit, fired, boost) : 0.0;
                double hit = p > 0.0 ? pool_conditioned(terms, nterms, live, skill_effect_up,
                                             rolled | bit, fired | bit, fmax(boost, t->active_boost)) : 0.0;
                return (1.0 - p) * miss + p * hit;
            }
            rb[nr] = t->bucket; rm[nr] = t->magnitude;
            ro[nr] = (rolled & bit) ? (double)((fired & bit) != 0) : t->occupancy;
            rowner[nr] = t->owner;
            nr++;
        }
    }
    /* the largest boost among the ACTIVEs that fired, added to the parenthesis: Python's
     * `skill_effect_up + boost`, summed first */
    skill_effect_up = skill_effect_up + boost;
    double scaled[MAX_TERMS];
    if (!any_target) {
        double multiplier = 1.0 + skill_effect_up + emax_combine(bb, bm, bo, nbst);
        for (int i = 0; i < nr; i++) scaled[i] = rm[i] * multiplier;
        return emax_combine(rb, scaled, ro, nr);
    }
    int32_t sb[MAX_TERMS]; double sm[MAX_TERMS], so[MAX_TERMS]; int ns = 0;
    for (int i = 0; i < nbst; i++) if (!btarget[i]) { sb[ns] = bb[i]; sm[ns] = bm[i]; so[ns] = bo[i]; ns++; }
    double shared = 1.0 + skill_effect_up + emax_combine(sb, sm, so, ns);
    for (int i = 0; i < nr; i++) {
        double parts[MAX_TERMS]; int np = 0;
        for (int j = 0; j < nbst; j++) {
            if (!btarget[j]) continue;
            if (rowner[i] >= 0 && ((bmask[j] >> rowner[i]) & 1u)) parts[np++] = bm[j] * bo[j];
        }
        /* Python: shared + sum(generator); sum() of an empty generator is int 0 */
        double multiplier = shared + py_sum(parts, np);
        scaled[i] = rm[i] * multiplier;
    }
    return emax_combine(rb, scaled, ro, nr);
}

double hd_pool(const Term *terms, int nterms, uint64_t live, double skill_effect_up) {
    return pool_conditioned(terms, nterms, live, skill_effect_up, 0, 0, 0.0);
}

typedef struct {
    const Term *terms; int nterms;
    const double *score_rates; int nrates;
    double skill_effect_up;
    uint64_t keys[MEMO]; double vals[MEMO]; uint8_t full[MEMO]; int used;
} Ctx;

/* `song._strongest_riders` on a live set: of the riders live on one ACTIVE term only the one with
 * the largest occupancy counts, the first of equals. Boost terms stand as they are. */
static uint64_t strongest_riders(const Term *terms, int nterms, uint64_t live) {
    uint64_t kept = live;
    for (uint64_t left = live; left; left &= left - 1) {
        int i = __builtin_ctzll(left);
        if (i >= nterms) break;
        if (!terms[i].rider || terms[i].is_boost || !((kept >> i) & 1u)) continue;
        for (uint64_t rest = left & (left - 1); rest; rest &= rest - 1) {
            int j = __builtin_ctzll(rest);
            if (j >= nterms) break;
            if (terms[j].rider != terms[i].rider || terms[j].is_boost || !((kept >> j) & 1u)) continue;
            if (terms[j].occupancy > terms[i].occupancy) { kept &= ~(UINT64_C(1) << i); break; }
            kept &= ~(UINT64_C(1) << j);
        }
    }
    return kept;
}

/* `_combined(live)`: stacking_model.combine([*score_rates, ratio]) under the
 * additive model, i.e. Python's sum() over that list. Memoised per call. */
static double combined(Ctx *c, uint64_t live) {
    uint32_t h = (uint32_t)((live * 0x9E3779B97F4A7C15ull) >> (64 - MEMO_BITS)) & (MEMO - 1);
    while (c->full[h]) {
        if (c->keys[h] == live) return c->vals[h];
        h = (h + 1) & (MEMO - 1);
    }
    double buf[MAX_TERMS + 1];
    for (int i = 0; i < c->nrates; i++) buf[i] = c->score_rates[i];
    buf[c->nrates] = hd_pool(c->terms, c->nterms, strongest_riders(c->terms, c->nterms, live),
                             c->skill_effect_up);
    double v = py_sum(buf, c->nrates + 1);
    /* never fill the table: an empty slot must stay to end every probe */
    if (c->used < MEMO * 3 / 4) { c->full[h] = 1; c->keys[h] = live; c->vals[h] = v; c->used++; }
    return v;
}

/* The per-note live-term mask, spread in two steps: every note starts from the
 * always-live terms, then each windowed term ORs its bit over its note-index
 * ranges (`ranges` is n pairs of low, high; half-open). Integer ORs only. */
void hd_bits_fill(uint64_t *bits, int note_count, uint64_t always_mask) {
    for (int i = 0; i < note_count; i++) bits[i] = always_mask;
}

void hd_bits_or(uint64_t *bits, int note_count, uint64_t mask, int n, const int32_t *ranges) {
    for (int k = 0; k < n; k++) {
        int lo = ranges[2 * k], hi = ranges[2 * k + 1];
        if (lo < 0) lo = 0;
        if (hi > note_count) hi = note_count;
        if (lo >= hi) continue;
        int i = lo;
#if defined(__SSE2__)
        const __m128i m = _mm_set1_epi64x((long long)mask);
        for (; hi - i >= 2; i += 2) {
            __m128i *at = (__m128i *)(bits + i);
            _mm_storeu_si128(at, _mm_or_si128(_mm_loadu_si128(at), m));
        }
#endif
        for (; i < hi; i++) bits[i] |= mask;
    }
}

/* Each walk is one body, always inlined: the solo entry points pass `fever` NULL as a
 * constant, so their code is the fever-free walk with no branch left, and the `_fever` ones
 * take a Multi Live run's section (`song.FeverBonus`). */
#define HD_INLINE static inline __attribute__((always_inline))

/* SUM of `ceil(constant * w[i] * gain_i)`, the values left in `out` when given; `gain_i` is
 * `g[i]`, or `gain` for every note when `g` is NULL. The products are the scalar expression's,
 * in its order. A value is an integer-valued double far below 2^53, so the order of the sum
 * does not matter. Two notes at a time: truncating to int32 and adding one where that fell
 * short is the ceiling of any value int32 holds; a run with any other value goes to `ceil`. */
HD_INLINE double ceil_sum(const double *w, const double *g, double gain, int n, double constant, double *out) {
    double sum = 0.0;
    int i = 0;
#if defined(__SSE2__)
    const __m128d c = _mm_set1_pd(constant), k = _mm_set1_pd(gain);
    const __m128d one = _mm_set1_pd(1.0), outside = _mm_set1_pd(-2147483648.0);
    __m128d s0 = _mm_setzero_pd(), s1 = _mm_setzero_pd(), bad = _mm_setzero_pd();
#define CEIL_PAIR(at, into) do { \
        __m128d v = _mm_mul_pd(_mm_mul_pd(c, _mm_loadu_pd(w + (at))), g ? _mm_loadu_pd(g + (at)) : k); \
        __m128d whole = _mm_cvtepi32_pd(_mm_cvttpd_epi32(v)); \
        bad = _mm_or_pd(bad, _mm_cmpeq_pd(whole, outside)); \
        whole = _mm_add_pd(whole, _mm_and_pd(_mm_cmplt_pd(whole, v), one)); \
        if (out) _mm_storeu_pd(out + (at), whole); \
        into = _mm_add_pd(into, whole); \
    } while (0)
    for (; n - i >= 4; i += 4) { CEIL_PAIR(i, s0); CEIL_PAIR(i + 2, s1); }
    for (; n - i >= 2; i += 2) CEIL_PAIR(i, s0);
#undef CEIL_PAIR
    if (_mm_movemask_pd(bad)) i = 0;
    else {
        double pair[2];
        _mm_storeu_pd(pair, _mm_add_pd(s0, s1));
        sum = pair[0] + pair[1];
    }
#endif
    for (; i < n; i++) {
        double value = ceil(constant * w[i] * (g ? g[i] : gain));
        if (out) out[i] = value;
        sum += value;
    }
    return sum;
}

static double ceil_run(const double *w, double gain, int n, double constant, double *out) {
    return ceil_sum(w, NULL, gain, n, constant, out);
}
static double ceil_run_total(const double *w, double gain, int n, double constant) {
    return ceil_sum(w, NULL, gain, n, constant, NULL);
}

static double ceil_factors(const double *w, const double *g, int n, double constant, double *out) {
    return ceil_sum(w, g, 0.0, n, constant, out);
}

static double run_total(const double *x, int n) {
    double sum = 0.0;
    int i = 0;
#if defined(__SSE2__)
    __m128d s0 = _mm_setzero_pd(), s1 = _mm_setzero_pd();
    for (; n - i >= 4; i += 4) {
        s0 = _mm_add_pd(s0, _mm_loadu_pd(x + i));
        s1 = _mm_add_pd(s1, _mm_loadu_pd(x + i + 2));
    }
    double pair[2];
    _mm_storeu_pd(pair, _mm_add_pd(s0, s1));
    sum = pair[0] + pair[1];
#endif
    for (; i < n; i++) sum += x[i];
    return sum;
}

/* What the slot-dependent terms add over the notes of one PIECE: a range on which the set of
 * spans over it is constant. */
typedef struct { double score, bonus; } Gain;

/* a piece reached from three slots or more; `run` holds its first note */
typedef struct { int32_t lo, hi, run; } Deep;

typedef struct {
    Ctx *ctx;
    const double *weights, *base;
    const uint64_t *bits, *ends; /* the runs: notes with one live set (and one fever flag) */
    const uint8_t *fever;
    double constant, fever_coef;
} Runs;

/* `SUM(ceil(new) - base)` over notes [lo, hi), `extra` live on them; `run` holds `lo`. */
static Gain piece_gain(const Runs *r, int lo, int hi, int run, uint64_t extra) {
    Gain gain = {0.0, 0.0};
    if (!extra) return gain;
    double fresh[64];
    for (int at = lo; at < hi; run++) {
        int end = (int)r->ends[run] < hi ? (int)r->ends[run] : hi;
        double factor = 1.0 + combined(r->ctx, r->bits[at] | extra);
        if (!(r->fever && r->fever[at])) gain.score += ceil_run_total(r->weights + at, factor, end - at, r->constant);
        else for (int a = at; a < end; a += 64) {
            int n = end - a < 64 ? end - a : 64;
            gain.score += ceil_run(r->weights + a, factor, n, r->constant, fresh);
            gain.bonus += ceil_run_total(fresh, 1.0, n, r->fever_coef)
                        - ceil_run_total(r->base + a, 1.0, n, r->fever_coef);
        }
        at = end;
    }
    gain.score -= run_total(r->base + lo, hi - lo);
    return gain;
}

/* The walk. `cover` is [nspecial][SLOTS][2] half-open note-index ranges; `special_bit[k]` /
 * `special_member[k]` describe slot-dependent term k (a SPECIAL, or an ACTIVE window a rider
 * boosts). Writes the winning permutation (slot -> member index) and returns the total.
 *
 * A note is scored once per live set it can have, not once per order: the notes are cut into
 * runs of one live set, and what the slot-dependent terms reach into pieces under one set of
 * spans. A piece reached from one slot adds a term per (member, slot); one reached from two (a
 * COUPLED chart: an ACTIVE window that runs into the next slot's SPECIAL) a term per pair of
 * them; one reached from three or more is read per order. Every summand is an integer-valued
 * double far below 2^53, so an order's total is the note by note sum's, whatever its order.
 * `totals` (NULL: not asked) takes each allowed order's own total, at its index. */
HD_INLINE double walk_totals(int note_count, const double *note_weights, const uint64_t *fixed_bits,
               double constant,
               const Term *terms, int nterms,
               const double *score_rates, int nrates, double skill_effect_up,
               int nspecial, const int32_t *special_bit, const int32_t *special_member,
               const int32_t *cover, int32_t *best_perm, double *base_scratch,
               uint64_t *extra_scratch, const uint8_t *allowed,
               const uint8_t *fever, double fever_scale, double fever_coef, double *totals) {
    /* `allowed` (NULL: every order) marks the orders to consider by their index in
     * itertools.permutations(range(5)) order: the orders consistent with one outcome of a
     * count-limited recipients tie (`song._support_tie_outcomes`). NAN if it allows none.
     * The memo is on the stack, ~70 KB: the web server scores in THREADS with the GIL released; a
     * `static` memo here would be shared by them, and concurrent /api/row-detail
     * requests would mix teams' scores */
    Ctx ctx;
    ctx.terms = terms; ctx.nterms = nterms;
    ctx.score_rates = score_rates; ctx.nrates = nrates;
    ctx.skill_effect_up = skill_effect_up;
    memset(ctx.full, 0, sizeof ctx.full);
    ctx.used = 0;

    /* `fever` (NULL: solo) marks the fever section's notes; each also pays `ceil(fever_coef x A)`
     * on its awarded `A`, summed apart and weighed by `fever_scale` (`song.FeverBonus`) */
    double fixed_total = 0.0, fixed_bonus = 0.0;
    uint64_t *ends = extra_scratch; /* where each run ends */
    int nruns = 0;
    for (int at = 0; at < note_count;) {
        uint64_t live = fixed_bits[at];
        int end = at + 1, paid = fever && fever[at];
        while (end < note_count && fixed_bits[end] == live && (!fever || !fever[end] == !paid)) end++;
        fixed_total += ceil_run(note_weights + at, 1.0 + combined(&ctx, live), end - at, constant, base_scratch + at);
        if (paid) fixed_bonus += ceil_run_total(base_scratch + at, 1.0, end - at, fever_coef);
        ends[nruns++] = (uint64_t)end;
        at = end;
    }

    /* the pieces' limits, ascending */
    int32_t cuts[2 * SLOTS * MAX_TERMS];
    int ncuts = 0;
    for (int k = 0; k < nspecial * SLOTS; k++) {
        if (cover[2 * k] >= cover[2 * k + 1]) continue;
        for (int side = 0; side < 2; side++) {
            int32_t x = cover[2 * k + side];
            x = x < 0 ? 0 : x > note_count ? note_count : x;
            int j = ncuts;
            while (j > 0 && cuts[j - 1] > x) j--;
            if (j > 0 && cuts[j - 1] == x) continue;
            memmove(cuts + j + 1, cuts + j, (size_t)(ncuts - j) * sizeof *cuts);
            cuts[j] = x;
            ncuts++;
        }
    }
    Runs runs = {&ctx, note_weights, base_scratch, fixed_bits, ends, fever, constant, fever_coef};
    Gain one[SLOTS][SLOTS];                 /* [slot][member] */
    Gain two[SLOTS][SLOTS][SLOTS][SLOTS];   /* [slot][earlier slot][member][earlier member] */
    uint8_t paired[SLOTS][SLOTS];
    memset(one, 0, sizeof one);
    memset(paired, 0, sizeof paired);
    Deep deep[2 * SLOTS * MAX_TERMS];
    int ndeep = 0, run = 0;
    for (int c = 0; c + 1 < ncuts; c++) {
        int lo = cuts[c], hi = cuts[c + 1];
        uint64_t extra[SLOTS][SLOTS]; /* [slot][member] */
        int slots[SLOTS], reached = 0;
        memset(extra, 0, sizeof extra);
        for (int s = 0; s < SLOTS; s++) {
            int any = 0;
            for (int k = 0; k < nspecial; k++) {
                const int32_t *span = cover + 2 * (k * SLOTS + s);
                if (span[0] >= span[1] || span[0] > lo || span[1] < hi) continue;
                extra[s][special_member[k]] |= 1ull << special_bit[k];
                any = 1;
            }
            if (any) slots[reached++] = s;
        }
        if (!reached) continue;
        while ((int)ends[run] <= lo) run++;
        if (reached == 1) {
            int s = slots[0];
            for (int m = 0; m < SLOTS; m++) {
                Gain gain = piece_gain(&runs, lo, hi, run, extra[s][m]);
                one[s][m].score += gain.score; one[s][m].bonus += gain.bonus;
            }
        } else if (reached == 2) {
            int a = slots[0], b = slots[1];
            if (!paired[b][a]) { paired[b][a] = 1; memset(two[b][a], 0, sizeof two[b][a]); }
            uint64_t sets[SLOTS * SLOTS]; Gain gains[SLOTS * SLOTS]; int n = 0;
            for (int mb = 0; mb < SLOTS; mb++) for (int ma = 0; ma < SLOTS; ma++) {
                if (ma == mb) continue;
                uint64_t live = extra[a][ma] | extra[b][mb];
                if (!live) continue;
                int i = 0;
                while (i < n && sets[i] != live) i++;
                if (i == n) { sets[n] = live; gains[n++] = piece_gain(&runs, lo, hi, run, live); }
                two[b][a][mb][ma].score += gains[i].score;
                two[b][a][mb][ma].bonus += gains[i].bonus;
            }
        } else {
            deep[ndeep++] = (Deep){lo, hi, run};
        }
    }

    /* itertools.permutations(range(5)) order, strict `>` keeps the first maximum */
    int p[SLOTS] = {0, 1, 2, 3, 4};
    double best = 0.0; int have = 0;
    double sum[SLOTS + 1], sum_bonus[SLOTS + 1]; /* the order's total through each slot */
    sum[0] = fixed_total; sum_bonus[0] = fixed_bonus;
    int from = 0; /* the first slot whose member changed */
    for (int index = 0;; index++) {
        for (int s = from; s < SLOTS; s++) {
            double score = sum[s] + one[s][p[s]].score, bonus = sum_bonus[s] + one[s][p[s]].bonus;
            for (int e = 0; e < s; e++) if (paired[s][e]) {
                score += two[s][e][p[s]][p[e]].score; bonus += two[s][e][p[s]][p[e]].bonus;
            }
            sum[s + 1] = score; sum_bonus[s + 1] = bonus;
        }
        if (!allowed || allowed[index]) {
            double total = sum[SLOTS], bonus = sum_bonus[SLOTS];
            for (int d = 0; d < ndeep; d++) {
                uint64_t live = 0;
                for (int s = 0; s < SLOTS; s++) for (int k = 0; k < nspecial; k++) {
                    const int32_t *span = cover + 2 * (k * SLOTS + s);
                    if (special_member[k] == p[s] && span[0] <= deep[d].lo && deep[d].hi <= span[1])
                        live |= 1ull << special_bit[k];
                }
                Gain gain = piece_gain(&runs, deep[d].lo, deep[d].hi, deep[d].run, live);
                total += gain.score; bonus += gain.bonus;
            }
            if (fever) total = total + fever_scale * bonus;
            if (totals) totals[index] = total;
            if (!have || total > best) { best = total; have = 1; for (int s = 0; s < SLOTS; s++) best_perm[s] = p[s]; }
        }
        int i = SLOTS - 2;
        while (i >= 0 && p[i] > p[i + 1]) i--;
        if (i < 0) break;
        from = i;
        int j = SLOTS - 1;
        while (p[j] < p[i]) j--;
        int t = p[i]; p[i] = p[j]; p[j] = t;
        for (int a = i + 1, b = SLOTS - 1; a < b; a++, b--) { t = p[a]; p[a] = p[b]; p[b] = t; }
    }
    return have ? best : NAN;
}

HD_INLINE double walk_impl(int note_count, const double *note_weights, const uint64_t *fixed_bits,
               double constant,
               const Term *terms, int nterms,
               const double *score_rates, int nrates, double skill_effect_up,
               int nspecial, const int32_t *special_bit, const int32_t *special_member,
               const int32_t *cover, int32_t *best_perm, double *base_scratch,
               uint64_t *extra_scratch, const uint8_t *allowed,
               const uint8_t *fever, double fever_scale, double fever_coef) {
    return walk_totals(note_count, note_weights, fixed_bits, constant, terms, nterms, score_rates, nrates,
                       skill_effect_up, nspecial, special_bit, special_member, cover, best_perm,
                       base_scratch, extra_scratch, allowed, fever, fever_scale, fever_coef, NULL);
}

double hd_walk(int note_count, const double *note_weights, const uint64_t *fixed_bits,
               double constant,
               const Term *terms, int nterms,
               const double *score_rates, int nrates, double skill_effect_up,
               int nspecial, const int32_t *special_bit, const int32_t *special_member,
               const int32_t *cover, int32_t *best_perm, double *base_scratch,
               uint64_t *extra_scratch, const uint8_t *allowed) {
    return walk_impl(note_count, note_weights, fixed_bits, constant, terms, nterms, score_rates, nrates,
                     skill_effect_up, nspecial, special_bit, special_member, cover, best_perm,
                     base_scratch, extra_scratch, allowed, NULL, 0.0, 0.0);
}

double hd_walk_fever(int note_count, const double *note_weights, const uint64_t *fixed_bits,
               double constant,
               const Term *terms, int nterms,
               const double *score_rates, int nrates, double skill_effect_up,
               int nspecial, const int32_t *special_bit, const int32_t *special_member,
               const int32_t *cover, int32_t *best_perm, double *base_scratch,
               uint64_t *extra_scratch, const uint8_t *allowed,
                     const uint8_t *fever, double fever_scale, double fever_coef) {
    return walk_impl(note_count, note_weights, fixed_bits, constant, terms, nterms, score_rates, nrates,
                     skill_effect_up, nspecial, special_bit, special_member, cover, best_perm,
                     base_scratch, extra_scratch, allowed, fever, fever_scale, fever_coef);
}

/* The walk takes a coupled chart as any other: the names stay for the callers that ask. */
double hd_walk_general(int note_count, const double *note_weights, const uint64_t *fixed_bits,
               double constant,
               const Term *terms, int nterms,
               const double *score_rates, int nrates, double skill_effect_up,
               int nspecial, const int32_t *special_bit, const int32_t *special_member,
               const int32_t *cover, int32_t *best_perm, double *base_scratch,
               uint64_t *extra_scratch, const uint8_t *allowed) {
    return walk_impl(note_count, note_weights, fixed_bits, constant, terms, nterms, score_rates, nrates,
                     skill_effect_up, nspecial, special_bit, special_member, cover, best_perm,
                     base_scratch, extra_scratch, allowed, NULL, 0.0, 0.0);
}

double hd_walk_general_fever(int note_count, const double *note_weights, const uint64_t *fixed_bits,
               double constant,
               const Term *terms, int nterms,
               const double *score_rates, int nrates, double skill_effect_up,
               int nspecial, const int32_t *special_bit, const int32_t *special_member,
               const int32_t *cover, int32_t *best_perm, double *base_scratch,
               uint64_t *extra_scratch, const uint8_t *allowed,
                             const uint8_t *fever, double fever_scale, double fever_coef) {
    return walk_impl(note_count, note_weights, fixed_bits, constant, terms, nterms, score_rates, nrates,
                     skill_effect_up, nspecial, special_bit, special_member, cover, best_perm,
                     base_scratch, extra_scratch, allowed, fever, fever_scale, fever_coef);
}

/* ------------------------------------------------------------------------------------------
 * ONE CALL PER (TEAM, CHART): the per-chart preparation of `song._score_song` and the walk.
 *
 * The team arrives as TEMPLATES, its terms with everything no chart moves (bucket, magnitude,
 * occupancy, recipients, an ACTIVE's interval and duration, a COMBO-gated override's two
 * magnitudes, each SPECIAL rider's boosted occupancy on it), built once per board in Python
 * (`song._chart_kernel_spec`). Here, on one chart, as the Python does it and in its order:
 *   - each ACTIVE's windows on its cooldown lattice (`song._lattice_windows`), split by the
 *     chart's combo at each check when its override is combo-gated (`song._combo_split`);
 *   - each SPECIAL whose override is combo-gated split the same way by the combo at each cue:
 *     the override's term live in the slots whose cue has reached it, the base's in the rest;
 *   - the SPECIAL activation-rate riders on the windows their host's slot covers
 *     (`song._rider_hosts`, `song._rider_terms`), the leader's outfit terms last;
 *   - the live masks, the SPECIAL cover ranges, the coupling test, and the walk itself
 *     (`hd_walk` / `hd_walk_general`).
 * Returns 0 with the total and the winning order; 1 when the team needs the Python walk (more
 * terms than the masks hold, more windows than this holds);
 * 2 when `allowed` admits no order. Bit-identical to the Python (`test_notewalk.py`).
 */

#define CK_TI 11      /* ints per template */
#define CK_TD 7       /* doubles per template */
#define CK_HI 3       /* ints per rider host */
#define CK_MAX_WIN 2048

enum { K_ALWAYS = 0, K_NEVER = 1, K_ACTIVE = 2, K_SPECIAL = 3, K_RIDER = 4 };

typedef struct {
    int kind;                 /* K_ALWAYS, K_NEVER (no window), K_ACTIVE (windows), K_SPECIAL, K_RIDER */
    int tmpl;                 /* its template: bucket, recipients, rider occupancies */
    int member;               /* a SPECIAL's member, a rider's host */
    int w0, wn;               /* windows [w0, w0 + wn) of the window buffer */
    int rider_base;           /* a rider's ACTIVE term (index among the member terms) */
    double sdur;              /* a SPECIAL's duration */
    double magnitude, occupancy;
    int cov_ok[SLOTS];        /* a SPECIAL or a rider: live when its member sits in this slot */
    double cov_s[SLOTS], cov_e[SLOTS];
} Prep;

/* Python's bisect.bisect_left on an ascending double array */
static int bisect_left_d(const double *a, int n, double x) {
    if (n <= 0) return 0;
    const double *from = a;
    while (n > 1) { /* the same steps for every x: no branch to predict */
        int half = n >> 1;
        from = from[half - 1] < x ? from + half : from;
        n -= half;
    }
    return (int)(from - a) + (*from < x);
}

/* `song._lattice_windows`: check k at k * interval for k = 1, 2, ... while <= song_seconds */
static int lattice(double interval, double duration, double song_seconds,
                   double *ws, double *we, int at, int cap) {
    int n = 0;
    for (long k = 1; (double)k * interval <= song_seconds; k++) {
        if (at + n >= cap) return -1;
        double start = (double)k * interval;
        ws[at + n] = start;
        we[at + n] = start + duration;
        n++;
    }
    return n;
}

/* What the walk reads of one chart, once its terms are placed: the terms, the live mask of
 * every note (`bits`, the caller's), the SPECIAL cover ranges and whether two members' slots
 * share a note. Everything here is fixed by the chart and the team's terms (`ti`, `td`, `rq`,
 * `hi`, `hd`); the score's constant and the stacking inputs are not read. */
typedef struct {
    Term terms[MAX_TERMS];
    int np, nspecial, coupled;
    int32_t special_bit[MAX_TERMS], special_member[MAX_TERMS], cover[MAX_TERMS * SLOTS * 2];
} ChartPrep;

/* `score_chart_impl` up to the walk. 0, or 1 when the team needs the Python walk. */
HD_INLINE int chart_prep(int nt, const int32_t *ti, const double *td, const double *rq,
                   int nh, const int32_t *hi, const double *hd,
                   int note_count, const double *times,
                   const double *cues, double song_seconds,
                   uint64_t *bits, ChartPrep *out) {
    /* on the stack: the server walks in threads with the GIL released */
    double ws[CK_MAX_WIN], we[CK_MAX_WIN];
    Prep p[MAX_TERMS];
    int np = 0, nw = 0;

    /* 1. the member terms, in recipe order, each ACTIVE split by the combo it is reached at */
    for (int t = 0; t < nt; t++) {
        const int32_t *a = ti + t * CK_TI;
        const double *d = td + t * CK_TD;
        if (!a[9]) continue; /* the outfit's terms come last */
        int kind = a[0];
        if (kind == K_ACTIVE) {
            int wn = lattice(d[2], d[3], song_seconds, ws, we, nw, CK_MAX_WIN);
            if (wn < 0) return 1;
            if (a[7] && wn > 0) {
                /* `_combo_split`: the checks the chart's combo has reached first, then the rest */
                int w0 = nw;
                double hs[256], he[256], ms[256], me[256];
                int nhit = 0, nmiss = 0;
                if (wn > 256) return 1;
                for (int w = 0; w < wn; w++) {
                    int combo = bisect_left_d(times, note_count, ws[w0 + w]);
                    int reached = a[7] == 2 ? combo <= a[8] : combo >= a[8];
                    if (reached) { hs[nhit] = ws[w0 + w]; he[nhit] = we[w0 + w]; nhit++; }
                    else { ms[nmiss] = ws[w0 + w]; me[nmiss] = we[w0 + w]; nmiss++; }
                }
                for (int w = 0; w < nhit; w++) { ws[w0 + w] = hs[w]; we[w0 + w] = he[w]; }
                for (int w = 0; w < nmiss; w++) { ws[w0 + nhit + w] = ms[w]; we[w0 + nhit + w] = me[w]; }
                if (nhit) {
                    if (np >= MAX_TERMS) return 1;
                    Prep *q = &p[np++];
                    q->kind = K_ACTIVE; q->tmpl = t; q->member = -1; q->rider_base = -1; q->sdur = 0.0;
                    q->w0 = w0; q->wn = nhit; q->magnitude = d[4]; q->occupancy = d[1];
                }
                if (nmiss) {
                    if (np >= MAX_TERMS) return 1;
                    Prep *q = &p[np++];
                    q->kind = K_ACTIVE; q->tmpl = t; q->member = -1; q->rider_base = -1; q->sdur = 0.0;
                    q->w0 = w0 + nhit; q->wn = nmiss; q->magnitude = d[5]; q->occupancy = d[1];
                }
                nw += wn;
                continue;
            }
            if (np >= MAX_TERMS) return 1;
            Prep *q = &p[np++];
            q->kind = wn > 0 ? K_ACTIVE : K_NEVER; q->tmpl = t; q->member = -1; q->rider_base = -1;
            q->sdur = 0.0; q->w0 = nw; q->wn = wn; q->magnitude = d[0]; q->occupancy = d[1];
            nw += wn;
            continue;
        }
        if (kind == K_SPECIAL) {
            /* `_combo_split`: with a combo-gated override, the cues the chart's combo has
             * reached take its magnitude and the rest the base, as two terms of one member */
            int reached[SLOTS], nhit = 0;
            for (int s = 0; s < SLOTS; s++) {
                int combo = bisect_left_d(times, note_count, cues[s]);
                reached[s] = !a[7] || (a[7] == 2 ? combo <= a[8] : combo >= a[8]);
                nhit += reached[s];
            }
            for (int part = 0; part < 2; part++) {
                if (part == 0 ? nhit == 0 : nhit == SLOTS) continue;
                if (np >= MAX_TERMS) return 1;
                Prep *q = &p[np++];
                q->kind = K_SPECIAL; q->tmpl = t; q->member = a[6]; q->rider_base = -1;
                q->sdur = d[3]; q->w0 = 0; q->wn = 0; q->occupancy = d[1];
                q->magnitude = !a[7] ? d[0] : part == 0 ? d[4] : d[5];
                for (int s = 0; s < SLOTS; s++) {
                    q->cov_ok[s] = part == 0 ? reached[s] : !reached[s];
                    q->cov_s[s] = cues[s];
                    q->cov_e[s] = cues[s] + d[3];
                }
            }
            continue;
        }
        if (np >= MAX_TERMS) return 1;
        Prep *q = &p[np++];
        q->kind = kind; q->tmpl = t; q->member = -1; q->rider_base = -1;
        q->sdur = 0.0; q->w0 = 0; q->wn = 0;
        q->magnitude = d[0]; q->occupancy = d[1];
    }
    int nmember = np;

    /* 2. the riders: per host (its SPECIAL's span per cue, its gate read at each cue), per
     *    member term it boosts, one term per k-th window its slots cover */
    for (int h = 0; h < nh; h++) {
        const int32_t *b = hi + h * CK_HI;
        double dur = hd[h];
        int ok[SLOTS]; double ss[SLOTS], se[SLOTS];
        for (int s = 0; s < SLOTS; s++) {
            int on;
            if (b[1] == 2 || b[1] == 3) {
                int combo = bisect_left_d(times, note_count, cues[s]);
                on = b[1] == 3 ? combo <= b[2] : combo >= b[2];
            } else on = b[1] == 1;
            ok[s] = on; ss[s] = cues[s]; se[s] = cues[s] + dur;
        }
        for (int base = 0; base < nmember; base++) {
            const Prep *m = &p[base];
            double occ = rq[m->tmpl * (nh > 0 ? nh : 1) + h];
            if (m->kind != K_ACTIVE || m->wn == 0 || !(occ >= 0.0)) continue;
            int idx[SLOTS][256], cnt[SLOTS], most = 0;
            if (m->wn > 256) return 1;
            for (int s = 0; s < SLOTS; s++) {
                cnt[s] = 0;
                if (!ok[s]) continue;
                for (int w = 0; w < m->wn; w++) {
                    double st = ws[m->w0 + w];
                    if (ss[s] <= st && st < se[s]) idx[s][cnt[s]++] = m->w0 + w;
                }
                if (cnt[s] > most) most = cnt[s];
            }
            for (int k = 0; k < most; k++) {
                if (np >= MAX_TERMS) return 1;
                Prep *q = &p[np++];
                q->kind = K_RIDER; q->tmpl = m->tmpl; q->member = b[0]; q->rider_base = base;
                q->sdur = 0.0; q->w0 = 0; q->wn = 0; q->magnitude = m->magnitude; q->occupancy = occ;
                for (int s = 0; s < SLOTS; s++) {
                    q->cov_ok[s] = k < cnt[s];
                    q->cov_s[s] = k < cnt[s] ? ws[idx[s][k]] : 0.0;
                    q->cov_e[s] = k < cnt[s] ? we[idx[s][k]] : 0.0;
                }
            }
        }
    }

    /* 3. the leader's outfit terms */
    for (int t = 0; t < nt; t++) {
        const int32_t *a = ti + t * CK_TI;
        const double *d = td + t * CK_TD;
        if (a[9]) continue;
        if (np >= MAX_TERMS) return 1;
        Prep *q = &p[np++];
        q->tmpl = t; q->member = -1; q->rider_base = -1; q->sdur = 0.0; q->w0 = nw; q->wn = 0;
        q->magnitude = d[0]; q->occupancy = d[1];
        if (a[0] == K_ACTIVE) {
            int wn = lattice(d[2], d[3], song_seconds, ws, we, nw, CK_MAX_WIN);
            if (wn < 0) return 1;
            q->wn = wn; nw += wn;
            q->kind = wn > 0 ? K_ACTIVE : K_NEVER;
        } else if (a[0] == K_SPECIAL) {
            return 1; /* an outfit has no slot (the Python raises) */
        } else q->kind = a[0];
    }

    /* the terms as the walk reads them, the live masks and the SPECIAL cover ranges */
    Term *terms = out->terms;
    uint64_t always = 0;
    int32_t *special_bit = out->special_bit, *special_member = out->special_member, *cover = out->cover;
    int nspecial = 0;
    for (int i = 0; i < np; i++) {
        const int32_t *a = ti + p[i].tmpl * CK_TI;
        Term *o = &terms[i];
        o->bucket = a[1]; o->is_boost = a[2]; o->owner = a[3];
        o->has_target = a[4]; o->target_mask = (uint32_t)a[5];
        o->rider = p[i].kind == K_RIDER ? p[i].rider_base + 1 : 0;
        o->magnitude = p[i].magnitude; o->occupancy = p[i].occupancy;
        o->active_boost = td[p[i].tmpl * CK_TD + 6];
        if (p[i].kind == K_ALWAYS) always |= 1ull << i;
    }
    for (int i = 0; i < note_count; i++) bits[i] = always;
    for (int i = 0; i < np; i++) {
        if (p[i].kind == K_ACTIVE) {
            uint64_t mask = 1ull << i;
            for (int w = 0; w < p[i].wn; w++) {
                int lo = bisect_left_d(times, note_count, ws[p[i].w0 + w]);
                int hi_ = bisect_left_d(times, note_count, we[p[i].w0 + w]);
                hd_bits_or(bits, note_count, mask, 1, (int32_t[2]){lo, hi_});
            }
        } else if (p[i].kind == K_SPECIAL || p[i].kind == K_RIDER) {
            int32_t *c = cover + nspecial * SLOTS * 2;
            for (int s = 0; s < SLOTS; s++) {
                if (p[i].cov_ok[s]) {
                    c[2 * s] = bisect_left_d(times, note_count, p[i].cov_s[s]);
                    c[2 * s + 1] = bisect_left_d(times, note_count, p[i].cov_e[s]);
                } else { c[2 * s] = 0; c[2 * s + 1] = 0; }
            }
            special_bit[nspecial] = i;
            special_member[nspecial] = p[i].member;
            nspecial++;
        }
    }

    /* coupled: a note reachable from two different slots by two different members */
    int coupled = 0;
    for (int x = 0; x < nspecial && !coupled; x++)
        for (int sx = 0; sx < SLOTS && !coupled; sx++) {
            int lx = cover[(x * SLOTS + sx) * 2], hx = cover[(x * SLOTS + sx) * 2 + 1];
            if (lx >= hx) continue;
            for (int y = 0; y < nspecial && !coupled; y++)
                for (int sy = 0; sy < SLOTS; sy++) {
                    if (y == x && sy <= sx) continue;
                    if (y < x) continue;
                    int ly = cover[(y * SLOTS + sy) * 2], hy = cover[(y * SLOTS + sy) * 2 + 1];
                    if (ly >= hy) continue;
                    if (sx != sy && special_member[x] != special_member[y] && lx < hy && ly < hx) {
                        coupled = 1;
                        break;
                    }
                }
        }

    out->np = np;
    out->nspecial = nspecial;
    out->coupled = coupled;
    return 0;
}

HD_INLINE int score_chart_impl(int nt, const int32_t *ti, const double *td, const double *rq,
                   int nh, const int32_t *hi, const double *hd,
                   int note_count, const double *times, const double *note_weights,
                   const double *cues, double song_seconds, double constant,
                   const double *score_rates, int nrates, double skill_effect_up,
                   const uint8_t *allowed, double *base_scratch, uint64_t *extra_scratch,
                   uint64_t *bits, double *out_total, int32_t *out_perm,
                   const uint8_t *fever, double fever_scale, double fever_coef, double *totals) {
    ChartPrep c;
    int status = chart_prep(nt, ti, td, rq, nh, hi, hd, note_count, times, cues, song_seconds, bits, &c);
    if (status) return status;
    double total = walk_totals(note_count, note_weights, bits, constant, c.terms, c.np, score_rates, nrates,
                               skill_effect_up, c.nspecial, c.special_bit, c.special_member, c.cover, out_perm,
                               base_scratch, extra_scratch, allowed, fever, fever_scale, fever_coef, totals);
    if (total != total) return 2;
    *out_total = total;
    return 0;
}

int hd_score_chart(int nt, const int32_t *ti, const double *td, const double *rq,
                   int nh, const int32_t *hi, const double *hd,
                   int note_count, const double *times, const double *note_weights,
                   const double *cues, double song_seconds, double constant,
                   const double *score_rates, int nrates, double skill_effect_up,
                   const uint8_t *allowed, double *base_scratch, uint64_t *extra_scratch,
                   uint64_t *bits, double *out_total, int32_t *out_perm) {
    return score_chart_impl(nt, ti, td, rq, nh, hi, hd, note_count, times, note_weights, cues, song_seconds,
                             constant, score_rates, nrates, skill_effect_up, allowed, base_scratch,
                             extra_scratch, bits, out_total, out_perm, NULL, 0.0, 0.0, NULL);
}

int hd_score_chart_fever(int nt, const int32_t *ti, const double *td, const double *rq,
                   int nh, const int32_t *hi, const double *hd,
                   int note_count, const double *times, const double *note_weights,
                   const double *cues, double song_seconds, double constant,
                   const double *score_rates, int nrates, double skill_effect_up,
                   const uint8_t *allowed, double *base_scratch, uint64_t *extra_scratch,
                   uint64_t *bits, double *out_total, int32_t *out_perm,
                         const uint8_t *fever, double fever_scale, double fever_coef) {
    return score_chart_impl(nt, ti, td, rq, nh, hi, hd, note_count, times, note_weights, cues, song_seconds,
                             constant, score_rates, nrates, skill_effect_up, allowed, base_scratch,
                             extra_scratch, bits, out_total, out_perm, fever, fever_scale, fever_coef, NULL);
}

/* The same, and in `totals` (120 doubles) every allowed order's total. `fever` NULL: a solo run. */
int hd_score_chart_orders(int nt, const int32_t *ti, const double *td, const double *rq,
                   int nh, const int32_t *hi, const double *hd,
                   int note_count, const double *times, const double *note_weights,
                   const double *cues, double song_seconds, double constant,
                   const double *score_rates, int nrates, double skill_effect_up,
                   const uint8_t *allowed, double *base_scratch, uint64_t *extra_scratch,
                   uint64_t *bits, double *out_total, int32_t *out_perm,
                         const uint8_t *fever, double fever_scale, double fever_coef, double *totals) {
    return score_chart_impl(nt, ti, td, rq, nh, hi, hd, note_count, times, note_weights, cues, song_seconds,
                             constant, score_rates, nrates, skill_effect_up, allowed, base_scratch,
                             extra_scratch, bits, out_total, out_perm, fever, fever_scale, fever_coef, totals);
}

/* cdvar and standalone experiments include the walk implementation. Only
 * the notewalk library exports the board ABI. Both builds use GCC. */
#if __INCLUDE_LEVEL__ == 0
#include "score_batch.h"
#include "board_power.h"
#include "score_trial.h"
#include <stdlib.h>
#include <string.h>


int hb_score_batch_abi(void) { return HB_SCORE_BATCH_ABI; }

int hb_board_power(const HbStatOp *ops, int32_t count, const double *mu, int32_t nodes,
                   const HbPowerBasis *basis, double *song_power) {
    if (!basis || !song_power || nodes < 0 || count < 0 || (nodes && !mu) || (count && !ops)) return -1;
    double flat[5][3] = {{0}}, rate[5][3] = {{0}}, group[5] = {0};
    double cast_flat[5] = {0}, cast_rate[5][3] = {{0}};
    for (int i = 0; i < count; i++) {
        HbStatOp op = ops[i];
        if (op.node < 0 || op.node >= nodes || op.kind < 0 || op.kind > 4) return -1;
        double factor = mu[op.node];
        if (!factor) continue;
        double v = op.value * factor;
        if (op.kind == 0 || op.kind == 1 || op.kind == 3) {
            if (factor != 1) v = ceil(v);
            /* Flat subtotals can only be regrouped when all addends are exact integers. */
            if (v != floor(v) || fabs(v) > 1000000 || count > 1000000) return 1;
        }
        for (int m = 0; m < 5; m++) {
            if (!(op.member_mask & (1 << m))) continue;
            if (op.kind == 1) { group[m] += v; continue; }
            for (int s = 0; s < 3; s++) {
                if (!(op.stat_mask & (1 << s))) continue;
                switch (op.kind) {
                    case 0: flat[m][s] += v; break;
                    case 2: rate[m][s] += v; break;
                    case 3: cast_flat[m] += v; break;
                    case 4: cast_rate[m][s] += v; break;
                }
            }
        }
    }
    double board = 0, cast = 0, up = 0, cast_up = 0;
    for (int m = 0; m < 5; m++) {
        double member = 0, singer = cast_flat[m];
        for (int s = 0; s < 3; s++) {
            double stat = basis->stats[m][s], plain = ceil(rate[m][s] * stat);
            member += flat[m][s] + fmin(group[m], basis->grouping_cap) + plain;
            singer += ceil((rate[m][s] + cast_rate[m][s]) * stat) - plain;
        }
        board += member;
        cast += singer;
        if (basis->absolute && basis->permyriad) {
            double old = basis->bases[m] + member, next = old + singer;
            /* Integer inputs put the quotient on the 1/10000 grid. In this
             * range Python's six-decimal round cannot move it across an integer. */
            if (basis->permyriad < 0 || basis->permyriad > 100000 || old != floor(old) ||
                next != floor(next) || old < 0 || next < 0 || old > 100000000 || next > 100000000) return 1;
            int64_t p = basis->permyriad;
            int64_t old_up = ((int64_t)old * p + 9999) / 10000;
            up += (double)old_up;
            cast_up += (double)(((int64_t)next * p + 9999) / 10000 - old_up);
        }
    }
    *song_power = basis->absolute ? ((basis->fixed + board) + basis->memory + up) + (cast + cast_up)
                                  : basis->fixed + (board + cast);
    return 0;
}

int hb_place(const HbLayout *layout, const int32_t *occupants, double *multiplier) {
    if (!layout || layout->nodes < 0 || layout->sockets < 0 || layout->cards < 0 ||
        layout->edges < 0 || !layout->offsets || (layout->nodes && !multiplier) ||
        (layout->sockets && !occupants) || (layout->edges && !layout->reach) ||
        (layout->cards && (!layout->shape || !layout->permil)) ||
        layout->offsets[0] != 0 || layout->offsets[layout->nodes] != layout->edges) return -1;
    for (int s = 0; s < layout->sockets; s++) {
        int card = occupants[s];
        if (card < -1 || card >= layout->cards) return -1;
        if (card < 0) continue;
        for (int prev = 0; prev < s; prev++) if (occupants[prev] == card) return -1;
    }
    for (int n = 0; n < layout->nodes; n++) {
        int start = layout->offsets[n], end = layout->offsets[n + 1];
        if (end < start || end > layout->edges) return -1;
        int64_t permil = 0;
        for (int i = start; i < end; i++) {
            HbReach hit = layout->reach[i];
            if (hit.socket < 0 || hit.socket >= layout->sockets) return -1;
            int card = occupants[hit.socket];
            if (card >= 0 && layout->shape[card] == hit.shape) permil += layout->permil[card];
        }
        /* build_board writes the multiplier rounded to six decimal places. */
        multiplier[n] = (1000 + permil) / 1000.0;
    }
    return 0;
}

static int fold_span(const HbMove *m, HbSpan span, double *out) {
    if (span.start < 0 || span.count < 0 || span.start > m->neffects - span.count) return -1;
    double sum = 0.0;
    for (int i = span.start; i < span.start + span.count; i++) {
        HbEffect e = m->effects[i];
        if (e.node < 0 || e.node >= m->nodes) return -1;
        sum += e.value * m->multiplier[e.node];
    }
    *out = sum;
    return 0;
}

static double chance(double base, double rate) {
    float up = (float)(rate * 1000.0);
    float x = (1000.0f + up) * (float)(base * 1000.0);
    return fmin(1.0, truncf(x / 1000.0f) / 1000.0);
}

static int earlier(const int32_t *a, const int32_t *b) {
    for (int i = 0; i < SLOTS; i++) if (a[i] != b[i]) return a[i] < b[i];
    return 0;
}

/* The ACTIVE rows of `m` folded into the chart's term data: each row's firing chance and
 * cooldown period (`td`) and its riders' boosted occupancies (`rq`), in `j`'s layout. Without
 * ACTIVE rows nothing is written (the chart's own `td`, `rq` stand). 0, 1 for the Python walk,
 * -1 for invalid input. */
static int outcome_terms(const HbMove *m, const HbChartJob *j, double *td, double *rq) {
    if (!m->nactive) return 0;
    if (!j->nt || (j->nh && !m->host_rates)) return -1;
    memcpy(td, j->td, j->nt * CK_TD * sizeof(double));
    if (j->nh) memcpy(rq, j->rq, j->nt * j->nh * sizeof(double));
    for (int a = 0; a < m->nactive; a++) {
        const HbActive *act = m->active + a;
        if (act->term < 0 || act->term >= j->nt) return -1;
        const int32_t *term = j->ti + act->term * CK_TI;
        if (term[0] != K_ACTIVE) return 1;
        double cd, board_rate;
        if (fold_span(m, act->cd, &cd) || fold_span(m, act->prob, &board_rate)) return -1;
        double rate = act->team_rate + board_rate;
        double p = m->all_fire ? 1.0 : chance(act->base_probability, rate);
        td[act->term * CK_TD + 1] = p;
        td[act->term * CK_TD + 2] = act->interval / (1.0 + (act->manual_cd + cd));
        for (int h = 0; h < j->nh; h++) {
            double boosted = chance(act->base_probability, rate + m->host_rates[h]);
            rq[act->term * j->nh + h] =
                term[9] && p > 0 && p < 1 && boosted > p ? (boosted - p) / (1.0 - p) : -1.0;
        }
    }
    return 0;
}

/* The chart's score constant under `m`'s power and yellow. 0, or -1 for invalid input. */
static int outcome_constant(const HbMove *m, const HbChartJob *j, double yellow, double *out) {
    double constant = j->constant;
    if (m->power) {
        const HbPower *p = m->power;
        if (!(p->perfect > 0)) return -1;
        constant = p->power * p->coefficient * p->music / p->perfect;
    }
    if (m->singers || m->power) constant *= 1.0 + yellow;
    *out = constant;
    return 0;
}

/* The checks of a chart job before it is scored: 0, 1 for the Python walk, -1 invalid. */
static int outcome_valid(const HbChartJob *j, int capacity) {
    if (j->notes < 1 || j->notes > capacity || !j->times || !j->weights || !j->cues ||
        j->nt < 0 || j->nh < 0 || j->nrates < 0 || (j->nt && (!j->ti || !j->td)) ||
        (j->nh && (!j->hi || !j->hd || (j->nt && !j->rq))) || (j->nrates && !j->rates)) return -1;
    if (j->nt > MAX_TERMS || j->nrates > MAX_TERMS || j->nh > SLOTS) return 1;
    for (int t = 0; t < j->nt; t++) {
        const int32_t *term = j->ti + t * CK_TI;
        if (term[0] < K_ALWAYS || term[0] > K_SPECIAL || term[3] < -1 || term[3] >= SLOTS ||
            (term[0] == K_SPECIAL && (term[6] < 0 || term[6] >= SLOTS))) return -1;
    }
    for (int h = 0; h < j->nh; h++)
        if (j->hi[h * CK_HI] < 0 || j->hi[h * CK_HI] >= SLOTS) return -1;
    if (j->allowed) {
        int i = 0;
        while (i < 120 && !j->allowed[i]) i++;
        if (i == 120) return -1;
    }
    return 0;
}

static int score_outcome(const HbMove *m, const HbChartJob *j, double yellow, int capacity,
                         double *base, uint64_t *extra, uint64_t *bits, HbChartResult *out) {
    int status = outcome_valid(j, capacity);
    if (status) return status;
    double td[MAX_TERMS * CK_TD], rq[MAX_TERMS * SLOTS];
    status = outcome_terms(m, j, td, rq);
    if (status) return status;
    double constant;
    if (outcome_constant(m, j, yellow, &constant)) return -1;
    return hd_score_chart_fever(j->nt, j->ti, m->nactive ? td : j->td, m->nactive ? rq : j->rq,
        j->nh, j->hi, j->hd, j->notes, j->times, j->weights, j->cues, j->seconds, constant,
        j->rates, j->nrates, j->skill_up, j->allowed, base, extra, bits, &out->total, out->order,
        j->fever, j->fever_scale, j->fever_coef);
}

/* The yellow of a move: its singers' spans summed as Python sums them, under the cap. 0, 1 for
 * more singers than this holds, -1 for invalid input. */
static int move_yellow(const HbMove *m, double *out) {
    double sums[64], yellow = m->power ? m->power->base_yellow : 0.0;
    if (m->singers > 64) return 1;
    for (int s = 0; s < m->singers; s++)
        if (fold_span(m, m->singer[s], &sums[s])) return -1;
    if (m->singers) yellow = fmin(py_sum(sums, m->singers), m->cap);
    *out = yellow;
    return 0;
}

int hb_fold_score_batch(const HbMove *moves, int32_t count, int32_t capacity,
                        double *base, uint64_t *extra, uint64_t *bits, HbChartResult *out) {
    if (count < 0 || capacity < 0 || (count && (!moves || !out || !base || !extra || !bits))) return -1;
    for (int i = 0; i < count; i++) {
        const HbMove *m = moves + i;
        if (m->noutcomes < 1 || !m->outcomes || m->singers < 0 || m->neffects < 0 ||
            m->nodes < 0 || m->nactive < 0 || (m->singers && !m->singer) ||
            (m->nodes && !m->multiplier) || (m->neffects && !m->effects) ||
            (m->nactive && !m->active)) return -1;
        out[i] = (HbChartResult){0};
        double yellow;
        int said = move_yellow(m, &yellow);
        if (said < 0) return -1;
        if (said) { out[i].status = 1; continue; }
        for (int o = 0; o < m->noutcomes; o++) {
            HbChartResult got = {0};
            int status = score_outcome(m, m->outcomes + o, yellow, capacity, base, extra, bits, &got);
            if (status < 0) return -1;
            if (status) { out[i].status = status; break; }
            if (!o || got.total > out[i].total ||
                (got.total == out[i].total && earlier(got.order, out[i].order))) out[i] = got;
        }
    }
    return 0;
}

/* ------------------------------------------------------------------------------------------
 * THE TRIAL HANDLE (score_trial.h): one board program, a scored state, trials against it.
 *
 * A trial is scored by the very steps of `hb_fold_score_batch` on the move the state with the
 * trial's changes makes, with three exact shortcuts:
 *   - every node's multiplier equal to the state's: the move is the state's, so is its result;
 *   - each outcome's ACTIVE terms and skill_up bitwise equal to the state's (the trial moves
 *     only the power or the yellow, so only the score constant): the walk's live masks, cover
 *     ranges and stacked rates are the state's. Each note's factor `1 + combined(live)` is
 *     cached once per state and the walk replays `ceil(constant * weight * factor)` in the
 *     walk's own order, the same doubles in the same operations;
 *   - with `bound`, under the same terms and a constant not above the state's: every note's
 *     value is non-decreasing in the constant when every weight and factor is non-negative
 *     (and the fever bonus too, with a non-negative coefficient and scale), so every order's
 *     total, and their maximum, is not above the state's. A state total not above `floor` then
 *     proves the trial not above it.
 * A coupled chart (`walk_general_impl`) or one the prep sends to Python is walked in full. */

typedef struct {
    int valid;      /* built for the state's terms */
    int usable;     /* separable and prepared: the replay applies */
    int monotone;   /* every weight and factor non-negative, the fever's coefficients too */
    double *g;      /* each note's 1 + combined(fixed live mask) */
    int32_t nreg, reg_owner[SLOTS * SLOTS], reg_slot[SLOTS * SLOTS], reg_start[SLOTS * SLOTS + 1];
    int32_t *idx;   /* each region's notes with a slot term live, ascending */
    double *ge;     /* their 1 + combined(fixed | slot terms) */
    int32_t room;
    /* the state's terms and each distinct live mask the walk reads (`maskable`: at most
     * MASKS of them), each note's and each region note's: a trial that moves only skill_up
     * computes each mask's factor again and replays */
    Term terms[MAX_TERMS];
    int32_t np, maskable, nmask;
    uint64_t *masks;
    int32_t *note_m, *entry_m;
} TrialCache;

/* distinct live masks a cache indexes; the index table holds twice as many slots */
#define MASKS 4096
#define MASK_SLOTS (2 * MASKS)

struct HbTrial {
    HbTrialProgram p;
    int32_t nodes, tmpl, sockets, noutcomes, capacity;
    int32_t *occ, *tocc;
    uint8_t *bought, *tbought;
    double *mult, *tmult;
    /* the state's and the trial's: constant, skill_up, outcomes whose terms were computed,
     * per outcome td, rq and total, the result */
    double constant, tconstant, skill, tskill;
    int32_t nterms, tnterms;
    double *td, *rq, *ttd, *trq, *totals, *ttotals;
    uint8_t *tsame;   /* per outcome: the trial's terms are the state's */
    HbChartResult result, tresult;
    int last;         /* 1: an exact trial waits for keep; 2: it is the state's own move */
    TrialCache *cache;
    HbActive *active;
    HbChartJob *jobs;
    Ctx *ctx;
    double *base;
    uint64_t *extra, *bits;
    int64_t counts[5];
    /* each socket's nodes (CSR), the nodes a stat op reads, the sockets and nodes the trial
     * changes, a stamp per card for the duplicate check */
    int32_t *sock_start, *sock_nodes;
    uint8_t *stat_node;
    int32_t *touched_sockets, *touched_nodes, ntouched_sockets, ntouched_nodes;
    int32_t *stamp, stamp_gen;
    /* the state's and the trial's song power (ok: computed, status 0) */
    double power, tpower;
    int power_ok, tpower_ok;
    /* per outcome: the trial's ACTIVE terms are the state's (skill_up may differ) */
    uint8_t *tterms_eq;
    /* the mask index table, and a trial's factors per mask, per note and per region note */
    uint64_t *mkeys;
    int32_t *mvals;
    double *gm, *tg, *tge;
    int32_t tge_room;
    int trust;
    HbTrialMemo *memo;
};

/* What a walk is worth per unit of score constant, by its ACTIVE terms and skill_up: two
 * independent hashes of them, and the total the walk gave over its constant. Filled until it is
 * half full, then read only. */
#define MEMO_SLOTS (1u << 15)
#define MEMO_MARGIN 3e-4 /* each note rounds up: about one part in ten thousand of a total */
struct HbTrialMemo { uint64_t key[MEMO_SLOTS], check[MEMO_SLOTS]; double worth[MEMO_SLOTS]; uint32_t used; };

HbTrialMemo *hb_trial_memo_new(void) { return calloc(1, sizeof(HbTrialMemo)); }
void hb_trial_memo_free(HbTrialMemo *m) { free(m); }

static void memo_mix(const double *v, size_t n, uint64_t *a, uint64_t *b) {
    for (size_t i = 0; i < n; i++) {
        uint64_t x;
        memcpy(&x, v + i, 8);
        *a = (*a ^ x) * 0x9E3779B97F4A7C15ull; *a ^= *a >> 29;
        *b = (*b + x) * 0xC2B2AE3D27D4EB4Full; *b ^= *b >> 31;
    }
}

/* The slot of (a, b): its own, or the free one where it would go. */
static uint32_t memo_slot(const HbTrialMemo *m, uint64_t a, uint64_t b) {
    uint32_t k = (uint32_t)(a >> 40) & (MEMO_SLOTS - 1);
    while (m->worth[k] != 0.0 && (m->key[k] != a || m->check[k] != b)) k = (k + 1) & (MEMO_SLOTS - 1);
    return k;
}

#define TD_ROW (MAX_TERMS * CK_TD)
#define RQ_ROW (MAX_TERMS * SLOTS)

static void trial_free(HbTrial *h) {
    if (!h) return;
    if (h->cache)
        for (int o = 0; o < h->noutcomes; o++) {
            free(h->cache[o].g);
            free(h->cache[o].idx);
            free(h->cache[o].ge);
            free(h->cache[o].masks);
            free(h->cache[o].note_m);
            free(h->cache[o].entry_m);
        }
    void *blocks[] = {h->sock_start, h->sock_nodes, h->stat_node, h->touched_sockets, h->touched_nodes,
                      h->stamp, h->occ, h->tocc, h->bought, h->tbought, h->mult, h->tmult, h->td, h->rq,
                      h->ttd, h->trq, h->totals, h->ttotals, h->tsame, h->cache, h->active,
                      h->jobs, h->ctx, h->base, h->extra, h->bits, h->tterms_eq, h->mkeys, h->mvals,
                      h->gm, h->tg, h->tge};
    for (size_t i = 0; i < sizeof blocks / sizeof *blocks; i++) free(blocks[i]);
    free(h);
}

/* The node multipliers of cards `occ` and nodes `bought` (`hb_place`, zero where not bought). */
static int trial_multipliers(const HbTrial *h, const int32_t *occ, const uint8_t *bought, double *mult) {
    const HbLayout *layout = h->p.layout;
    for (int s = 0; s < h->sockets; s++) {
        int card = occ[s];
        if (card < -1 || card >= layout->cards) return -1;
        if (card < 0) continue;
        for (int prev = 0; prev < s; prev++) if (occ[prev] == card) return -1;
    }
    for (int n = 0; n < h->tmpl; n++) {
        if (!bought[n]) { mult[n] = 0.0; continue; }
        int64_t permil = 0;
        for (int i = layout->offsets[n]; i < layout->offsets[n + 1]; i++) {
            HbReach hit = layout->reach[i];
            int card = occ[hit.socket];
            if (card >= 0 && layout->shape[card] == hit.shape) permil += layout->permil[card];
        }
        mult[n] = (1000 + permil) / 1000.0;
    }
    if (h->p.passive) mult[h->tmpl] = 1.0;
    return 0;
}

/* `BoardProgram.move`'s fold: Python's `total += values[i] * value` from 0.0. */
static double trial_fold(const HbEffect *e, int n, const double *mult) {
    double total = 0.0;
    for (int i = 0; i < n; i++) total += mult[e[i].node] * e[i].value;
    return total;
}

/* The index of live mask `live` in cache `c`'s masks, added when new; -1 past MASKS. */
static int32_t trial_mask(HbTrial *h, TrialCache *c, uint64_t live) {
    uint32_t k = (uint32_t)((live * 0x9E3779B97F4A7C15ull) >> 51) & (MASK_SLOTS - 1);
    while (h->mvals[k] >= 0) {
        if (h->mkeys[k] == live) return h->mvals[k];
        k = (k + 1) & (MASK_SLOTS - 1);
    }
    if (c->nmask >= MASKS) return -1;
    h->mkeys[k] = live;
    h->mvals[k] = c->nmask;
    c->masks[c->nmask] = live;
    return c->nmask++;
}

/* Builds outcome `o`'s cache for the state's terms. */
static int trial_cache(HbTrial *h, int o) {
    TrialCache *c = &h->cache[o];
    HbChartJob j = h->jobs[o];
    j.skill_up = h->skill;
    const double *td = h->p.move.nactive ? h->td + (size_t)o * TD_ROW : j.td;
    const double *rq = h->p.move.nactive ? h->rq + (size_t)o * RQ_ROW : j.rq;
    c->valid = 1;
    c->usable = 0;
    ChartPrep prep;
    if (chart_prep(j.nt, j.ti, td, rq, j.nh, j.hi, j.hd, j.notes, j.times, j.cues, j.seconds, h->bits, &prep)
        || prep.coupled)
        return 0;
    if (!c->g && !(c->g = malloc((size_t)h->capacity * sizeof(double)))) return -2;
    if (!c->note_m && !(c->note_m = malloc((size_t)h->capacity * sizeof(int32_t)))) return -2;
    if (!c->masks && !(c->masks = malloc(MASKS * sizeof(uint64_t)))) return -2;
    memcpy(c->terms, prep.terms, (size_t)prep.np * sizeof(Term));
    c->np = prep.np;
    c->nmask = 0;
    c->maskable = 1;
    for (int k = 0; k < MASK_SLOTS; k++) h->mvals[k] = -1;
    Ctx *ctx = h->ctx;
    ctx->terms = prep.terms; ctx->nterms = prep.np;
    ctx->score_rates = j.rates; ctx->nrates = j.nrates;
    ctx->skill_effect_up = j.skill_up;
    memset(ctx->full, 0, sizeof ctx->full);
    ctx->used = 0;
    int monotone = !(j.fever && (j.fever_coef < 0 || j.fever_scale < 0));
    const double *w = j.weights;
    for (int i = 0; i < j.notes; i++) {
        if (i && h->bits[i] == h->bits[i - 1]) { /* the note before's live set: its factor and index */
            c->g[i] = c->g[i - 1];
            if (!(w[i] >= 0)) monotone = 0;
            c->note_m[i] = c->note_m[i - 1];
            continue;
        }
        double g = 1.0 + combined(ctx, h->bits[i]);
        c->g[i] = g;
        if (!(w[i] >= 0 && g >= 0)) monotone = 0;
        int32_t m = c->maskable ? trial_mask(h, c, h->bits[i]) : -1;
        if (m < 0) c->maskable = 0;
        c->note_m[i] = m;
    }
    /* `walk_impl`'s regions, in its order */
    int n = 0;
    c->nreg = 0;
    for (int owner = 0; owner < SLOTS; owner++) {
        int has = 0;
        for (int k = 0; k < prep.nspecial; k++) if (prep.special_member[k] == owner) { has = 1; break; }
        if (!has) continue;
        for (int slot = 0; slot < SLOTS; slot++) {
            int lo_all = j.notes, hi_all = 0;
            for (int k = 0; k < prep.nspecial; k++) {
                if (prep.special_member[k] != owner) continue;
                int lo = prep.cover[(k * SLOTS + slot) * 2], hi = prep.cover[(k * SLOTS + slot) * 2 + 1];
                if (lo < hi) { if (lo < lo_all) lo_all = lo; if (hi > hi_all) hi_all = hi; }
            }
            if (lo_all >= hi_all) continue;
            memset(h->extra + lo_all, 0, (size_t)(hi_all - lo_all) * sizeof(uint64_t));
            for (int k = 0; k < prep.nspecial; k++) {
                if (prep.special_member[k] != owner) continue;
                int lo = prep.cover[(k * SLOTS + slot) * 2], hi = prep.cover[(k * SLOTS + slot) * 2 + 1];
                uint64_t mask = 1ull << prep.special_bit[k];
                for (int i = lo; i < hi; i++) h->extra[i] |= mask;
            }
            int r = c->nreg++;
            c->reg_owner[r] = owner;
            c->reg_slot[r] = slot;
            c->reg_start[r] = n;
            for (int i = lo_all; i < hi_all; i++) {
                if (!h->extra[i]) continue;
                if (n == c->room) {
                    int32_t room = c->room ? 2 * c->room : (h->capacity > 64 ? h->capacity : 64);
                    int32_t *idx = realloc(c->idx, (size_t)room * sizeof(int32_t));
                    if (!idx) return -2;
                    c->idx = idx;
                    double *ge = realloc(c->ge, (size_t)room * sizeof(double));
                    if (!ge) return -2;
                    c->ge = ge;
                    int32_t *em = realloc(c->entry_m, (size_t)room * sizeof(int32_t));
                    if (!em) return -2;
                    c->entry_m = em;
                    c->room = room;
                }
                if (i > lo_all && h->extra[i - 1] == h->extra[i] && h->bits[i - 1] == h->bits[i]) {
                    c->idx[n] = i;
                    c->ge[n] = c->ge[n - 1];
                    c->entry_m[n] = c->entry_m[n - 1];
                    n++;
                    continue;
                }
                double g = 1.0 + combined(ctx, h->bits[i] | h->extra[i]);
                c->idx[n] = i;
                c->ge[n] = g;
                if (!(g >= 0)) monotone = 0;
                int32_t m = c->maskable ? trial_mask(h, c, h->bits[i] | h->extra[i]) : -1;
                if (m < 0) c->maskable = 0;
                c->entry_m[n] = m;
                n++;
            }
        }
    }
    c->reg_start[c->nreg] = n;
    c->usable = 1;
    c->monotone = monotone;
    return 0;
}

/* `walk_impl` at `constant` from the cached factors: the same values in the same order. */
static double trial_replay(const TrialCache *c, const double *g, const double *ge, const HbChartJob *j,
                           double constant, double *base, int32_t *best_perm) {
    const double *w = j->weights;
    const uint8_t *fever = j->fever;
    double fever_coef = j->fever_coef, fever_scale = j->fever_scale;
    double fixed_total = 0.0, fixed_bonus = 0.0;
    fixed_total = ceil_factors(w, g, j->notes, constant, base);
    if (fever) for (int i = 0; i < j->notes; i++) {
        int from = i;
        while (i < j->notes && fever[i]) i++;
        if (i > from) fixed_bonus += ceil_run_total(base + from, 1.0, i - from, fever_coef);
    }
    double delta[SLOTS][SLOTS], delta_bonus[SLOTS][SLOTS];
    memset(delta, 0, sizeof delta);
    memset(delta_bonus, 0, sizeof delta_bonus);
    for (int r = 0; r < c->nreg; r++) {
        double change = 0.0, bonus_change = 0.0;
        for (int k = c->reg_start[r]; k < c->reg_start[r + 1];) {
            /* up to 64 notes in a row, all inside the fever section or all outside it */
            int i = c->idx[k], n = 1, paid = fever && fever[i];
            int most = c->reg_start[r + 1] - k < 64 ? c->reg_start[r + 1] - k : 64;
            while (n < most && c->idx[k + n] == i + n && (!fever || !fever[i + n] == !paid)) n++;
            double fresh[64];
            change += ceil_factors(w + i, ge + k, n, constant, fresh) - run_total(base + i, n);
            if (paid) bonus_change += ceil_run_total(fresh, 1.0, n, fever_coef)
                                    - ceil_run_total(base + i, 1.0, n, fever_coef);
            k += n;
        }
        delta[c->reg_owner[r]][c->reg_slot[r]] = change;
        delta_bonus[c->reg_owner[r]][c->reg_slot[r]] = bonus_change;
    }
    const uint8_t *allowed = j->allowed;
    int p[SLOTS] = {0, 1, 2, 3, 4};
    double best = 0.0; int have = 0;
    for (int index = 0;; index++) {
        if (!allowed || allowed[index]) {
            double total = fixed_total;
            for (int slot = 0; slot < SLOTS; slot++) total += delta[p[slot]][slot];
            if (fever) {
                double bonus = fixed_bonus;
                for (int slot = 0; slot < SLOTS; slot++) bonus += delta_bonus[p[slot]][slot];
                total = total + fever_scale * bonus;
            }
            if (!have || total > best) { best = total; have = 1; for (int s = 0; s < SLOTS; s++) best_perm[s] = p[s]; }
        }
        int i = SLOTS - 2;
        while (i >= 0 && p[i] > p[i + 1]) i--;
        if (i < 0) break;
        int k = SLOTS - 1;
        while (p[k] < p[i]) k--;
        int t = p[i]; p[i] = p[k]; p[k] = t;
        for (int a = i + 1, b = SLOTS - 1; a < b; a++, b--) { t = p[a]; p[a] = p[b]; p[b] = t; }
    }
    return have ? best : NAN;
}

/* Node `n`'s multiplier under cards `occ` and nodes `bought` (`hb_place`'s, zero not bought). */
static double trial_node(const HbTrial *h, const int32_t *occ, const uint8_t *bought, int n) {
    if (!bought[n]) return 0.0;
    const HbLayout *layout = h->p.layout;
    int64_t permil = 0;
    for (int i = layout->offsets[n]; i < layout->offsets[n + 1]; i++) {
        HbReach hit = layout->reach[i];
        int card = occ[hit.socket];
        if (card >= 0 && layout->shape[card] == hit.shape) permil += layout->permil[card];
    }
    return (1000 + permil) / 1000.0;
}

/* The trial's multipliers from the state's: only the nodes a changed socket reaches and the
 * nodes changed are computed again, by the same steps (every other node's inputs are the
 * state's). *moved: a node's multiplier differs from the state's; *stat: one a stat op reads. */
static int trial_changed_multipliers(HbTrial *h, int *moved, int *stat) {
    int cards = h->p.layout->cards;
    if (++h->stamp_gen == INT32_MAX) {
        memset(h->stamp, 0, (size_t)(cards ? cards : 1) * sizeof(int32_t));
        h->stamp_gen = 1;
    }
    for (int s = 0; s < h->sockets; s++) {
        int card = h->tocc[s];
        if (card < -1 || card >= cards) return -1;
        if (card < 0) continue;
        if (h->stamp[card] == h->stamp_gen) return -1;
        h->stamp[card] = h->stamp_gen;
    }
    memcpy(h->tmult, h->mult, (size_t)h->nodes * sizeof(double));
    *moved = *stat = 0;
    for (int t = 0; t < h->ntouched_sockets + h->ntouched_nodes; t++) {
        const int32_t *list, *end;
        int32_t one;
        if (t < h->ntouched_sockets) {
            int s = h->touched_sockets[t];
            list = h->sock_nodes + h->sock_start[s];
            end = h->sock_nodes + h->sock_start[s + 1];
        } else {
            one = h->touched_nodes[t - h->ntouched_sockets];
            list = &one;
            end = list + 1;
        }
        for (; list < end; list++) {
            int n = *list;
            double v = trial_node(h, h->tocc, h->tbought, n);
            h->tmult[n] = v;
            if (v != h->mult[n]) {
                *moved = 1;
                if (h->stat_node[n]) *stat = 1;
            }
        }
    }
    return 0;
}

/* Scores the trial state (tocc, tbought) into the trial fields. 0 exact, 1 bounded, 2 the
 * state's own move, 3 measured (`bound` 2: the walk is the state's and only the score constant
 * moved; the total is the state's in proportion to it, no note scored), <0 error. */
static int trial_score(HbTrial *h, int bound, double floor) {
    HbChartResult *out = &h->tresult;
    *out = (HbChartResult){0};
    h->tnterms = 0;
    int moved = 1, stat = 1;
    h->tpower_ok = 0;
    if (h->last == -1) {
        if (trial_multipliers(h, h->tocc, h->tbought, h->tmult)) return -1;
    } else {
        if (trial_changed_multipliers(h, &moved, &stat)) return -1;
        if (!moved) {
            *out = h->result;
            h->counts[0]++;
            return 2;
        }
    }
    const HbTrialProgram *p = &h->p;
    for (int i = 0; i < p->nuncertain; i++)
        if (h->tmult[p->uncertain[i]]) { out->status = 1; h->counts[4]++; return 0; }
    double power;
    int said = 0;
    if (!stat && h->power_ok) power = h->power; /* no stat op reads a changed node */
    else said = hb_board_power(p->ops, p->nops, h->tmult, h->nodes, p->basis, &power);
    if (said < 0) return -1;
    if (said) { out->status = 1; h->counts[4]++; return 0; }
    h->tpower = power;
    h->tpower_ok = 1;
    double leader_rate = trial_fold(p->leader, p->nleader, h->tmult);
    double skill_up = trial_fold(p->skill, p->nskill0, h->tmult)
                      + trial_fold(p->skill + p->nskill0, p->nskill1, h->tmult);
    for (int a = 0; a < p->move.nactive; a++) {
        h->active[a] = p->move.active[a];
        h->active[a].team_rate += leader_rate;
    }
    for (int o = 0; o < h->noutcomes; o++) h->jobs[o].skill_up = skill_up;
    HbPower block = *p->move.power;
    block.power = power;
    HbMove m = p->move;
    m.multiplier = h->tmult;
    m.active = h->active;
    m.outcomes = h->jobs;
    m.power = &block;
    double yellow;
    said = move_yellow(&m, &yellow);
    if (said < 0) return -1;
    if (said) { out->status = 1; h->counts[4]++; return 0; }
    double constant;
    if (outcome_constant(&m, &h->jobs[0], yellow, &constant)) return -1;
    h->tconstant = constant;
    h->tskill = skill_up;
    /* every outcome's terms first: the bound needs them all */
    int stop = 0, n = 0;
    for (int o = 0; o < h->noutcomes && !stop; o++) {
        const HbChartJob *j = &h->jobs[o];
        int status = outcome_valid(j, h->capacity);
        if (!status) status = outcome_terms(&m, j, h->ttd + (size_t)o * TD_ROW, h->trq + (size_t)o * RQ_ROW);
        if (status < 0) return -1;
        if (status) { stop = status; break; }
        int eq = o < h->nterms;
        if (eq && m.nactive)
            eq = !memcmp(h->ttd + (size_t)o * TD_ROW, h->td + (size_t)o * TD_ROW, (size_t)j->nt * CK_TD * sizeof(double))
                 && !memcmp(h->trq + (size_t)o * RQ_ROW, h->rq + (size_t)o * RQ_ROW, (size_t)j->nt * j->nh * sizeof(double));
        h->tterms_eq[o] = (uint8_t)eq;
        h->tsame[o] = (uint8_t)(eq && skill_up == h->skill);
        n++;
    }
    h->tnterms = n;
    if (bound == 2 && !stop && !h->result.status && h->nterms == h->noutcomes && h->constant > 0) {
        int same = 1;
        for (int o = 0; o < h->noutcomes; o++) if (!h->tsame[o]) same = 0;
        if (same) { out->total = h->result.total * (constant / h->constant); h->counts[3]++; return 3; }
    }
    if (bound == 1 && !stop && !h->result.status && h->nterms == h->noutcomes && h->result.total <= floor &&
        h->result.total < 1e15 && constant <= h->constant) {
        int proven = 1;
        for (int o = 0; o < h->noutcomes && proven; o++) {
            if (!h->tsame[o]) { proven = 0; break; }
            if (h->trust) continue;
            if (!h->cache[o].valid) {
                int got = trial_cache(h, o);
                if (got) return got;
            }
            proven = h->cache[o].usable && h->cache[o].monotone;
        }
        if (proven) { h->counts[3]++; return 1; }
    }
    uint64_t ka = 0x243F6A8885A308D3ull, kb = 0x13198A2E03707344ull;
    int keyed = h->memo && !stop && constant > 0;
    if (keyed) {
        for (int o = 0; o < n; o++) {
            const HbChartJob *j = &h->jobs[o];
            memo_mix(h->ttd + (size_t)o * TD_ROW, (size_t)j->nt * CK_TD, &ka, &kb);
            memo_mix(h->trq + (size_t)o * RQ_ROW, (size_t)j->nt * j->nh, &ka, &kb);
        }
        memo_mix(&skill_up, 1, &ka, &kb);
        uint32_t k = memo_slot(h->memo, ka, kb);
        if (bound == 1 && h->memo->worth[k] != 0.0 && constant * h->memo->worth[k] < floor * (1.0 - MEMO_MARGIN)) {
            h->counts[3]++;
            return 1;
        }
    }
    int walked = 0;
    for (int o = 0; o < n; o++) {
        const HbChartJob *j = &h->jobs[o];
        HbChartResult got = {0};
        int status = 0;
        TrialCache *c = &h->cache[o];
        if (h->tterms_eq[o] && !c->valid) {
            int built = trial_cache(h, o);
            if (built) return built;
        }
        if (h->tsame[o] && c->usable) {
            got.total = trial_replay(c, c->g, c->ge, j, constant, h->base, got.order);
            if (got.total != got.total) status = 2;
        } else if (h->tterms_eq[o] && c->usable && c->maskable) {
            /* only skill_up moved: each live mask's factor as `combined` computes it on a miss,
             * then the replay */
            double buf[MAX_TERMS + 1];
            for (int i = 0; i < j->nrates; i++) buf[i] = j->rates[i];
            for (int d = 0; d < c->nmask; d++) {
                buf[j->nrates] = hd_pool(c->terms, c->np, c->masks[d], skill_up);
                h->gm[d] = 1.0 + py_sum(buf, j->nrates + 1);
            }
            int entries = c->reg_start[c->nreg];
            if (entries > h->tge_room) {
                double *grown = realloc(h->tge, (size_t)entries * sizeof(double));
                if (!grown) return -2;
                h->tge = grown;
                h->tge_room = entries;
            }
            for (int i = 0; i < j->notes; i++) h->tg[i] = h->gm[c->note_m[i]];
            for (int k = 0; k < entries; k++) h->tge[k] = h->gm[c->entry_m[k]];
            got.total = trial_replay(c, h->tg, h->tge, j, constant, h->base, got.order);
            if (got.total != got.total) status = 2;
        } else {
            walked = 1;
            status = hd_score_chart_fever(j->nt, j->ti, m.nactive ? h->ttd + (size_t)o * TD_ROW : j->td,
                m.nactive ? h->trq + (size_t)o * RQ_ROW : j->rq, j->nh, j->hi, j->hd, j->notes, j->times,
                j->weights, j->cues, j->seconds, constant, j->rates, j->nrates, j->skill_up, j->allowed,
                h->base, h->extra, h->bits, &got.total, got.order, j->fever, j->fever_scale, j->fever_coef);
        }
        if (status < 0) return -1;
        if (status) { out->status = status; h->tnterms = o; break; }
        h->ttotals[o] = got.total;
        if (!o || got.total > out->total || (got.total == out->total && earlier(got.order, out->order))) *out = got;
    }
    if (stop && !out->status) out->status = stop;
    if (keyed && !out->status && out->total > 0) {
        uint32_t k = memo_slot(h->memo, ka, kb);
        if (h->memo->worth[k] == 0.0 && h->memo->used < MEMO_SLOTS / 2) {
            h->memo->key[k] = ka; h->memo->check[k] = kb;
            h->memo->worth[k] = out->total / constant;
            h->memo->used++;
        }
    }
    h->counts[walked ? 2 : 1]++;
    return 0;
}

static void trial_commit(HbTrial *h, int same_move) {
    memcpy(h->occ, h->tocc, (size_t)h->sockets * sizeof(int32_t));
    memcpy(h->bought, h->tbought, (size_t)h->tmpl);
    if (same_move) return;
    memcpy(h->mult, h->tmult, (size_t)h->nodes * sizeof(double));
    h->result = h->tresult;
    for (int o = 0; o < h->noutcomes; o++)
        if (o >= h->tnterms || !h->tsame[o]) h->cache[o].valid = 0;
    h->constant = h->tconstant;
    h->power = h->tpower;
    h->power_ok = h->tpower_ok;
    h->skill = h->tskill;
    h->nterms = h->tnterms;
    double *t;
    t = h->td; h->td = h->ttd; h->ttd = t;
    t = h->rq; h->rq = h->trq; h->trq = t;
    t = h->totals; h->totals = h->ttotals; h->ttotals = t;
}

HbTrial *hb_trial_open(const HbTrialProgram *p, const int32_t *occupants, const uint8_t *bought,
                       HbChartResult *out, int32_t *error) {
    int32_t ignored;
    if (!error) error = &ignored;
    *error = -1;
    if (!p || !out || !p->layout || !p->basis || !p->move.power || p->move.noutcomes < 1 ||
        !p->move.outcomes || p->move.nodes < 0 || p->nops < 0 || (p->nops && !p->ops) ||
        p->nleader < 0 || (p->nleader && !p->leader) || p->nskill0 < 0 || p->nskill1 < 0 ||
        ((p->nskill0 || p->nskill1) && !p->skill) || p->nuncertain < 0 || (p->nuncertain && !p->uncertain) ||
        p->move.nactive < 0 || (p->move.nactive && !p->move.active) || p->move.singers < 0 ||
        (p->move.singers && !p->move.singer) || p->move.neffects < 0 || (p->move.neffects && !p->move.effects))
        return NULL;
    const HbLayout *layout = p->layout;
    int32_t tmpl = p->move.nodes - (p->passive ? 1 : 0); /* 0: a board with no node the score reads */
    if (tmpl < 0 || layout->nodes != tmpl || layout->sockets < 0 || layout->cards < 0 || !layout->offsets ||
        (layout->sockets && !occupants) || (layout->cards && (!layout->shape || !layout->permil)) ||
        (layout->edges && !layout->reach) || layout->offsets[0] != 0 || layout->offsets[tmpl] != layout->edges)
        return NULL;
    for (int n = 0; n < tmpl; n++) {
        int start = layout->offsets[n], end = layout->offsets[n + 1];
        if (end < start || end > layout->edges) return NULL;
        for (int i = start; i < end; i++)
            if (layout->reach[i].socket < 0 || layout->reach[i].socket >= layout->sockets) return NULL;
    }
    for (int i = 0; i < p->nleader; i++) if (p->leader[i].node < 0 || p->leader[i].node >= tmpl) return NULL;
    for (int i = 0; i < p->nskill0 + p->nskill1; i++) if (p->skill[i].node < 0 || p->skill[i].node >= tmpl) return NULL;
    for (int i = 0; i < p->nuncertain; i++) if (p->uncertain[i] < 0 || p->uncertain[i] >= tmpl) return NULL;
    int capacity = 1;
    for (int o = 0; o < p->move.noutcomes; o++) {
        const HbChartJob *j = p->move.outcomes + o;
        if (j->notes > capacity) capacity = j->notes;
        /* more terms or hosts than the walk holds: declined below, as the batch declines them */
        if (j->nt < 0 || j->nh < 0) return NULL;
    }
    *error = -2;
    HbTrial *h = calloc(1, sizeof *h);
    if (!h) return NULL;
    h->p = *p;
    h->nodes = p->move.nodes;
    h->tmpl = tmpl;
    h->sockets = layout->sockets;
    h->noutcomes = p->move.noutcomes;
    h->capacity = capacity;
    size_t no = (size_t)h->noutcomes, sk = (size_t)(h->sockets ? h->sockets : 1);
    h->occ = malloc(sk * sizeof(int32_t));
    h->tocc = malloc(sk * sizeof(int32_t));
    h->bought = malloc((size_t)tmpl + 1);
    h->tbought = malloc((size_t)tmpl + 1);
    /* one more than the nodes: an empty block may be NULL */
    h->mult = malloc(((size_t)h->nodes + 1) * sizeof(double));
    h->tmult = malloc(((size_t)h->nodes + 1) * sizeof(double));
    h->td = malloc(no * TD_ROW * sizeof(double));
    h->ttd = malloc(no * TD_ROW * sizeof(double));
    h->rq = malloc(no * RQ_ROW * sizeof(double));
    h->trq = malloc(no * RQ_ROW * sizeof(double));
    h->totals = malloc(no * sizeof(double));
    h->ttotals = malloc(no * sizeof(double));
    h->tsame = calloc(no, 1);
    h->cache = calloc(no, sizeof(TrialCache));
    h->active = malloc((size_t)(p->move.nactive ? p->move.nactive : 1) * sizeof(HbActive));
    h->jobs = malloc(no * sizeof(HbChartJob));
    h->ctx = malloc(sizeof(Ctx));
    h->base = malloc((size_t)capacity * sizeof(double));
    h->extra = malloc((size_t)capacity * sizeof(uint64_t));
    h->bits = malloc((size_t)capacity * sizeof(uint64_t));
    h->sock_start = calloc(sk + 1, sizeof(int32_t));
    h->sock_nodes = malloc((size_t)(layout->edges ? layout->edges : 1) * sizeof(int32_t));
    h->stat_node = calloc((size_t)h->nodes + 1, 1);
    h->touched_sockets = malloc(sk * sizeof(int32_t));
    h->touched_nodes = malloc(((size_t)tmpl + 1) * sizeof(int32_t));
    h->stamp = calloc((size_t)(layout->cards ? layout->cards : 1), sizeof(int32_t));
    h->tterms_eq = calloc(no, 1);
    h->mkeys = malloc(MASK_SLOTS * sizeof(uint64_t));
    h->mvals = malloc(MASK_SLOTS * sizeof(int32_t));
    h->gm = malloc(MASKS * sizeof(double));
    h->tg = malloc((size_t)capacity * sizeof(double));
    if (!h->occ || !h->tocc || !h->bought || !h->tbought || !h->mult || !h->tmult || !h->td || !h->ttd ||
        !h->rq || !h->trq || !h->totals || !h->ttotals || !h->tsame || !h->cache || !h->active || !h->jobs ||
        !h->ctx || !h->base || !h->extra || !h->bits || !h->sock_start || !h->sock_nodes || !h->stat_node ||
        !h->touched_sockets || !h->touched_nodes || !h->stamp || !h->tterms_eq || !h->mkeys || !h->mvals ||
        !h->gm || !h->tg) {
        trial_free(h);
        return NULL;
    }
    memcpy(h->jobs, p->move.outcomes, no * sizeof(HbChartJob));
    /* each socket's nodes, once each, ascending */
    for (int n = 0; n < tmpl; n++)
        for (int i = layout->offsets[n]; i < layout->offsets[n + 1]; i++) {
            int s = layout->reach[i].socket, seen = 0;
            for (int k = layout->offsets[n]; k < i; k++) if (layout->reach[k].socket == s) seen = 1;
            if (!seen) h->sock_start[s + 1]++;
        }
    for (int s = 0; s < h->sockets; s++) h->sock_start[s + 1] += h->sock_start[s];
    {
        int32_t *fill = h->touched_sockets; /* scratch: the next slot of each socket */
        for (int s = 0; s < h->sockets; s++) fill[s] = h->sock_start[s];
        for (int n = 0; n < tmpl; n++)
            for (int i = layout->offsets[n]; i < layout->offsets[n + 1]; i++) {
                int s = layout->reach[i].socket, seen = 0;
                for (int k = layout->offsets[n]; k < i; k++) if (layout->reach[k].socket == s) seen = 1;
                if (!seen) h->sock_nodes[fill[s]++] = n;
            }
    }
    for (int i = 0; i < p->nops; i++)
        if (p->ops[i].node >= 0 && p->ops[i].node < h->nodes) h->stat_node[p->ops[i].node] = 1;
    for (int s = 0; s < h->sockets; s++) h->tocc[s] = occupants[s];
    for (int n = 0; n < tmpl; n++) h->tbought[n] = bought ? (bought[n] != 0) : 1;
    h->last = -1; /* no state yet: no shortcut against it */
    int got = trial_score(h, 0, 0.0);
    if (got) {
        *error = got == -2 ? -2 : -1;
        trial_free(h);
        return NULL;
    }
    trial_commit(h, 0);
    h->last = 0;
    memset(h->counts, 0, sizeof h->counts);
    *out = h->result;
    *error = 0;
    return h;
}

int hb_trial_try(HbTrial *h, int32_t nsockets, const int32_t *socket, const int32_t *card,
                 int32_t nnodes, const int32_t *node, const uint8_t *bought,
                 int32_t bound, double floor, HbChartResult *out) {
    if (!h || !out || nsockets < 0 || nnodes < 0 || (nsockets && (!socket || !card)) ||
        (nnodes && (!node || !bought)))
        return -1;
    h->last = 0;
    memcpy(h->tocc, h->occ, (size_t)h->sockets * sizeof(int32_t));
    memcpy(h->tbought, h->bought, (size_t)h->tmpl);
    if (nsockets > h->sockets || nnodes > h->tmpl) return -1;
    for (int i = 0; i < nsockets; i++) {
        if (socket[i] < 0 || socket[i] >= h->sockets) return -1;
        h->tocc[socket[i]] = card[i];
        h->touched_sockets[i] = socket[i];
    }
    for (int i = 0; i < nnodes; i++) {
        if (node[i] < 0 || node[i] >= h->tmpl) return -1;
        h->tbought[node[i]] = bought[i] != 0;
        h->touched_nodes[i] = node[i];
    }
    h->ntouched_sockets = nsockets;
    h->ntouched_nodes = nnodes;
    int got = trial_score(h, bound, floor);
    if (got < 0) return got;
    if (got == 1) return 1;
    h->last = got == 3 ? 0 : got == 2 ? 2 : 1;
    *out = h->tresult;
    return 0;
}

void hb_trial_trust(HbTrial *h, int32_t on, HbTrialMemo *memo) {
    if (h) { h->trust = on != 0; h->memo = on ? memo : NULL; }
}

int hb_trial_measure(HbTrial *h, int32_t nsockets, const int32_t *socket, const int32_t *card,
                     int32_t nnodes, const int32_t *node, const uint8_t *bought, double *total) {
    HbChartResult got = {0};
    if (!total) return -1;
    int said = hb_trial_try(h, nsockets, socket, card, nnodes, node, bought, 2, 0.0, &got);
    if (h) h->last = 0; /* a measure is no trial to keep */
    if (said < 0) return said;
    if (got.status) return 1;
    *total = got.total;
    return 0;
}

int hb_trial_keep(HbTrial *h) {
    if (!h || !h->last) return -1;
    trial_commit(h, h->last == 2);
    h->last = 0;
    return 0;
}

void hb_trial_state(const HbTrial *h, int32_t *occupants, HbChartResult *out) {
    if (!h) return;
    if (occupants) memcpy(occupants, h->occ, (size_t)h->sockets * sizeof(int32_t));
    if (out) *out = h->result;
}

void hb_trial_counts(const HbTrial *h, int64_t *counts) {
    if (h && counts) memcpy(counts, h->counts, sizeof h->counts);
}

void hb_trial_close(HbTrial *h) { trial_free(h); }

/* `_with_card`: `card` into `socket`, taken from the socket that held it, which gets the card
 * `socket` had (or none). The trial's changes into sk/cd; `where` is not touched. */
static int deal_move(const HbTrial *h, const int32_t *where, int socket, int card, int32_t *sk, int32_t *cd) {
    int holder = where[card], displaced = h->occ[socket], n = 0;
    sk[n] = socket; cd[n] = card; n++;
    if (holder >= 0 && holder != socket) { sk[n] = holder; cd[n] = displaced; n++; }
    return n;
}

/* `where` after a kept move of `deal_move`. */
static void deal_moved(int32_t *where, int socket, int card, int displaced) {
    int holder = where[card];
    where[card] = socket;
    if (displaced >= 0) where[displaced] = holder >= 0 && holder != socket ? holder : -1;
}

/* Keep failed strict improvements for one fixed deal. A socket's contribution
 * is its fifteen integer flat stat increments, plus the identity of the
 * socket and class for anything else. Never aggregate rates or split a
 * node covered by two sockets. A hash just picks a slot; compare every
 * component before reusing a rejection. */
#define DEAL_SLOTS 4096
typedef struct { int32_t flat[15], opaque; } DealEffect;
typedef struct { int32_t flat[15], other[3]; } DealKey;
typedef struct {
    uint32_t version;
    DealKey key;
} DealMiss;
typedef struct {
    const HbDeal *d;
    uint32_t version;
    int stride;
    DealMiss miss[DEAL_SLOTS];
    DealEffect effects[];
} DealFilter;

static DealFilter *deal_filter(const HbTrial *h, const HbDeal *d) {
    const HbTrialProgram *p = &h->p;
    const HbLayout *l = p->layout;
    const HbMove *m = &p->move;
    /* Optional bounded scratch. The limits also keep each signed sum
     * within 2000 * 1000000, including in the differences below. */
    if (!d->nrestore || d->nkinds > 256 || h->sockets > 512 || p->nops > 2000 ||
        h->nodes > 100000 || h->result.status) return NULL;
    int stride = d->nkinds + 1;
    for (int c = 0; c < l->cards; c++) {
        int k = d->card_kind[c], first = d->kind_start[k];
        if (first == d->kind_start[k + 1]) return NULL;
        int ref = d->kind_cards[first];
        if (l->shape[c] != l->shape[ref] || l->permil[c] != l->permil[ref] ||
            l->permil[c] < 0) return NULL;
    }
    int *op = malloc(((size_t)h->nodes + 1) * sizeof(int));
    DealFilter *f = calloc(1, sizeof(*f) + (size_t)h->sockets * stride * sizeof(DealEffect));
    if (!op || !f) { free(op); free(f); return NULL; }
    f->stride = stride;
    f->d = d;
    f->version = 1;
    /* -1 unused, -2 keep the original socket/class, otherwise a single
     * flat operation. A bought uncertain node has already declined. */
    for (int n = 0; n < h->nodes; n++) op[n] = -1;
    for (int i = 0; i < p->nops; i++) {
        HbStatOp t = p->ops[i];
        op[t.node] = op[t.node] == -1 && t.kind == 0 ? i : -2;
    }
    for (int i = 0; i < p->nskill0 + p->nskill1; i++) op[p->skill[i].node] = -2;
    if (!m->all_fire)
        for (int i = 0; i < p->nleader; i++) op[p->leader[i].node] = -2;
    for (int i = 0; i < m->singers; i++) {
        HbSpan a = m->singer[i];
        for (int j = 0; j < a.count; j++) op[m->effects[a.start + j].node] = -2;
    }
    for (int i = 0; i < m->nactive; i++) {
        HbSpan a = m->active[i].cd, b = m->active[i].prob;
        for (int j = 0; j < a.count; j++) op[m->effects[a.start + j].node] = -2;
        if (!m->all_fire)
            for (int j = 0; j < b.count; j++) op[m->effects[b.start + j].node] = -2;
    }
    for (int n = 0; n < h->tmpl; n++) {
        if (!h->bought[n] || op[n] == -1) continue;
        int lo = l->offsets[n], hi = l->offsets[n + 1];
        for (int i = lo + 1; i < hi; i++)
            if (l->reach[i].socket != l->reach[lo].socket) op[n] = -2;
        for (int i = lo; i < hi; i++) {
            HbReach hit = l->reach[i];
            for (int k = 0; k < d->nkinds; k++) {
                if (d->kind_start[k] == d->kind_start[k + 1]) continue;
                int c = d->kind_cards[d->kind_start[k]];
                if (l->shape[c] != hit.shape || !l->permil[c]) continue;
                int index = hit.socket * stride + k + 1;
                DealEffect *e = &f->effects[index];
                if (op[n] < 0) { e->opaque = index; continue; }
                HbStatOp t = p->ops[op[n]];
                double factor = (1000.0 + l->permil[c]) / 1000.0;
                double raised = ceil(t.value * factor);
                if (!(t.value >= 0 && t.value == floor(t.value) && raised <= 1000000)) {
                    free(op); free(f); return NULL;
                }
                for (int j = 0; j < 5; j++) if (t.member_mask & (1 << j))
                    for (int q = 0; q < 3; q++) if (t.stat_mask & (1 << q))
                        e->flat[3 * j + q] += (int32_t)(raised - t.value);
            }
        }
    }
    free(op);
    return f;
}

static int deal_seen(const HbTrial *h, DealFilter *f, int n, const int32_t *s, const int32_t *c) {
    DealKey key = {0};
    const int32_t *kind = f->d->card_kind;
    for (int i = 0; i < n; i++) {
        int base = s[i] * f->stride, old = h->occ[s[i]];
        const DealEffect *from = &f->effects[base + (old < 0 ? 0 : kind[old] + 1)];
        const DealEffect *to = &f->effects[base + (c[i] < 0 ? 0 : kind[c[i]] + 1)];
        if (from->opaque != to->opaque) key.other[i] = to->opaque ? to->opaque : -base - 1;
        for (int j = 0; j < 15; j++) key.flat[j] += to->flat[j] - from->flat[j];
    }
    uint32_t hash = 0;
    for (int i = 0; i < 15; i++) hash = hash * 16777619u + (uint32_t)key.flat[i];
    for (int i = 0; i < 3; i++) hash = hash * 16777619u + (uint32_t)key.other[i];
    DealMiss *slot = &f->miss[(hash ^ (hash >> 16)) & (DEAL_SLOTS - 1)];
    if (slot->version == f->version && !memcmp(&slot->key, &key, sizeof key)) return 1;
    /* A strict improvement invalidates this entry along with every other. */
    slot->version = f->version;
    slot->key = key;
    return 0;
}

/* Only a strictly better score can pay for a new move. A restoration, on the
 * other hand, also wins ties: each puts at least one more socket back. */
static int deal_try(HbTrial *h, HbDealResult *r, int32_t *where, int n,
                    const int32_t *s, const int32_t *c, int restore, DealFilter *f) {
    HbChartResult got;
    r->scored++;
    if (f && deal_seen(h, f, n, s, c)) { h->counts[3]++; return 0; }
    int said = hb_trial_try(h, n, s, c, 0, NULL, NULL, !restore, r->value, &got);
    if (said < 0) return -1;
    if (said || got.status || got.total < r->value || (!restore && got.total == r->value)) return 0;
    for (int i = 0; i < n; i++) if (h->occ[s[i]] >= 0) where[h->occ[s[i]]] = -1;
    if (hb_trial_keep(h)) return -1;
    for (int i = 0; i < n; i++) if (c[i] >= 0) where[c[i]] = s[i];
    r->value = got.total;
    if (f) f->version++;
    r->restored += restore;
    return 1;
}

/* Return one socket or two together, including originally empty ones. Apply
 * the second swap to the result of the first, touching each index only once. */
static int deal_return(HbTrial *h, const HbDeal *d, HbDealResult *r, int32_t *where, int a, int b) {
    int32_t s[4], c[4];
    int n = 0;
    for (int t = 0; t < (b < 0 ? 1 : 2); t++) {
        int i = t ? b : a, socket = d->restore[i], mine = d->restore_card[i];
        int j = 0;
        while (j < n && s[j] != socket) j++;
        if (j == n) { s[n] = socket; c[n++] = h->occ[socket]; }
        if (c[j] == mine) continue;
        int holder = mine < 0 ? -1 : where[mine];
        for (int k = 0; mine >= 0 && k < n; k++) if (c[k] == mine) holder = s[k];
        if (holder >= 0) {
            int k = 0;
            while (k < n && s[k] != holder) k++;
            if (k == n) {
                s[n] = holder;
                c[n++] = h->occ[holder];
            }
            if (c[k] == mine) c[k] = c[j];
        }
        c[j] = mine;
    }
    return deal_try(h, r, where, n, s, c, 1, NULL);
}

static int deal_finish(HbTrial *h, const HbDeal *d, HbDealResult *r, int32_t *where) {
    /* The account projection is legal only with distinct physical cards. */
    for (int i = 0; i < d->nrestore; i++) {
        int card = d->restore_card[i];
        if (card < 0) continue;
        for (int j = 0; j < i; j++) if (card == d->restore_card[j]) return -1;
    }
    for (;;) {
        int changed = 0;
        for (int i = 0; i < d->nrestore; i++) {
            if (h->occ[d->restore[i]] == d->restore_card[i]) continue;
            int took = deal_return(h, d, r, where, i, -1);
            if (took < 0) return -1;
            changed |= took;
        }
        if (changed) continue;
        int different = 0;
        for (int i = 0; i < d->nrestore; i++)
            different += h->occ[d->restore[i]] != d->restore_card[i];
        if (different > 1) {
            int took = deal_try(h, r, where, d->nrestore, d->restore, d->restore_card, 1, NULL);
            if (took) return took < 0 ? -1 : 0;
        }
        for (int i = 0; i < d->nrestore && !changed; i++) {
            if (h->occ[d->restore[i]] == d->restore_card[i]) continue;
            for (int j = i + 1; j < d->nrestore && !changed; j++) {
                if (h->occ[d->restore[j]] == d->restore_card[j]) continue;
                changed = deal_return(h, d, r, where, i, j);
                if (changed < 0) return -1;
            }
        }
        if (!changed) return 0;
    }
}

/* One card moves from a to b, b's old card leaves the board and a
 * takes a free card (or stays empty). The reserve is not a socket and
 * the ordinary three-cycles cannot visit it. */
static int deal_chain(HbTrial *h, const HbDeal *d, HbDealResult *r, int32_t *where, DealFilter *f) {
    int32_t s[2], c[2];
    for (int i = 0; i < d->nrestore; i++) {
        int a = s[0] = d->restore[i];
        for (int j = 0; j < d->nrestore; j++) {
            int b = s[1] = d->restore[j];
            if (a == b || (!d->is_team[a] && !d->is_team[b])) continue;
            int x = c[1] = h->occ[a], y = h->occ[b];
            if (x < 0 || (y >= 0 && d->card_kind[x] == d->card_kind[y])) continue;
            for (int k = -1; k < d->nkinds; k++) {
                c[0] = -1;
                if (k >= 0) {
                    if (d->card_kind[x] == k) continue;
                    for (int m = d->kind_start[k]; m < d->kind_start[k + 1]; m++) {
                        int fill = d->kind_cards[m];
                        if (where[fill] < 0) { c[0] = fill; break; }
                    }
                    if (c[0] < 0) continue;
                }
                int took = deal_try(h, r, where, 2, s, c, 0, f);
                if (took < 0) return -1;
                if (took) break;
            }
        }
    }
    return 0;
}

/* Start from the old walk's answer. Two identical cards can have very
 * different donors. Also try both directions of each three-socket cycle
 * involving at least two searched sockets. */
static int deal_extend(HbTrial *h, const HbDeal *d, HbDealResult *r, int32_t *where, DealFilter *f) {
    int32_t s[3], c[3];
    for (;;) {
        double before = r->value;
        /* Include the bench. If the seed already took a card of the right
         * class from the wrong donor, the improving swap is between donors. */
        for (int i = 0; i < d->nrestore; i++) {
            int a = d->restore[i];
            for (int k = 0; k < d->nkinds; k++) {
                int free_tried = 0;
                for (int m = d->kind_start[k]; m < d->kind_start[k + 1]; m++) {
                    if (h->occ[a] >= 0 && d->card_kind[h->occ[a]] == k) break;
                    int card = d->kind_cards[m];
                    if (where[card] < 0 && free_tried++) continue;
                    int n = deal_move(h, where, a, card, s, c);
                    if (deal_try(h, r, where, n, s, c, 0, f) < 0) return -1;
                }
            }
        }
        if (r->value > before) continue;
        for (int i = 0; i < d->nteam; i++) {
            s[0] = d->team[i];
            for (int j = i + 1; j < d->nteam; j++) {
                s[1] = d->team[j];
                for (int t = 0; t < d->nrestore; t++) {
                    s[2] = d->restore[t];
                    if (d->is_team[s[2]]) {
                        int earlier = 0;
                        for (int u = 0; u <= j; u++) if (s[2] == d->team[u]) earlier = 1;
                        if (earlier) continue;
                    }
                    int x = h->occ[s[0]], y = h->occ[s[1]], z = h->occ[s[2]];
                    int kx = x < 0 ? -1 : d->card_kind[x], ky = y < 0 ? -1 : d->card_kind[y];
                    int kz = z < 0 ? -1 : d->card_kind[z];
                    if (kx == ky || ky == kz || kx == kz) continue;
                    c[0] = y; c[1] = z; c[2] = x;
                    int took = deal_try(h, r, where, 3, s, c, 0, f);
                    if (took < 0) return -1;
                    if (took) continue;
                    c[0] = z; c[1] = x; c[2] = y;
                    if (deal_try(h, r, where, 3, s, c, 0, f) < 0) return -1;
                }
            }
        }
        if (deal_finish(h, d, r, where) < 0) return -1;
        /* Returns may change the state even at the same score. */
        if (f) f->version++;
        if (r->value > before) continue;
        /* Even with distinct cards these deals always fit the exact
         * completion. Keep the pre-chain incumbent for its tie break. */
        if (d->nrestore <= 6 && h->p.layout->cards <= 6) return 0;
        if (deal_chain(h, d, r, where, f) < 0) return -1;
        if (r->value == before) return 0;
    }
}

int hb_trial_deal(HbTrial *h, const HbDeal *d, HbDealResult *r) {
    if (h) h->last = 0; /* no trial made before the search waits for keep, whatever it answers */
    if (!h || !d || !r || d->nteam < 0 || d->nkinds < 0 || d->nrestore < 0 || d->passes < 0 ||
        (d->nteam && !d->team) || (h->sockets && !d->is_team) || !d->kind_start ||
        (d->nrestore && (!d->restore || !d->restore_card)))
        return -1;
    int sockets = h->sockets, cards = h->p.layout->cards;
    if (d->kind_start[0] != 0 || (cards && !d->card_kind)) return -1;
    for (int k = 0; k < d->nkinds; k++) {
        if (d->kind_start[k + 1] < d->kind_start[k]) return -1;
        for (int i = d->kind_start[k]; i < d->kind_start[k + 1]; i++)
            if (!d->kind_cards || d->kind_cards[i] < 0 || d->kind_cards[i] >= cards) return -1;
    }
    for (int c = 0; c < cards; c++) if (d->card_kind[c] < 0 || d->card_kind[c] >= d->nkinds) return -1;
    for (int t = 0; t < d->nteam; t++) if (d->team[t] < 0 || d->team[t] >= sockets) return -1;
    for (int i = 0; i < d->nrestore; i++)
        if (d->restore[i] < 0 || d->restore[i] >= sockets || d->restore_card[i] < -1 || d->restore_card[i] >= cards)
            return -1;
    int32_t *where = malloc((size_t)(cards ? cards : 1) * sizeof(int32_t));
    if (!where) return -2;
    for (int c = 0; c < cards; c++) where[c] = -1;
    for (int s = 0; s < sockets; s++) {
        if (h->occ[s] >= 0) where[h->occ[s]] = s;
    }
    r->scored = 1;
    r->restored = 0;
    r->start = r->value = 0.0;
    int status = 0;
    if (h->result.status) { status = 1; goto done; }
    double start = h->result.total, score = start;
    int32_t sk[2], cd[2];
    HbChartResult got;
    for (int pass = 0; pass < d->passes; pass++) {
        int moved = 0;
        for (int t = 0; t < d->nteam; t++) {
            int socket = d->team[t];
            for (int k = 0; k < d->nkinds; k++) {
                int here = h->occ[socket];
                if (here >= 0 && d->card_kind[here] == k) continue;
                const int32_t *pool = d->kind_cards + d->kind_start[k];
                int n = d->kind_start[k + 1] - d->kind_start[k], pick = -1;
                for (int i = 0; i < n && pick < 0; i++) if (where[pool[i]] < 0) pick = pool[i];
                for (int i = 0; i < n && pick < 0; i++) if (!d->is_team[where[pool[i]]]) pick = pool[i];
                for (int i = 0; i < n && pick < 0; i++) if (where[pool[i]] != socket) pick = pool[i];
                if (pick < 0) continue;
                int changes = deal_move(h, where, socket, pick, sk, cd);
                r->scored++;
                int said = hb_trial_try(h, changes, sk, cd, 0, NULL, NULL, 1, score, &got);
                if (said < 0) { status = -1; goto done; }
                if (said == 0 && !got.status && got.total > score) {
                    if (hb_trial_keep(h)) { status = -1; goto done; }
                    deal_moved(where, socket, pick, here);
                    score = got.total;
                    moved = 1;
                }
            }
        }
        if (!moved) break;
    }
    r->start = start;
    r->value = score;
    if (d->nrestore) {
        DealFilter *f = deal_filter(h, d);
        status = deal_extend(h, d, r, where, f);
        free(f);
    }
done:
    h->last = 0; /* the state is the answer: the search's last candidate is not for keep */
    free(where);
    return status;
}

int hb_trial_many(HbTrial *h, int32_t n, const int32_t *start, const int32_t *socket, const int32_t *card,
                  int32_t first, double floor, double *totals, int32_t *tried) {
    if (h) h->last = 0;
    if (!h || n < 0 || !tried || first < -1 || first > 1 || (n && (!start || start[0] != 0)) ||
        (first < 0 && n && !totals)) return -2;
    *tried = 0;
    for (int i = 0; i < n; i++) {
        if (start[i + 1] < start[i]) return -2;
        int count = start[i + 1] - start[i];
        if (count && (!socket || !card)) return -2;
        HbChartResult got;
        /* a move that must beat the floor may be proven not to by its bound; a tie needs the
         * exact total */
        int said = hb_trial_try(h, count, count ? socket + start[i] : NULL, count ? card + start[i] : NULL,
                                0, NULL, NULL, first == 0, floor, &got);
        if (said < 0) return -2;
        *tried = i + 1;
        if (first < 0) {
            totals[i] = said || got.status ? NAN : got.total;
            continue;
        }
        if (said || got.status || got.total < floor || (first == 0 && got.total == floor)) continue;
        if (hb_trial_keep(h)) return -2;
        return i;
    }
    h->last = 0;
    return -1;
}

/* Python's `min(cap, x)` */
static double pool_capped(double cap, double x) { return x < cap ? x : cap; }

/* What the pool's bonus terms supply on the nodes `bought` under `mult` (`supply`, one per term) and
 * the bonus they pay. `scratch`: as many as the terms, and as the nodes of any of them. */
static double pool_bonus(const HbPool *p, const uint8_t *bought, const double *mult, double *supply, double *scratch) {
    for (int t = 0; t < p->terms; t++) {
        int n = 0;
        for (int i = p->amount_at[t]; i < p->amount_at[t + 1]; i++)
            if (bought[p->amount_node[i]]) scratch[n++] = p->amount[i] * mult[p->amount_node[i]];
        supply[t] = py_sum(scratch, n);
    }
    for (int t = 0; t < p->terms; t++) scratch[t] = p->slope[t] * pool_capped(p->cap[t], supply[t]);
    return py_sum(scratch, p->terms);
}

static int pool_longest(const HbPool *p) {
    int longest = p->terms;
    for (int t = 0; t < p->terms; t++)
        if (p->amount_at[t + 1] - p->amount_at[t] > longest) longest = p->amount_at[t + 1] - p->amount_at[t];
    return longest;
}

int hb_pool_state(const HbPool *p, HbPoolPlan *plan) {
    if (hb_place(p->layout, plan->occupants, plan->multiplier)) return -1;
    double *scratch = malloc(((size_t)pool_longest(p) + 1) * sizeof(double));
    if (!scratch) return -2;
    plan->bonus = pool_bonus(p, plan->bought, plan->multiplier, plan->supply, scratch);
    free(scratch);
    return 0;
}

/* The bonus of the plan with `nnodes` nodes changed and its cards as they are: the terms of those
 * nodes move, in the order the changes reach them. */
static int pool_nodes_bonus(const HbPool *p, const HbPoolPlan *plan, int32_t nnodes, const int32_t *node,
                            const uint8_t *bought, double *out) {
    int most = 0;
    for (int i = 0; i < nnodes; i++) most += p->of_at[node[i] + 1] - p->of_at[node[i]];
    *out = plan->bonus;
    if (!most) return 0;
    if (most > p->terms) most = p->terms;
    double *moved = malloc((size_t)most * (sizeof(double) + sizeof(int32_t)));
    if (!moved) return -2;
    int32_t *term = (int32_t *)(moved + most);
    int n = 0;
    for (int i = 0; i < nnodes; i++) {
        if (bought[i] == plan->bought[node[i]]) continue;
        double sign = bought[i] ? 1.0 : -1.0;
        for (int k = p->of_at[node[i]]; k < p->of_at[node[i] + 1]; k++) {
            int at = 0;
            while (at < n && term[at] != p->of_term[k]) at++;
            if (at == n) {
                term[n] = p->of_term[k];
                moved[n++] = plan->supply[p->of_term[k]];
            }
            moved[at] += sign * p->of_amount[k] * plan->multiplier[node[i]];
        }
    }
    for (int i = 0; i < n; i++) {
        int t = term[i];
        *out += p->slope[t] * (pool_capped(p->cap[t], moved[i]) - pool_capped(p->cap[t], plan->supply[t]));
    }
    free(moved);
    return 0;
}

/* The bonus of the plan with cards moved, and nodes changed or not. */
static int pool_cards_bonus(const HbPool *p, const HbPoolPlan *plan, int32_t nsockets, const int32_t *socket,
                            const int32_t *card, int32_t nnodes, const int32_t *node, const uint8_t *bought, double *out) {
    const size_t nodes = (size_t)p->layout->nodes, sockets = (size_t)p->layout->sockets, terms = (size_t)p->terms;
    double *mult = malloc((nodes + terms + (size_t)pool_longest(p) + 1) * sizeof(double) + sockets * sizeof(int32_t) + nodes);
    if (!mult) return -2;
    double *supply = mult + nodes, *scratch = supply + terms;
    int32_t *occ = (int32_t *)(scratch + pool_longest(p) + 1);
    uint8_t *has = (uint8_t *)(occ + sockets);
    memcpy(occ, plan->occupants, sockets * sizeof(int32_t));
    memcpy(has, plan->bought, nodes);
    for (int i = 0; i < nsockets; i++) occ[socket[i]] = card[i];
    for (int i = 0; i < nnodes; i++) has[node[i]] = bought[i];
    int bad = hb_place(p->layout, occ, mult);
    if (!bad) *out = pool_bonus(p, has, mult, supply, scratch);
    free(mult);
    return bad ? -1 : 0;
}

int hb_pool_measure(const HbPool *p, const HbPoolPlan *plan, int32_t nsockets, const int32_t *socket,
                    const int32_t *card, int32_t nnodes, const int32_t *node, const uint8_t *bought,
                    double *total) {
    for (int i = 0; i < nsockets; i++) if (socket[i] < 0 || socket[i] >= p->layout->sockets) return -1;
    for (int i = 0; i < nnodes; i++) if (node[i] < 0 || node[i] >= p->layout->nodes) return -1;
    int32_t few[32], *mine = few;
    uint8_t few_bought[32], *mine_bought = few_bought;
    if (nnodes > 32) {
        mine = malloc((size_t)nnodes * (sizeof(int32_t) + 1));
        if (!mine) return -2;
        mine_bought = (uint8_t *)(mine + nnodes);
    }
    double sum = 0.0, bonus = 0.0;
    int status = 0;
    for (int c = 0; c < p->charts && !status; c++) {
        const int32_t *at = p->at[c];
        int n = 0;
        for (int i = 0; i < nnodes; i++) {
            int to = at ? at[node[i]] : node[i];
            if (to < 0) continue;
            mine[n] = to;
            mine_bought[n++] = bought[i];
        }
        double best = 0.0;
        for (int k = p->first[c]; k < p->first[c + 1]; k++) {
            double got = 0.0;
            int said = hb_trial_measure(plan->handles[k], nsockets, socket, card, n, mine, mine_bought, &got);
            if (said < 0) { status = said; break; }
            if (said) status = 1;
            else if (k == p->first[c] || got > best) best = got;
        }
        sum += p->share[c] * best;
    }
    if (mine != few) free(mine);
    if (status) return status;
    if (p->terms) {
        status = nsockets ? pool_cards_bonus(p, plan, nsockets, socket, card, nnodes, node, bought, &bonus)
                          : pool_nodes_bonus(p, plan, nnodes, node, bought, &bonus);
        if (status) return status;
        sum += bonus;
    }
    *total = sum;
    return 0;
}
#endif
