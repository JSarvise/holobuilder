/* Cooldown variants of one team on one chart, as an ESTIMATE for ordering them
 * (`hbuilder.domain.song.screen_song_cooldown_variants`).
 *
 * A variant gives each member's activation-frequency term (the board's cooldown
 * shortening); only the ACTIVE windows move with it. The caller describes the team once:
 * the terms no cooldown moves, each ACTIVE skill's lattice (interval, duration, base
 * reduction, its combo-gated override) and the SPECIAL activation-rate riders that ride
 * its checks. For each variant this file builds the term list exactly as
 * `song.member_terms_for` + `song._rider_terms` would (the same doubles in the same
 * order for the lattice, the note ranges and the combo split), then walks the chart by
 * RUNS of notes with a constant live set instead of note by note:
 *
 *   total = SUM_run c * W_run * (1 + R(mask_run)) + 0.5 * notes_run
 *         + max over the 120 slot orders of the slot-dependent terms' extra
 *
 * with W_run from a prefix sum of the note weights and R the exact pool (`hd_pool`,
 * notewalk.c). The per-note `ceil` is replaced by its mean (+0.5 a note), so a total is
 * within a few 1e-5 of `score_song_cooldown_variants`'s: an order, never a served number.
 * The slot orders: per-(member, slot) deltas of the slot-dependent terms (SPECIALs and
 * riders), plus a correction for each pair of (member, slot) choices whose note ranges
 * overlap (three-way overlaps are left out).
 *
 * ONE LAYOUT FOR EVERY VARIANT. A variant moves windows, never a term's values, so
 * `hd_cdvar` numbers the terms once for all of them (each ACTIVE part and each rider copy a
 * bit of its own, present or not in a given variant) and keeps ONE memo of the pool R(mask)
 * across the variants: a mask the screen met in one combination of counts is never computed
 * again in another. A variant's live terms keep their relative order, so every R is the
 * same double as in the per-variant layout (`hd_cdvar_each`, the reference it is held to,
 * bit for bit); when the shared layout needs more than MAX_TERMS bits it is that layout.
 *
 * Built with cbuild.py's flags like the other kernels. Returns NAN for a variant with
 * more than MAX_TERMS terms (the caller scores it exactly).
 */
#include <stdlib.h>
/* one memo for the variants of a call, emptied when half full (a cache: the values never
 * depend on it); 8192 slots keep a call's scratch under the size the allocator hands out
 * from its own pages */
#define MEMO_BITS 13
#include "notewalk.c"
#include "score_batch.h"

#define MAX_SEG 4096
#define MAX_RANGES 4096
#define MAX_WIN 512

typedef struct {
    int nseg;
    int32_t start[MAX_SEG + 1];
    uint64_t mask[MAX_SEG];
    double r[MAX_SEG]; /* R(mask) of each segment, for every delta */
} Segs;

#define MAX_NOTES 8192 /* a chart past this is declined (the caller scores it exactly) */

/* One call's scratch, allocated per call: the web server scores in threads with the GIL
 * released, so nothing here may be static. */
typedef struct {
    Ctx ctx;
    Segs sg;
    /* per note index: whether some window starts or ends there, and the bits it flips */
    uint8_t mark[MAX_NOTES + 1];
    uint64_t marks[MAX_NOTES / 64 + 1]; /* `mark` as bits (the fast walk) */
    uint64_t flip[MAX_NOTES + 1];
    int32_t rng[3 * MAX_RANGES];
    double win_start[MAX_WIN], win_end[MAX_WIN];
    int32_t slo[SLOTS][SLOTS][MAX_TERMS], shi[SLOTS][SLOTS][MAX_TERMS];
    uint64_t sbit[SLOTS][SLOTS][MAX_TERMS];
    int sn[SLOTS][SLOTS];
    double pairc[SLOTS][SLOTS][SLOTS][SLOTS];
} Work;

/* bisect_left over ascending doubles */
static int32_t lower_bound(const double *times, int n, double x) {
    int lo = 0, hi = n;
    while (lo < hi) {
        int mid = (lo + hi) >> 1;
        if (times[mid] < x) lo = mid + 1; else hi = mid;
    }
    return lo;
}

/* SUM over the pieces of the spans' union of c * W * (R(run | extra) - R(run)) */
static double extra_delta(Ctx *ctx, const Segs *sg, const double *prefix, double constant,
                          int nspan, const int32_t *lo, const int32_t *hi, const uint64_t *bits) {
    int32_t pts[4 * MAX_TERMS];
    int np = 0;
    for (int i = 0; i < nspan; i++) { pts[np++] = lo[i]; pts[np++] = hi[i]; }
    for (int i = 1; i < np; i++) { int32_t k = pts[i]; int j = i - 1; while (j >= 0 && pts[j] > k) { pts[j + 1] = pts[j]; j--; } pts[j + 1] = k; }
    double change = 0.0;
    int k = -1;
    for (int a = 0; a + 1 < np; a++) {
        int32_t u = pts[a], v = pts[a + 1];
        if (u >= v) continue;
        uint64_t extra = 0;
        for (int i = 0; i < nspan; i++) if (lo[i] <= u && v <= hi[i]) extra |= bits[i];
        if (!extra) continue;
        if (k < 0) {  /* the first piece: the last segment starting at or before u, by bisection */
            int l = 0, h = sg->nseg;
            while (l < h) { int m = (l + h) >> 1; if (sg->start[m] <= u) l = m + 1; else h = m; }
            k = l > 0 ? l - 1 : 0;
        }
        while (k + 1 < sg->nseg && sg->start[k + 1] <= u) k++;
        int32_t x = u;
        int kk = k;
        while (x < v && kk < sg->nseg) {
            int32_t y = sg->start[kk + 1] < v ? sg->start[kk + 1] : v;
            if (y > x) {
                double w = prefix[y] - prefix[x];
                change += constant * w * (combined(ctx, sg->mask[kk] | extra) - sg->r[kk]);
            }
            x = y;
            kk++;
        }
    }
    return change;
}

/* The first marked note index in [from, limit), else limit (`from` itself when from >= limit):
 * the scan `while (next < limit && !mark[next]) next++` on the bitmap of the marks. */
static int32_t next_mark(const uint64_t *marks, int32_t from, int32_t limit) {
    if (from >= limit) return from;
    int32_t w = from >> 6;
    uint64_t word = marks[w] & (~0ull << (from & 63));
    for (;;) {
        if (word) {
            int32_t i = (w << 6) + __builtin_ctzll(word);
            return i < limit ? i : limit;
        }
        w++;
        if ((w << 6) >= limit) return limit;
        word = marks[w];
    }
}

/* The walk of one variant's terms. `rng` = (bit, lo, hi) windows; slot-dependent terms
 * (`nslot`): bit, member, cover [SLOTS][2]. `fast` (hd_cdvar): the runs found on a bitmap of
 * the marks, and the 120 orders added up along the tree of their prefixes with the
 * corrections that are exactly zero left out (a zero added leaves a total as it is).
 * hd_cdvar_each walks every note and adds every order term by term: the reference the fast
 * walk is held to bit for bit (the same segments, the same sums in the same order). */
static double walk_runs(Work *wk, int note_count, const double *prefix, double constant,
                        double bias, uint64_t always_mask, int nrng, const int32_t *rng,
                        int nslot, const int32_t *slot_bit, const int32_t *slot_member,
                        const int32_t *slot_cover, const uint8_t *allowed, int fast) {
    Ctx *ctx = &wk->ctx;
    Segs *sg = &wk->sg;
    /* the runs: a segment boundary at every note index some window starts or ends at (also
     * where two flips cancel), the live set flipped there by those windows' bits */
    uint8_t *mark = wk->mark;
    uint64_t *marks = wk->marks;
    uint64_t *flip = wk->flip;
    if (fast) memset(marks, 0, (size_t)((note_count >> 6) + 1) * sizeof(uint64_t));
    else memset(mark, 0, (size_t)note_count + 1);
    for (int i = 0; i < nrng; i++) {
        int32_t lo = rng[3 * i + 1], hi = rng[3 * i + 2];
        if (lo < 0) lo = 0;
        if (hi > note_count) hi = note_count;
        if (lo >= hi) continue;
        uint64_t bit = 1ull << rng[3 * i];
        if (fast) {
            if (!((marks[lo >> 6] >> (lo & 63)) & 1)) { marks[lo >> 6] |= 1ull << (lo & 63); flip[lo] = 0; }
            flip[lo] ^= bit;
            if (!((marks[hi >> 6] >> (hi & 63)) & 1)) { marks[hi >> 6] |= 1ull << (hi & 63); flip[hi] = 0; }
            flip[hi] ^= bit;
            continue;
        }
        if (!mark[lo]) { mark[lo] = 1; flip[lo] = 0; }
        flip[lo] ^= bit;
        if (!mark[hi]) { mark[hi] = 1; flip[hi] = 0; }
        flip[hi] ^= bit;
    }
    uint64_t cur = always_mask;
    int ns = 0;
    int32_t at = 0;
    if (fast ? (int)(marks[0] & 1) : mark[0]) cur ^= flip[0];
    for (;;) {
        int32_t next;
        if (fast) next = next_mark(marks, at + 1, note_count);
        else {
            next = at + 1;
            while (next < note_count && !mark[next]) next++;
        }
        if (next > note_count) next = note_count;
        if (next > at && ns < MAX_SEG) { sg->start[ns] = at; sg->mask[ns] = cur; ns++; }
        if (next >= note_count) break;
        at = next;
        cur ^= flip[at];
    }
    sg->nseg = ns;
    sg->start[ns] = note_count;
    double fixed = 0.0;
    for (int s = 0; s < ns; s++) {
        int32_t a = sg->start[s], b = sg->start[s + 1];
        double r = sg->r[s] = combined(ctx, sg->mask[s]);
        fixed += constant * (prefix[b] - prefix[a]) * (1.0 + r) + bias * (double)(b - a);
    }
    /* per (owner, slot) spans, deltas, pair corrections */
    int32_t (*slo)[SLOTS][MAX_TERMS] = wk->slo, (*shi)[SLOTS][MAX_TERMS] = wk->shi;
    uint64_t (*sbit)[SLOTS][MAX_TERMS] = wk->sbit;
    int (*sn)[SLOTS] = wk->sn;
    double (*pairc)[SLOTS][SLOTS][SLOTS] = wk->pairc;
    double delta[SLOTS][SLOTS];
    memset(delta, 0, sizeof delta);
    memset(wk->sn, 0, sizeof wk->sn);
    memset(wk->pairc, 0, sizeof wk->pairc);
    for (int k = 0; k < nslot; k++) {
        int o = slot_member[k];
        if (o < 0 || o >= SLOTS) continue;
        for (int slot = 0; slot < SLOTS; slot++) {
            int32_t a = slot_cover[(k * SLOTS + slot) * 2], b = slot_cover[(k * SLOTS + slot) * 2 + 1];
            if (a < 0) a = 0;
            if (b > note_count) b = note_count;
            if (a < b) { int n = sn[o][slot]++; slo[o][slot][n] = a; shi[o][slot][n] = b; sbit[o][slot][n] = 1ull << slot_bit[k]; }
        }
    }
    for (int o = 0; o < SLOTS; o++)
        for (int slot = 0; slot < SLOTS; slot++)
            if (sn[o][slot]) delta[o][slot] = extra_delta(ctx, sg, prefix, constant, sn[o][slot], slo[o][slot], shi[o][slot], sbit[o][slot]);
    /* the fast walk: each (member, slot)'s spans' bounding range; two that do not meet cannot
     * overlap, so the span-by-span test is left out for them */
    int32_t bmin[SLOTS][SLOTS], bmax[SLOTS][SLOTS];
    if (fast)
        for (int o = 0; o < SLOTS; o++)
            for (int slot = 0; slot < SLOTS; slot++) {
                int32_t a = 0, z = 0;
                for (int i = 0; i < sn[o][slot]; i++) {
                    if (i == 0 || slo[o][slot][i] < a) a = slo[o][slot][i];
                    if (i == 0 || shi[o][slot][i] > z) z = shi[o][slot][i];
                }
                bmin[o][slot] = a; bmax[o][slot] = z;
            }
    int32_t lo[2 * MAX_TERMS], hi[2 * MAX_TERMS];
    uint64_t bits[2 * MAX_TERMS];
    for (int o1 = 0; o1 < SLOTS; o1++) for (int o2 = o1 + 1; o2 < SLOTS; o2++)
        for (int s1 = 0; s1 < SLOTS; s1++) for (int s2 = 0; s2 < SLOTS; s2++) {
            if (s1 == s2 || !sn[o1][s1] || !sn[o2][s2]) continue;
            if (fast && (bmin[o1][s1] >= bmax[o2][s2] || bmin[o2][s2] >= bmax[o1][s1])) continue;
            int ov = 0;
            for (int i = 0; i < sn[o1][s1] && !ov; i++)
                for (int j = 0; j < sn[o2][s2]; j++)
                    if (slo[o1][s1][i] < shi[o2][s2][j] && slo[o2][s2][j] < shi[o1][s1][i]) { ov = 1; break; }
            if (!ov) continue;
            int n = 0;
            for (int i = 0; i < sn[o1][s1]; i++) { lo[n] = slo[o1][s1][i]; hi[n] = shi[o1][s1][i]; bits[n] = sbit[o1][s1][i]; n++; }
            for (int j = 0; j < sn[o2][s2]; j++) { lo[n] = slo[o2][s2][j]; hi[n] = shi[o2][s2][j]; bits[n] = sbit[o2][s2][j]; n++; }
            double both = extra_delta(ctx, sg, prefix, constant, n, lo, hi, bits);
            double c = both - delta[o1][s1] - delta[o2][s2];
            pairc[o1][s1][o2][s2] = c;
            pairc[o2][s2][o1][s1] = c;
        }
    double best = 0.0; int have = 0;
    if (fast) {
        /* the slot pairs (s, t), in the reference's order, whose correction is not zero for
         * some two members: only those are added */
        int ps[SLOTS * (SLOTS - 1) / 2], pt[SLOTS * (SLOTS - 1) / 2], npair = 0;
        for (int s = 0; s < SLOTS; s++)
            for (int t = s + 1; t < SLOTS; t++) {
                int any = 0;
                for (int o1 = 0; o1 < SLOTS && !any; o1++)
                    for (int o2 = 0; o2 < SLOTS; o2++)
                        if (o1 != o2 && pairc[o1][s][o2][t] != 0.0) { any = 1; break; }
                if (any) { ps[npair] = s; pt[npair] = t; npair++; }
            }
        /* the orders in lexicographic order (`index`, as `allowed` numbers them), each total
         * fixed + delta[p0][0] + ... + delta[p4][4] grown from its prefix's */
        int index = 0;
        for (int a = 0; a < SLOTS; a++) {
            double t0 = fixed + delta[a][0];
            for (int b = 0; b < SLOTS; b++) {
                if (b == a) continue;
                double t1 = t0 + delta[b][1];
                for (int c = 0; c < SLOTS; c++) {
                    if (c == a || c == b) continue;
                    double t2 = t1 + delta[c][2];
                    for (int d = 0; d < SLOTS; d++) {
                        if (d == a || d == b || d == c) continue;
                        double t3 = t2 + delta[d][3];
                        int e = 10 - a - b - c - d;
                        if (!allowed || allowed[index]) {
                            double total = t3 + delta[e][4];
                            int p[SLOTS] = {a, b, c, d, e};
                            for (int k = 0; k < npair; k++) total += pairc[p[ps[k]]][ps[k]][p[pt[k]]][pt[k]];
                            if (!have || total > best) { best = total; have = 1; }
                        }
                        index++;
                    }
                }
            }
        }
        return have ? best : NAN;
    }
    int p[SLOTS] = {0, 1, 2, 3, 4};
    /* `allowed` (NULL: every order): one outcome of a recipients tie, as in notewalk.c */
    for (int index = 0;; index++) {
        if (!allowed || allowed[index]) {
            double total = fixed;
            for (int s = 0; s < SLOTS; s++) total += delta[p[s]][s];
            for (int s = 0; s < SLOTS; s++) for (int t = s + 1; t < SLOTS; t++) total += pairc[p[s]][s][p[t]][t];
            if (!have || total > best) { best = total; have = 1; }
        }
        int i = SLOTS - 2; while (i >= 0 && p[i] > p[i + 1]) i--; if (i < 0) break;
        int j = SLOTS - 1; while (p[j] < p[i]) j--;
        int t = p[i]; p[i] = p[j]; p[j] = t;
        for (int a = i + 1, b = SLOTS - 1; a < b; a++, b--) { t = p[a]; p[a] = p[b]; p[b] = t; }
    }
    return have ? best : NAN;
}

/* Field layouts of the flat arrays the binding (cdvar.py) packs:
 *   fixed   ints FI = 17: bucket, is_boost, owner, has_target, target_mask, live (0 always,
 *                         1 never, 2 slot-dependent), member, cover[10]
 *           dbls 2: magnitude, occupancy
 *   active  ints AI = 10: bucket, is_boost, owner, has_target, target_mask, member, combo
 *                         (0 none, 1 >=, 2 <=), count, rider_first, rider_count
 *           dbls AD = 7: occupancy, interval, duration, red_base, mag_single, mag_hit, mag_miss
 *   riders  ints: host index; dbls: q
 *   hosts   ints HI = 6: member, present[5]; dbls 10: span[5][2]
 *   order   ints pairs (kind 0 fixed / 1 active, index); then `ncostume` fixed indices
 *   cd      dbls [nvar][SLOTS]: each member's cooldown shortening in that variant
 */
#define FI 17
#define AI 10
#define AD 8
#define HI 6

/* The per-variant layout: each variant's terms numbered as `song.member_terms_for` +
 * `song._rider_terms` emit them, the memo emptied between variants. The reference
 * `hd_cdvar` is held to, and its layout when the shared one does not fit. */
double hd_cdvar_each(int note_count, const double *times, const double *prefix, double song_seconds,
                     double constant, double bias, const double *score_rates, int nrates, double skill_effect_up,
                     int nfixed, const int32_t *fixed_i, const double *fixed_d,
                     int nactive, const int32_t *active_i, const double *active_d,
                     const int32_t *rider_host, const double *rider_q,
                     int nhost, const int32_t *host_i, const double *host_d,
                     int norder, const int32_t *order, int ncostume, const int32_t *costume,
                     int nvar, const double *cd, double *out, const uint8_t *allowed) {
    if (note_count > MAX_NOTES) { for (int v = 0; v < nvar; v++) out[v] = NAN; return 1.0; }
    Work *wk = (Work *)malloc(sizeof(Work));
    if (wk == NULL) { for (int v = 0; v < nvar; v++) out[v] = NAN; return 1.0; }
    int32_t *rng = wk->rng;
    double *win_start = wk->win_start, *win_end = wk->win_end;
    Term terms[MAX_TERMS];
    int32_t slot_bit[MAX_TERMS], slot_member[MAX_TERMS], slot_cover[MAX_TERMS * SLOTS * 2];
    /* each emitted ACTIVE part: its term index, recipe, windows [first, first + n) */
    int32_t part_term[MAX_TERMS], part_recipe[MAX_TERMS], part_first[MAX_TERMS], part_n[MAX_TERMS];
    Ctx *ctxp = &wk->ctx;
    int ok_all = 1;
    for (int v = 0; v < nvar; v++) {
        int nt = 0, nr = 0, nslot = 0, nparts = 0, nwin = 0, overflow = 0;
        uint64_t always_mask = 0;
#define ADD_TERM(bucket_, boost_, owner_, has_t_, mask_, mag_, occ_, boost_rate_) \
        do { if (nt >= MAX_TERMS) { overflow = 1; break; } \
             terms[nt].bucket = (bucket_); terms[nt].is_boost = (boost_); terms[nt].owner = (owner_); \
             terms[nt].has_target = (has_t_); terms[nt].target_mask = (uint32_t)(mask_); terms[nt].rider = 0; \
             terms[nt].magnitude = (mag_); terms[nt].occupancy = (occ_); terms[nt].active_boost = (boost_rate_); nt++; } while (0)
        for (int o = 0; o < norder && !overflow; o++) {
            int kind = order[2 * o], idx = order[2 * o + 1];
            if (kind == 0) {
                const int32_t *fi = fixed_i + FI * idx;
                const double *fd = fixed_d + 2 * idx;
                if (fi[5] == 1) continue;
                ADD_TERM(fi[0], fi[1], fi[2], fi[3], fi[4], fd[0], fd[1], 0.0);
                if (overflow) break;
                if (fi[5] == 0) always_mask |= 1ull << (nt - 1);
                else {
                    slot_bit[nslot] = nt - 1; slot_member[nslot] = fi[6];
                    for (int q = 0; q < 2 * SLOTS; q++) slot_cover[nslot * 2 * SLOTS + q] = fi[7 + q];
                    nslot++;
                }
                continue;
            }
            const int32_t *ai = active_i + AI * idx;
            const double *ad = active_d + AD * idx;
            int member = ai[5];
            double reduction = ad[3] + cd[v * SLOTS + member];
            double interval = ad[1] / (1.0 + reduction);
            double duration = ad[2];
            int first = nwin;
            for (int k = 1; ; k++) {
                double start = k * interval;
                if (!(start <= song_seconds)) break;
                if (nwin >= MAX_WIN) { overflow = 1; break; }
                win_start[nwin] = start; win_end[nwin] = start + duration; nwin++;
            }
            if (overflow) break;
            int count = nwin - first;
            if (count == 0) continue;
            /* the combo split: the override on the checks the chart's combo has reached */
            int split = ai[6] != 0;
            for (int part = 0; part < (split ? 2 : 1) && !overflow; part++) {
                double mag = split ? (part == 0 ? ad[5] : ad[6]) : ad[4];
                int pfirst = nwin, pn = 0;
                if (split) {
                    for (int w = first; w < first + count; w++) {
                        int32_t combo = lower_bound(times, note_count, win_start[w]);
                        int reached = ai[6] == 2 ? combo <= ai[7] : combo >= ai[7];
                        if (reached == (part == 0)) {
                            if (nwin >= MAX_WIN) { overflow = 1; break; }
                            win_start[nwin] = win_start[w]; win_end[nwin] = win_end[w]; nwin++; pn++;
                        }
                    }
                    if (overflow || pn == 0) continue;
                } else {
                    pfirst = first; pn = count;
                }
                ADD_TERM(ai[0], ai[1], ai[2], ai[3], ai[4], mag, ad[0], ad[7]);
                if (overflow) break;
                int bit = nt - 1;
                for (int w = pfirst; w < pfirst + pn; w++) {
                    if (nr >= MAX_RANGES) { overflow = 1; break; }
                    rng[3 * nr] = bit;
                    rng[3 * nr + 1] = lower_bound(times, note_count, win_start[w]);
                    rng[3 * nr + 2] = lower_bound(times, note_count, win_end[w]);
                    nr++;
                }
                part_term[nparts] = bit; part_recipe[nparts] = idx;
                part_first[nparts] = pfirst; part_n[nparts] = pn; nparts++;
            }
        }
        /* the riders: per host, per ACTIVE part (in order), one term per k-th covered window */
        for (int h = 0; h < nhost && !overflow; h++) {
            const int32_t *hi_ = host_i + HI * h;
            const double *hd_ = host_d + 2 * SLOTS * h;
            for (int pp = 0; pp < nparts && !overflow; pp++) {
                const int32_t *ai = active_i + AI * part_recipe[pp];
                double q = -1.0;
                for (int r = 0; r < ai[9]; r++)
                    if (rider_host[ai[8] + r] == h) { q = rider_q[ai[8] + r]; break; }
                if (q < 0.0) continue;
                int per_slot_n[SLOTS];
                int per_slot_w[SLOTS][MAX_WIN > 64 ? 64 : MAX_WIN];
                int kmax = 0;
                for (int s = 0; s < SLOTS; s++) {
                    per_slot_n[s] = 0;
                    if (!hi_[1 + s]) continue;
                    double lo = hd_[2 * s], hi = hd_[2 * s + 1];
                    for (int w = part_first[pp]; w < part_first[pp] + part_n[pp]; w++)
                        if (lo <= win_start[w] && win_start[w] < hi && per_slot_n[s] < 64)
                            per_slot_w[s][per_slot_n[s]++] = w;
                    if (per_slot_n[s] > kmax) kmax = per_slot_n[s];
                }
                const Term *t = &terms[part_term[pp]];
                for (int k = 0; k < kmax && !overflow; k++) {
                    ADD_TERM(t->bucket, t->is_boost, t->owner, t->has_target, t->target_mask, t->magnitude, q, t->active_boost);
                    if (overflow) break;
                    slot_bit[nslot] = nt - 1; slot_member[nslot] = hi_[0];
                    for (int s = 0; s < SLOTS; s++) {
                        int32_t a = 0, b = 0;
                        if (k < per_slot_n[s]) {
                            int w = per_slot_w[s][k];
                            a = lower_bound(times, note_count, win_start[w]);
                            b = lower_bound(times, note_count, win_end[w]);
                        }
                        slot_cover[(nslot * SLOTS + s) * 2] = a;
                        slot_cover[(nslot * SLOTS + s) * 2 + 1] = b;
                    }
                    nslot++;
                }
            }
        }
        for (int c = 0; c < ncostume && !overflow; c++) {
            const int32_t *fi = fixed_i + FI * costume[c];
            const double *fd = fixed_d + 2 * costume[c];
            if (fi[5] == 1) continue;
            ADD_TERM(fi[0], fi[1], fi[2], fi[3], fi[4], fd[0], fd[1], 0.0);
            if (overflow) break;
            if (fi[5] == 0) always_mask |= 1ull << (nt - 1);
            else {
                slot_bit[nslot] = nt - 1; slot_member[nslot] = fi[6];
                for (int q = 0; q < 2 * SLOTS; q++) slot_cover[nslot * 2 * SLOTS + q] = fi[7 + q];
                nslot++;
            }
        }
#undef ADD_TERM
        if (overflow) { out[v] = NAN; ok_all = 0; continue; }
        ctxp->terms = terms; ctxp->nterms = nt;
        ctxp->score_rates = score_rates; ctxp->nrates = nrates;
        ctxp->skill_effect_up = skill_effect_up;
        memset(ctxp->full, 0, sizeof ctxp->full);
        ctxp->used = 0;
        out[v] = walk_runs(wk, note_count, prefix, constant, bias, always_mask, nr, rng,
                           nslot, slot_bit, slot_member, slot_cover, allowed, 0);
    }
    free(wk);
    return ok_all ? 0.0 : 1.0;
}

/* ------------------------------------------------------------------ one layout, one memo */

#define MAX_PARTS 128 /* ACTIVE parts of a team (a combo split makes two of one skill) */
#define MAX_HOSTS 32  /* SPECIAL activation-rate rider hosts */
#define RIDER_CAP 64  /* windows of one part a host's span counts, as in hd_cdvar_each */

/* What every variant of a call shares: the static ACTIVE parts, the rider rates, the
 * numbering and the terms. */
typedef struct {
    int nsp;
    int32_t sp_recipe[MAX_PARTS], sp_bit[MAX_PARTS];
    double sp_mag[MAX_PARTS];
    double q[MAX_HOSTS][MAX_PARTS];      /* rider rate of host h on part p, < 0: none */
    int32_t kmax[MAX_HOSTS][MAX_PARTS];  /* most rider copies any variant needs */
    int32_t base[MAX_HOSTS][MAX_PARTS];  /* first bit of those copies */
    Term terms[MAX_TERMS];
    uint64_t always;
    /* the slot-dependent fixed terms, before the riders (`order`) and after them (outfit) */
    int nfs, ncs;
    int32_t fs_bit[MAX_TERMS], fs_member[MAX_TERMS], fs_cover[MAX_TERMS * SLOTS * 2];
    int32_t cs_bit[MAX_TERMS], cs_member[MAX_TERMS], cs_cover[MAX_TERMS * SLOTS * 2];
} Layout;

/* Each ACTIVE recipe's windows move with its member's cooldown alone, so a call builds them
 * once per (recipe, cooldown) it meets: each part's windows (a combo split makes two parts) as
 * note ranges, and per rider host the copies and slot covers they give, as hd_cdvar_each builds
 * them for each variant (its lattice, its split, a host's span counting at most RIDER_CAP
 * windows). Past CD_HELD cooldowns of one recipe, the call goes to the per-variant layout. */
#define CD_HELD 64

typedef struct {
    double cd;       /* the member's cooldown shortening */
    int ok;          /* 0: the lattice alone passes MAX_WIN */
    int uses;        /* windows the variant walk takes for it: the lattice, then a split's copies */
    int pn[2];       /* per part: windows */
    int win[2];      /* per part: offset of their (lo, hi) note ranges in the arena */
    int riders[2];   /* per part: offset of [nhost] rider copies, then [nhost] cover offsets */
} CdEntry;

typedef struct {
    int nrec, nhost;
    int32_t rec_idx[MAX_PARTS], rec_first[MAX_PARTS], rec_member[MAX_PARTS], rec_split[MAX_PARTS];
    int held[MAX_PARTS], last[MAX_PARTS];
    CdEntry *entries; /* nrec * CD_HELD */
    int32_t *arena;
    size_t used, cap;
} CdCache;

/* n ints of the arena (an offset), -1 when it cannot grow */
static int arena_take(CdCache *cc, size_t n) {
    if (cc->used + n > cc->cap) {
        size_t cap = cc->cap ? cc->cap : 4096;
        while (cc->used + n > cap) cap *= 2;
        int32_t *grown = (int32_t *)realloc(cc->arena, cap * sizeof(int32_t));
        if (grown == NULL) return -1;
        cc->arena = grown;
        cc->cap = cap;
    }
    int at = (int)cc->used;
    cc->used += n;
    return at;
}

/* Recipe r's windows at cooldown shortening `cdv`. 0 when the arena cannot grow. */
static int cd_fill(CdCache *cc, const Layout *ly, CdEntry *e, int r, double cdv, int note_count,
                   const double *times, double song_seconds, const int32_t *active_i, const double *active_d,
                   const int32_t *host_i, const double *host_d) {
    const int32_t *ai = active_i + AI * cc->rec_idx[r];
    const double *ad = active_d + AD * cc->rec_idx[r];
    int split = cc->rec_split[r], nhost = cc->nhost;
    double reduction = ad[3] + cdv;
    double interval = ad[1] / (1.0 + reduction);
    double duration = ad[2];
    double ws[MAX_WIN], we[MAX_WIN];
    int count = 0;
    e->cd = cdv;
    e->ok = 1;
    for (int k = 1; ; k++) {
        double start = k * interval;
        if (!(start <= song_seconds)) break;
        if (count >= MAX_WIN) { e->ok = 0; break; }
        ws[count] = start; we[count] = start + duration; count++;
    }
    e->uses = split ? 2 * count : count;
    int sel[MAX_WIN];
    for (int part = 0; part < 2; part++) {
        e->pn[part] = 0; e->win[part] = 0;
        int at = arena_take(cc, (size_t)(2 * nhost));
        if (at < 0) return 0;
        e->riders[part] = at;
        for (int h = 0; h < 2 * nhost; h++) cc->arena[at + h] = 0;
        if ((part == 1 && !split) || !e->ok) continue;
        int n = 0;
        for (int w = 0; w < count; w++) {
            if (split) {
                int32_t combo = lower_bound(times, note_count, ws[w]);
                int reached = ai[6] == 2 ? combo <= ai[7] : combo >= ai[7];
                if (reached != (part == 0)) continue;
            }
            sel[n++] = w;
        }
        int rng = arena_take(cc, (size_t)(2 * n));
        if (rng < 0) return 0;
        for (int i = 0; i < n; i++) {
            cc->arena[rng + 2 * i] = lower_bound(times, note_count, ws[sel[i]]);
            cc->arena[rng + 2 * i + 1] = lower_bound(times, note_count, we[sel[i]]);
        }
        e->pn[part] = n;
        e->win[part] = rng;
        int p = cc->rec_first[r] + part;
        for (int h = 0; h < nhost; h++) {
            if (ly->q[h][p] < 0.0 || n == 0) continue;
            const int32_t *hi_ = host_i + HI * h;
            const double *hd_ = host_d + 2 * SLOTS * h;
            int nw[SLOTS], ww[SLOTS][RIDER_CAP], kmax = 0;
            for (int t = 0; t < SLOTS; t++) {
                nw[t] = 0;
                if (!hi_[1 + t]) continue;
                double lo = hd_[2 * t], hi = hd_[2 * t + 1];
                for (int i = 0; i < n; i++)
                    if (lo <= ws[sel[i]] && ws[sel[i]] < hi && nw[t] < RIDER_CAP) ww[t][nw[t]++] = sel[i];
                if (nw[t] > kmax) kmax = nw[t];
            }
            int cov = arena_take(cc, (size_t)(kmax * SLOTS * 2));
            if (cov < 0) return 0;
            for (int k = 0; k < kmax; k++)
                for (int t = 0; t < SLOTS; t++) {
                    int32_t a = 0, z = 0;
                    if (k < nw[t]) {
                        a = lower_bound(times, note_count, ws[ww[t][k]]);
                        z = lower_bound(times, note_count, we[ww[t][k]]);
                    }
                    cc->arena[cov + (k * SLOTS + t) * 2] = a;
                    cc->arena[cov + (k * SLOTS + t) * 2 + 1] = z;
                }
            cc->arena[e->riders[part] + h] = kmax;
            cc->arena[e->riders[part] + nhost + h] = cov;
        }
    }
    return 1;
}

/* Every recipe's entry at the variant's cooldowns `cdv` (`got`), built when first met; 0 when
 * one cannot be had. `*fits`: 0 when its windows pass MAX_WIN (a NAN variant in either layout). */
static int cd_variant(CdCache *cc, const Layout *ly, const double *cdv, CdEntry **got, int *fits, int note_count,
                      const double *times, double song_seconds, const int32_t *active_i, const double *active_d,
                      const int32_t *host_i, const double *host_d) {
    int uses = 0, ok = 1;
    for (int r = 0; r < cc->nrec; r++) {
        double c = cdv[cc->rec_member[r]];
        CdEntry *es = cc->entries + (size_t)r * CD_HELD;
        CdEntry *e = NULL;
        if (cc->held[r] && es[cc->last[r]].cd == c) e = &es[cc->last[r]];
        for (int i = 0; e == NULL && i < cc->held[r]; i++)
            if (es[i].cd == c) { e = &es[i]; cc->last[r] = i; }
        if (e == NULL) {
            if (cc->held[r] >= CD_HELD) return 0;
            e = &es[cc->held[r]];
            if (!cd_fill(cc, ly, e, r, c, note_count, times, song_seconds, active_i, active_d, host_i, host_d))
                return 0;
            cc->last[r] = cc->held[r]++;
        }
        got[r] = e;
        if (!e->ok) ok = 0;
        uses += e->uses;
    }
    *fits = ok && uses <= MAX_WIN;
    return 1;
}

static void put_fixed(Term *t, const int32_t *fi, const double *fd) {
    t->bucket = fi[0]; t->is_boost = fi[1]; t->owner = fi[2]; t->has_target = fi[3];
    t->target_mask = (uint32_t)fi[4]; t->rider = 0; t->magnitude = fd[0]; t->occupancy = fd[1]; t->active_boost = 0.0;
}

/* The numbering shared by every variant, in hd_cdvar_each's order: `order` (fixed terms,
 * ACTIVE parts), the riders by host and part (as many copies as any variant needs), the
 * outfit's terms. 0 when it needs more than MAX_TERMS bits, -1 when a recipe's windows cannot
 * be held (`cd_variant`): the per-variant layout either way. */
static int shared_layout(CdCache *cc, Layout *ly, int note_count, const double *times, double song_seconds,
                         const int32_t *fixed_i, const double *fixed_d,
                         const int32_t *active_i, const double *active_d,
                         const int32_t *rider_host, const double *rider_q,
                         int nhost, const int32_t *host_i, const double *host_d,
                         int norder, const int32_t *order, int ncostume, const int32_t *costume,
                         int nvar, const double *cd) {
    int nsp = 0;
    cc->nrec = 0;
    cc->nhost = nhost;
    for (int o = 0; o < norder; o++) {
        if (order[2 * o] != 1) continue;
        const int32_t *ai = active_i + AI * order[2 * o + 1];
        const double *ad = active_d + AD * order[2 * o + 1];
        int split = ai[6] != 0;
        if (cc->nrec >= MAX_PARTS) return 0;
        cc->rec_idx[cc->nrec] = order[2 * o + 1];
        cc->rec_first[cc->nrec] = nsp;
        cc->rec_member[cc->nrec] = ai[5];
        cc->rec_split[cc->nrec] = split;
        cc->held[cc->nrec] = cc->last[cc->nrec] = 0;
        cc->nrec++;
        for (int part = 0; part < (split ? 2 : 1); part++) {
            if (nsp >= MAX_PARTS) return 0;
            ly->sp_recipe[nsp] = order[2 * o + 1];
            ly->sp_mag[nsp] = split ? (part == 0 ? ad[5] : ad[6]) : ad[4];
            nsp++;
        }
    }
    ly->nsp = nsp;
    for (int h = 0; h < nhost; h++)
        for (int p = 0; p < nsp; p++) {
            const int32_t *ai = active_i + AI * ly->sp_recipe[p];
            double q = -1.0;
            for (int r = 0; r < ai[9]; r++)
                if (rider_host[ai[8] + r] == h) { q = rider_q[ai[8] + r]; break; }
            ly->q[h][p] = q;
            ly->kmax[h][p] = 0;
        }
    cc->entries = (CdEntry *)malloc((size_t)(cc->nrec ? cc->nrec : 1) * CD_HELD * sizeof(CdEntry));
    if (cc->entries == NULL) return -1;
    CdEntry *got[MAX_PARTS];
    for (int v = 0; v < nvar; v++) {
        int fits;
        if (!cd_variant(cc, ly, cd + v * SLOTS, got, &fits, note_count, times, song_seconds, active_i, active_d,
                        host_i, host_d))
            return -1;
        if (!fits) continue;  /* a NAN variant in either layout */
        for (int r = 0; r < cc->nrec; r++)
            for (int part = 0; part < (cc->rec_split[r] ? 2 : 1); part++) {
                int p = cc->rec_first[r] + part;
                for (int h = 0; h < nhost; h++) {
                    int k = cc->arena[got[r]->riders[part] + h];
                    if (k > ly->kmax[h][p]) ly->kmax[h][p] = k;
                }
            }
    }
    int nt = 0, p = 0;
    ly->always = 0; ly->nfs = ly->ncs = 0;
    for (int o = 0; o < norder; o++) {
        int kind = order[2 * o], idx = order[2 * o + 1];
        if (kind == 0) {
            const int32_t *fi = fixed_i + FI * idx;
            if (fi[5] == 1) continue;
            if (nt >= MAX_TERMS) return 0;
            put_fixed(&ly->terms[nt], fi, fixed_d + 2 * idx);
            if (fi[5] == 0) ly->always |= 1ull << nt;
            else {
                ly->fs_bit[ly->nfs] = nt; ly->fs_member[ly->nfs] = fi[6];
                for (int c = 0; c < 2 * SLOTS; c++) ly->fs_cover[ly->nfs * 2 * SLOTS + c] = fi[7 + c];
                ly->nfs++;
            }
            nt++;
            continue;
        }
        const int32_t *ai = active_i + AI * idx;
        const double *ad = active_d + AD * idx;
        for (int part = 0; part < (ai[6] != 0 ? 2 : 1); part++, p++) {
            if (nt >= MAX_TERMS) return 0;
            Term *t = &ly->terms[nt];
            t->bucket = ai[0]; t->is_boost = ai[1]; t->owner = ai[2]; t->has_target = ai[3];
            t->target_mask = (uint32_t)ai[4]; t->rider = 0; t->magnitude = ly->sp_mag[p]; t->occupancy = ad[0]; t->active_boost = ad[7];
            ly->sp_bit[p] = nt++;
        }
    }
    for (int h = 0; h < nhost; h++)
        for (int q = 0; q < nsp; q++) {
            ly->base[h][q] = nt;
            for (int k = 0; k < ly->kmax[h][q]; k++) {
                if (nt >= MAX_TERMS) return 0;
                ly->terms[nt] = ly->terms[ly->sp_bit[q]];
                ly->terms[nt].occupancy = ly->q[h][q];
                nt++;
            }
        }
    for (int c = 0; c < ncostume; c++) {
        const int32_t *fi = fixed_i + FI * costume[c];
        if (fi[5] == 1) continue;
        if (nt >= MAX_TERMS) return 0;
        put_fixed(&ly->terms[nt], fi, fixed_d + 2 * costume[c]);
        if (fi[5] == 0) ly->always |= 1ull << nt;
        else {
            ly->cs_bit[ly->ncs] = nt; ly->cs_member[ly->ncs] = fi[6];
            for (int x = 0; x < 2 * SLOTS; x++) ly->cs_cover[ly->ncs * 2 * SLOTS + x] = fi[7 + x];
            ly->ncs++;
        }
        nt++;
    }
    return nt;
}

/* Optional final variant on the ordinary board: exact per-note ceilings, including
 * fever, with the same allowed orders as the screen. Scratch belongs to the caller. */
typedef struct {
    const double *weights;
    double *base;
    uint64_t *extra, *bits;
    const uint8_t *fever;
    double fever_scale, fever_coef;
    int32_t perm[SLOTS];
} PlainWalk;

static double plain_variant(PlainWalk *p, const Ctx *ctx, int notes, double constant,
                            uint64_t always, int nr, const int32_t *rng, int ns,
                            const int32_t *bit, const int32_t *member, const int32_t *cover,
                            const uint8_t *allowed) {
    hd_bits_fill(p->bits, notes, always);
    for (int i = 0; i < nr; i++)
        hd_bits_or(p->bits, notes, 1ull << rng[3*i], 1, rng + 3*i + 1);
    /* Disjoint slot envelopes suffice for the separable walk. If envelopes
     * overlap, the general walk also resolves disjoint individual spans. */
    int right = 0, coupled = 0;
    for (int s = 0; s < SLOTS; s++) {
        int start = notes, end = 0;
        for (int t = 0; t < ns; t++) {
            const int32_t *span = cover + 2 * (t * SLOTS + s);
            if (span[0] < span[1]) {
                if (span[0] < start) start = span[0];
                if (span[1] > end) end = span[1];
            }
        }
        if (start < right) coupled = 1;
        if (end > right) right = end;
    }
    if (coupled)
        return walk_impl(notes, p->weights, p->bits, constant, ctx->terms, ctx->nterms,
            ctx->score_rates, ctx->nrates, ctx->skill_effect_up, ns, bit, member, cover,
            p->perm, p->base, p->extra, allowed, p->fever, p->fever_scale, p->fever_coef);
    return walk_impl(notes, p->weights, p->bits, constant, ctx->terms, ctx->nterms,
        ctx->score_rates, ctx->nrates, ctx->skill_effect_up, ns, bit, member, cover,
        p->perm, p->base, p->extra, allowed, p->fever, p->fever_scale, p->fever_coef);
}

double hd_cdvar_lens(int note_count, const double *times, const double *prefix, double song_seconds,
                double constant, double bias, const double *score_rates, int nrates, double skill_effect_up,
                int nfixed, const int32_t *fixed_i, const double *fixed_d,
                int nactive, const int32_t *active_i, const double *active_d,
                const int32_t *rider_host, const double *rider_q,
                int nhost, const int32_t *host_i, const double *host_d,
                int norder, const int32_t *order, int ncostume, const int32_t *costume,
                int nvar, const double *cd, double *out, const uint8_t *allowed, PlainWalk *plain) {
    if (note_count > MAX_NOTES) { for (int v = 0; v < nvar; v++) out[v] = NAN; return 1.0; }
    Work *wk = nhost <= MAX_HOSTS ? (Work *)malloc(sizeof(Work)) : NULL;
    Layout *ly = wk != NULL ? (Layout *)malloc(sizeof(Layout)) : NULL;
    CdCache *cc = ly != NULL ? (CdCache *)calloc(1, sizeof(CdCache)) : NULL;
    int nt = cc == NULL ? 0
        : shared_layout(cc, ly, note_count, times, song_seconds, fixed_i, fixed_d, active_i, active_d,
                        rider_host, rider_q, nhost, host_i, host_d, norder, order, ncostume, costume, nvar, cd);
    if (nt <= 0) {  /* no room, no term at all, or windows the cache cannot hold: the per-variant layout */
        if (cc != NULL) { free(cc->entries); free(cc->arena); }
        free(cc);
        free(ly);
        free(wk);
        if (plain) { for (int v = 0; v < nvar; v++) out[v] = NAN; return 1.0; }
        return hd_cdvar_each(note_count, times, prefix, song_seconds, constant, bias, score_rates, nrates,
                             skill_effect_up, nfixed, fixed_i, fixed_d, nactive, active_i, active_d, rider_host,
                             rider_q, nhost, host_i, host_d, norder, order, ncostume, costume, nvar, cd, out, allowed);
    }
    Ctx *ctxp = &wk->ctx;
    ctxp->terms = ly->terms; ctxp->nterms = nt;
    ctxp->score_rates = score_rates; ctxp->nrates = nrates;
    ctxp->skill_effect_up = skill_effect_up;
    memset(ctxp->full, 0, sizeof ctxp->full);  /* once: the memo holds for every variant */
    ctxp->used = 0;
    int32_t *rng = wk->rng;
    int32_t slot_bit[MAX_TERMS], slot_member[MAX_TERMS], slot_cover[MAX_TERMS * SLOTS * 2];
    CdEntry *got[MAX_PARTS];
    int ok_all = 1;
    for (int v = 0; v < nvar; v++) {
        int fits;
        if (!cd_variant(cc, ly, cd + v * SLOTS, got, &fits, note_count, times, song_seconds, active_i, active_d,
                        host_i, host_d))
            fits = -1;  /* cannot happen: the layout's pass met every variant's cooldowns */
        if (fits < 0) {
            free(cc->entries); free(cc->arena); free(cc); free(ly); free(wk);
            if (plain) { for (int j = 0; j < nvar; j++) out[j] = NAN; return 1.0; }
            return hd_cdvar_each(note_count, times, prefix, song_seconds, constant, bias, score_rates, nrates,
                                 skill_effect_up, nfixed, fixed_i, fixed_d, nactive, active_i, active_d, rider_host,
                                 rider_q, nhost, host_i, host_d, norder, order, ncostume, costume, nvar, cd, out,
                                 allowed);
        }
        if (!fits) {
            out[v] = NAN; ok_all = 0; continue;
        }
        if (ctxp->used >= MEMO / 2) {  /* full enough to stop caching: start it again */
            memset(ctxp->full, 0, sizeof ctxp->full);
            ctxp->used = 0;
        }
        int nr = 0, overflow = 0;
        for (int r = 0; r < cc->nrec && !overflow; r++)
            for (int part = 0; part < (cc->rec_split[r] ? 2 : 1) && !overflow; part++) {
                const CdEntry *e = got[r];
                int q = cc->rec_first[r] + part;
                for (int x = 0; x < e->pn[part]; x++) {
                    if (nr >= MAX_RANGES) { overflow = 1; break; }
                    rng[3 * nr] = ly->sp_bit[q];
                    rng[3 * nr + 1] = cc->arena[e->win[part] + 2 * x];
                    rng[3 * nr + 2] = cc->arena[e->win[part] + 2 * x + 1];
                    nr++;
                }
            }
        if (overflow) { out[v] = NAN; ok_all = 0; continue; }
        int nslot = 0;
        for (int f = 0; f < ly->nfs; f++, nslot++) {
            slot_bit[nslot] = ly->fs_bit[f]; slot_member[nslot] = ly->fs_member[f];
            memcpy(slot_cover + nslot * 2 * SLOTS, ly->fs_cover + f * 2 * SLOTS, 2 * SLOTS * sizeof(int32_t));
        }
        for (int h = 0; h < nhost; h++) {
            const int32_t *hi_ = host_i + HI * h;
            for (int r = 0; r < cc->nrec; r++)
                for (int part = 0; part < (cc->rec_split[r] ? 2 : 1); part++) {
                    const CdEntry *e = got[r];
                    int q = cc->rec_first[r] + part;
                    if (ly->q[h][q] < 0.0 || e->pn[part] == 0) continue;
                    int kmax = cc->arena[e->riders[part] + h];
                    int cov = cc->arena[e->riders[part] + nhost + h];
                    for (int k = 0; k < kmax; k++, nslot++) {
                        slot_bit[nslot] = ly->base[h][q] + k; slot_member[nslot] = hi_[0];
                        for (int s = 0; s < SLOTS; s++) {
                            slot_cover[(nslot * SLOTS + s) * 2] = cc->arena[cov + (k * SLOTS + s) * 2];
                            slot_cover[(nslot * SLOTS + s) * 2 + 1] = cc->arena[cov + (k * SLOTS + s) * 2 + 1];
                        }
                    }
                }
        }
        for (int f = 0; f < ly->ncs; f++, nslot++) {
            slot_bit[nslot] = ly->cs_bit[f]; slot_member[nslot] = ly->cs_member[f];
            memcpy(slot_cover + nslot * 2 * SLOTS, ly->cs_cover + f * 2 * SLOTS, 2 * SLOTS * sizeof(int32_t));
        }
        if (plain && v == nvar - 1)
            out[v] = plain_variant(plain, ctxp, note_count, constant, ly->always, nr, rng,
                                   nslot, slot_bit, slot_member, slot_cover, allowed);
        else
            out[v] = walk_runs(wk, note_count, prefix, constant, bias, ly->always, nr, rng,
                               nslot, slot_bit, slot_member, slot_cover, allowed, 1);
    }
    free(cc->entries);
    free(cc->arena);
    free(cc);
    free(ly);
    free(wk);
    return ok_all ? 0.0 : 1.0;
}

double hd_cdvar(int note_count, const double *times, const double *prefix, double song_seconds,
                double constant, double bias, const double *score_rates, int nrates, double skill_effect_up,
                int nfixed, const int32_t *fixed_i, const double *fixed_d,
                int nactive, const int32_t *active_i, const double *active_d,
                const int32_t *rider_host, const double *rider_q,
                int nhost, const int32_t *host_i, const double *host_d,
                int norder, const int32_t *order, int ncostume, const int32_t *costume,
                int nvar, const double *cd, double *out, const uint8_t *allowed) {
    return hd_cdvar_lens(note_count, times, prefix, song_seconds, constant, bias, score_rates, nrates,
        skill_effect_up, nfixed, fixed_i, fixed_d, nactive, active_i, active_d, rider_host, rider_q,
        nhost, host_i, host_d, norder, order, ncostume, costume, nvar, cd, out, allowed, NULL);
}

/* ------------------------------------------------------------------ one structure, other values */

/* Screens of one team on one chart that differ in its terms' values alone (an ACTIVE's
 * activation rate, a rider's: the rate cards of one plan, `joint_plan.couplings`; the members a
 * support pays, and the orders allowed with them: the outcomes of a recipients tie) find the same
 * structure in every variant: the windows, the runs of notes and their live masks, the pieces of
 * each (member, slot)'s spans and of each pair of them that overlaps. `hd_cdvar_plan` records it
 * while it screens one of them; `hd_cdvar_replay` screens another from the record. Each total is
 * `walk_runs`' (fast) expressions on the same doubles in the same order: only the pool R of each
 * mask the record reads is taken again, once per distinct mask, on the new terms. A replay first
 * checks every input the structure is a function of, and answers nothing (-1) when one differs. */

typedef struct {
    /* what the structure is a function of */
    int note_count, nvar, nfixed, nactive, nrider, nhost, norder, ncostume;
    double song_seconds;
    double *times, *prefix, *cd, *shape, *host_d; /* shape: each ACTIVE's interval, duration, red_base */
    int32_t *fixed_i, *active_i, *rider_host, *host_i, *order, *costume; /* fixed_i, active_i: HEAD left out */
    uint8_t *rider_on;
    int nt;
    /* the distinct live masks read, and an open-addressing index of them (index + 1, 0 empty) */
    uint64_t *mask;
    int nmask, capmask;
    int32_t *slot;
    int capslot;
    /* per variant: NaN, its runs, its (member, slot) pieces, its overlapping pairs */
    uint8_t *nan;
    int32_t *seg_at;  /* [nvar + 1] */
    int32_t *seg_m;   /* a run's mask */
    double *seg_w, *seg_n;
    int nseg, capseg;
    int32_t *dl_lo, *dl_hi; /* [nvar][SLOTS][SLOTS]: the pieces of delta[o][slot] */
    int32_t *pr_at;         /* [nvar + 1] */
    int32_t *pr_q, *pr_lo, *pr_hi; /* a pair's (o1, s1, o2, s2) and its pieces */
    int npair, cappair;
    double *pc_w;
    int32_t *pc_a, *pc_b; /* a piece's masks: its run's with the spans' extra terms, its run's */
    int npc, cappc;
} Plan;

/* `n` more elements of each array of a group sharing the capacity `*cap`; 0 when one cannot grow */
static int grow_group(int *cap, int need, int narr, void ***arrs, const size_t *elt) {
    if (need <= *cap) return 1;
    int cap2 = *cap ? *cap : 1024;
    while (cap2 < need) cap2 *= 2;
    for (int i = 0; i < narr; i++) {
        void *q = realloc(*arrs[i], (size_t)cap2 * elt[i]);
        if (q == NULL) return 0;
        *arrs[i] = q;
    }
    *cap = cap2;
    return 1;
}

void hd_cdvar_plan_free(Plan *pl) {
    if (pl == NULL) return;
    free(pl->times); free(pl->prefix); free(pl->cd); free(pl->shape); free(pl->host_d);
    free(pl->fixed_i); free(pl->active_i); free(pl->rider_host); free(pl->host_i); free(pl->order);
    free(pl->costume); free(pl->rider_on);
    free(pl->mask); free(pl->slot); free(pl->nan); free(pl->seg_at); free(pl->seg_m); free(pl->seg_w);
    free(pl->seg_n); free(pl->dl_lo); free(pl->dl_hi); free(pl->pr_at); free(pl->pr_q); free(pl->pr_lo);
    free(pl->pr_hi); free(pl->pc_w); free(pl->pc_a); free(pl->pc_b);
    free(pl);
}

/* the index of `live` among the plan's masks, added when new; -1 when the plan cannot grow */
static int32_t mask_index(Plan *pl, uint64_t live) {
    if (2 * (pl->nmask + 1) > pl->capslot) {
        int cap = pl->capslot ? 2 * pl->capslot : 4096;
        int32_t *slot = (int32_t *)calloc((size_t)cap, sizeof(int32_t));
        if (slot == NULL) return -1;
        for (int i = 0; i < pl->nmask; i++) {
            uint32_t h = (uint32_t)((pl->mask[i] * 0x9E3779B97F4A7C15ull) >> 32) & (uint32_t)(cap - 1);
            while (slot[h]) h = (h + 1) & (uint32_t)(cap - 1);
            slot[h] = i + 1;
        }
        free(pl->slot);
        pl->slot = slot;
        pl->capslot = cap;
    }
    uint32_t h = (uint32_t)((live * 0x9E3779B97F4A7C15ull) >> 32) & (uint32_t)(pl->capslot - 1);
    while (pl->slot[h]) {
        if (pl->mask[pl->slot[h] - 1] == live) return pl->slot[h] - 1;
        h = (h + 1) & (uint32_t)(pl->capslot - 1);
    }
    void **arrs[] = {(void **)&pl->mask};
    size_t elt[] = {sizeof(uint64_t)};
    if (!grow_group(&pl->capmask, pl->nmask + 1, 1, arrs, elt)) return -1;
    pl->mask[pl->nmask] = live;
    pl->slot[h] = pl->nmask + 1;
    return pl->nmask++;
}

static int push_piece(Plan *pl, double w, int32_t a, int32_t b) {
    void **arrs[] = {(void **)&pl->pc_w, (void **)&pl->pc_a, (void **)&pl->pc_b};
    size_t elt[] = {sizeof(double), sizeof(int32_t), sizeof(int32_t)};
    if (!grow_group(&pl->cappc, pl->npc + 1, 3, arrs, elt)) return 0;
    pl->pc_w[pl->npc] = w; pl->pc_a[pl->npc] = a; pl->pc_b[pl->npc] = b;
    pl->npc++;
    return 1;
}

/* `extra_delta`'s pieces, recorded in its order instead of summed. 0 when the plan cannot grow. */
static int record_extra(Plan *pl, const Segs *sg, const double *prefix, int nspan, const int32_t *lo,
                        const int32_t *hi, const uint64_t *bits) {
    int32_t pts[4 * MAX_TERMS];
    int np = 0;
    for (int i = 0; i < nspan; i++) { pts[np++] = lo[i]; pts[np++] = hi[i]; }
    for (int i = 1; i < np; i++) { int32_t k = pts[i]; int j = i - 1; while (j >= 0 && pts[j] > k) { pts[j + 1] = pts[j]; j--; } pts[j + 1] = k; }
    int k = -1;
    for (int a = 0; a + 1 < np; a++) {
        int32_t u = pts[a], v = pts[a + 1];
        if (u >= v) continue;
        uint64_t extra = 0;
        for (int i = 0; i < nspan; i++) if (lo[i] <= u && v <= hi[i]) extra |= bits[i];
        if (!extra) continue;
        if (k < 0) {
            int l = 0, h = sg->nseg;
            while (l < h) { int m = (l + h) >> 1; if (sg->start[m] <= u) l = m + 1; else h = m; }
            k = l > 0 ? l - 1 : 0;
        }
        while (k + 1 < sg->nseg && sg->start[k + 1] <= u) k++;
        int32_t x = u;
        int kk = k;
        while (x < v && kk < sg->nseg) {
            int32_t y = sg->start[kk + 1] < v ? sg->start[kk + 1] : v;
            if (y > x) {
                int32_t ia = mask_index(pl, sg->mask[kk] | extra), ib = mask_index(pl, sg->mask[kk]);
                if (ia < 0 || ib < 0 || !push_piece(pl, prefix[y] - prefix[x], ia, ib)) return 0;
            }
            x = y;
            kk++;
        }
    }
    return 1;
}

/* `walk_runs`' (fast) structure of variant `v`, recorded: its runs, the pieces of each (member,
 * slot)'s spans and of each pair that overlaps. 0 when the plan cannot grow. */
static int record_variant(Plan *pl, int v, Work *wk, int note_count, const double *prefix, uint64_t always_mask,
                          int nrng, const int32_t *rng, int nslot, const int32_t *slot_bit,
                          const int32_t *slot_member, const int32_t *slot_cover) {
    Segs *sg = &wk->sg;
    uint64_t *marks = wk->marks;
    uint64_t *flip = wk->flip;
    memset(marks, 0, (size_t)((note_count >> 6) + 1) * sizeof(uint64_t));
    for (int i = 0; i < nrng; i++) {
        int32_t lo = rng[3 * i + 1], hi = rng[3 * i + 2];
        if (lo < 0) lo = 0;
        if (hi > note_count) hi = note_count;
        if (lo >= hi) continue;
        uint64_t bit = 1ull << rng[3 * i];
        if (!((marks[lo >> 6] >> (lo & 63)) & 1)) { marks[lo >> 6] |= 1ull << (lo & 63); flip[lo] = 0; }
        flip[lo] ^= bit;
        if (!((marks[hi >> 6] >> (hi & 63)) & 1)) { marks[hi >> 6] |= 1ull << (hi & 63); flip[hi] = 0; }
        flip[hi] ^= bit;
    }
    uint64_t cur = always_mask;
    int ns = 0;
    int32_t at = 0;
    if ((int)(marks[0] & 1)) cur ^= flip[0];
    for (;;) {
        int32_t next = next_mark(marks, at + 1, note_count);
        if (next > note_count) next = note_count;
        if (next > at && ns < MAX_SEG) { sg->start[ns] = at; sg->mask[ns] = cur; ns++; }
        if (next >= note_count) break;
        at = next;
        cur ^= flip[at];
    }
    sg->nseg = ns;
    sg->start[ns] = note_count;
    {
        void **arrs[] = {(void **)&pl->seg_m, (void **)&pl->seg_w, (void **)&pl->seg_n};
        size_t elt[] = {sizeof(int32_t), sizeof(double), sizeof(double)};
        if (!grow_group(&pl->capseg, pl->nseg + ns, 3, arrs, elt)) return 0;
    }
    for (int s = 0; s < ns; s++) {
        int32_t a = sg->start[s], b = sg->start[s + 1];
        int32_t m = mask_index(pl, sg->mask[s]);
        if (m < 0) return 0;
        pl->seg_m[pl->nseg] = m;
        pl->seg_w[pl->nseg] = prefix[b] - prefix[a];
        pl->seg_n[pl->nseg] = (double)(b - a);
        pl->nseg++;
    }
    pl->seg_at[v + 1] = pl->nseg;
    int32_t (*slo)[SLOTS][MAX_TERMS] = wk->slo, (*shi)[SLOTS][MAX_TERMS] = wk->shi;
    uint64_t (*sbit)[SLOTS][MAX_TERMS] = wk->sbit;
    int (*sn)[SLOTS] = wk->sn;
    memset(wk->sn, 0, sizeof wk->sn);
    for (int k = 0; k < nslot; k++) {
        int o = slot_member[k];
        if (o < 0 || o >= SLOTS) continue;
        for (int slot = 0; slot < SLOTS; slot++) {
            int32_t a = slot_cover[(k * SLOTS + slot) * 2], b = slot_cover[(k * SLOTS + slot) * 2 + 1];
            if (a < 0) a = 0;
            if (b > note_count) b = note_count;
            if (a < b) { int n = sn[o][slot]++; slo[o][slot][n] = a; shi[o][slot][n] = b; sbit[o][slot][n] = 1ull << slot_bit[k]; }
        }
    }
    for (int o = 0; o < SLOTS; o++)
        for (int slot = 0; slot < SLOTS; slot++) {
            int d = (v * SLOTS + o) * SLOTS + slot;
            pl->dl_lo[d] = pl->npc;
            if (sn[o][slot] && !record_extra(pl, sg, prefix, sn[o][slot], slo[o][slot], shi[o][slot], sbit[o][slot]))
                return 0;
            pl->dl_hi[d] = pl->npc;
        }
    int32_t bmin[SLOTS][SLOTS], bmax[SLOTS][SLOTS];
    for (int o = 0; o < SLOTS; o++)
        for (int slot = 0; slot < SLOTS; slot++) {
            int32_t a = 0, z = 0;
            for (int i = 0; i < sn[o][slot]; i++) {
                if (i == 0 || slo[o][slot][i] < a) a = slo[o][slot][i];
                if (i == 0 || shi[o][slot][i] > z) z = shi[o][slot][i];
            }
            bmin[o][slot] = a; bmax[o][slot] = z;
        }
    int32_t lo[2 * MAX_TERMS], hi[2 * MAX_TERMS];
    uint64_t bits[2 * MAX_TERMS];
    for (int o1 = 0; o1 < SLOTS; o1++) for (int o2 = o1 + 1; o2 < SLOTS; o2++)
        for (int s1 = 0; s1 < SLOTS; s1++) for (int s2 = 0; s2 < SLOTS; s2++) {
            if (s1 == s2 || !sn[o1][s1] || !sn[o2][s2]) continue;
            if (bmin[o1][s1] >= bmax[o2][s2] || bmin[o2][s2] >= bmax[o1][s1]) continue;
            int ov = 0;
            for (int i = 0; i < sn[o1][s1] && !ov; i++)
                for (int j = 0; j < sn[o2][s2]; j++)
                    if (slo[o1][s1][i] < shi[o2][s2][j] && slo[o2][s2][j] < shi[o1][s1][i]) { ov = 1; break; }
            if (!ov) continue;
            int n = 0;
            for (int i = 0; i < sn[o1][s1]; i++) { lo[n] = slo[o1][s1][i]; hi[n] = shi[o1][s1][i]; bits[n] = sbit[o1][s1][i]; n++; }
            for (int j = 0; j < sn[o2][s2]; j++) { lo[n] = slo[o2][s2][j]; hi[n] = shi[o2][s2][j]; bits[n] = sbit[o2][s2][j]; n++; }
            void **arrs[] = {(void **)&pl->pr_q, (void **)&pl->pr_lo, (void **)&pl->pr_hi};
            size_t elt[] = {4 * sizeof(int32_t), sizeof(int32_t), sizeof(int32_t)};
            if (!grow_group(&pl->cappair, pl->npair + 1, 3, arrs, elt)) return 0;
            int q = pl->npair;
            pl->pr_q[4 * q] = o1; pl->pr_q[4 * q + 1] = s1; pl->pr_q[4 * q + 2] = o2; pl->pr_q[4 * q + 3] = s2;
            pl->pr_lo[q] = pl->npc;
            if (!record_extra(pl, sg, prefix, n, lo, hi, bits)) return 0;
            pl->pr_hi[q] = pl->npc;
            pl->npair++;
        }
    pl->pr_at[v + 1] = pl->npair;
    return 1;
}

/* Every variant's total from the plan, on the terms of `ctxp` (its memo empty): `walk_runs`'
 * (fast) sums in its order. 0.0, or 1.0 with a NAN variant. 0 in `*done` when R cannot be held. */
static double plan_eval(const Plan *pl, Ctx *ctxp, double constant, double bias, const uint8_t *allowed,
                        double *out, int *done) {
    double *R = (double *)malloc((size_t)(pl->nmask ? pl->nmask : 1) * sizeof(double));
    *done = R != NULL;
    if (R == NULL) return 1.0;
    for (int i = 0; i < pl->nmask; i++) R[i] = combined(ctxp, pl->mask[i]);
    int ok_all = 1;
    double delta[SLOTS][SLOTS];
    double pairc[SLOTS][SLOTS][SLOTS][SLOTS];
    for (int v = 0; v < pl->nvar; v++) {
        if (pl->nan[v]) { out[v] = NAN; ok_all = 0; continue; }
        double fixed = 0.0;
        for (int s = pl->seg_at[v]; s < pl->seg_at[v + 1]; s++) {
            double r = R[pl->seg_m[s]];
            fixed += constant * pl->seg_w[s] * (1.0 + r) + bias * pl->seg_n[s];
        }
        memset(delta, 0, sizeof delta);
        memset(pairc, 0, sizeof pairc);
        for (int o = 0; o < SLOTS; o++)
            for (int slot = 0; slot < SLOTS; slot++) {
                int d = (v * SLOTS + o) * SLOTS + slot;
                if (pl->dl_lo[d] == pl->dl_hi[d]) continue;
                double change = 0.0;
                for (int p = pl->dl_lo[d]; p < pl->dl_hi[d]; p++)
                    change += constant * pl->pc_w[p] * (R[pl->pc_a[p]] - R[pl->pc_b[p]]);
                delta[o][slot] = change;
            }
        for (int q = pl->pr_at[v]; q < pl->pr_at[v + 1]; q++) {
            int o1 = pl->pr_q[4 * q], s1 = pl->pr_q[4 * q + 1], o2 = pl->pr_q[4 * q + 2], s2 = pl->pr_q[4 * q + 3];
            double both = 0.0;
            for (int p = pl->pr_lo[q]; p < pl->pr_hi[q]; p++)
                both += constant * pl->pc_w[p] * (R[pl->pc_a[p]] - R[pl->pc_b[p]]);
            double c = both - delta[o1][s1] - delta[o2][s2];
            pairc[o1][s1][o2][s2] = c;
            pairc[o2][s2][o1][s1] = c;
        }
        double best = 0.0; int have = 0;
        int ps[SLOTS * (SLOTS - 1) / 2], pt[SLOTS * (SLOTS - 1) / 2], npair = 0;
        for (int s = 0; s < SLOTS; s++)
            for (int t = s + 1; t < SLOTS; t++) {
                int any = 0;
                for (int o1 = 0; o1 < SLOTS && !any; o1++)
                    for (int o2 = 0; o2 < SLOTS; o2++)
                        if (o1 != o2 && pairc[o1][s][o2][t] != 0.0) { any = 1; break; }
                if (any) { ps[npair] = s; pt[npair] = t; npair++; }
            }
        int index = 0;
        for (int a = 0; a < SLOTS; a++) {
            double t0 = fixed + delta[a][0];
            for (int b = 0; b < SLOTS; b++) {
                if (b == a) continue;
                double t1 = t0 + delta[b][1];
                for (int c = 0; c < SLOTS; c++) {
                    if (c == a || c == b) continue;
                    double t2 = t1 + delta[c][2];
                    for (int d = 0; d < SLOTS; d++) {
                        if (d == a || d == b || d == c) continue;
                        double t3 = t2 + delta[d][3];
                        int e = 10 - a - b - c - d;
                        if (!allowed || allowed[index]) {
                            double total = t3 + delta[e][4];
                            int p[SLOTS] = {a, b, c, d, e};
                            for (int k = 0; k < npair; k++) total += pairc[p[ps[k]]][ps[k]][p[pt[k]]][pt[k]];
                            if (!have || total > best) { best = total; have = 1; }
                        }
                        index++;
                    }
                }
            }
        }
        out[v] = have ? best : NAN;
        if (!have) ok_all = 0;
    }
    free(R);
    return ok_all ? 0.0 : 1.0;
}

static void *copy_of(const void *src, size_t n) {
    void *p = malloc(n ? n : 1);
    if (p != NULL && n) memcpy(p, src, n);
    return p;
}

/* `n` rows of `width` ints without the first HEAD of each: a term's bucket, kind, owner and
 * recipients say what it pays and to whom, never where */
#define HEAD 5

static int32_t *past_heads(const int32_t *rows, int n, int width) {
    int32_t *p = (int32_t *)malloc((size_t)(n ? n : 1) * (size_t)(width - HEAD) * sizeof(int32_t));
    if (p != NULL)
        for (int i = 0; i < n; i++)
            memcpy(p + (size_t)i * (width - HEAD), rows + (size_t)i * width + HEAD, (size_t)(width - HEAD) * sizeof(int32_t));
    return p;
}

static int same_past_heads(const int32_t *kept, const int32_t *rows, int n, int width) {
    for (int i = 0; i < n; i++)
        if (memcmp(kept + (size_t)i * (width - HEAD), rows + (size_t)i * width + HEAD, (size_t)(width - HEAD) * sizeof(int32_t)))
            return 0;
    return 1;
}

/* The inputs the structure is a function of (`Plan`), stored or (`check`) compared: 1 when they
 * are stored or equal. */
static int plan_inputs(Plan *pl, int check, int note_count, const double *times, const double *prefix,
                       double song_seconds, int nfixed, const int32_t *fixed_i, int nactive,
                       const int32_t *active_i, const double *active_d, int nrider, const int32_t *rider_host,
                       const double *rider_q, int nhost, const int32_t *host_i, const double *host_d,
                       int norder, const int32_t *order, int ncostume, const int32_t *costume, int nvar,
                       const double *cd) {
    double shape[3 * 256];
    uint8_t on[4096];
    if (nactive > 256 || nrider > 4096) return 0;
    for (int a = 0; a < nactive; a++)
        for (int j = 0; j < 3; j++) shape[3 * a + j] = active_d[AD * a + 1 + j];
    for (int r = 0; r < nrider; r++) on[r] = rider_q[r] < 0.0;
    size_t sd = sizeof(double), si = sizeof(int32_t);
    if (check) {
        return pl->note_count == note_count && pl->nvar == nvar && pl->nfixed == nfixed && pl->nactive == nactive
            && pl->nrider == nrider && pl->nhost == nhost && pl->norder == norder && pl->ncostume == ncostume
            && pl->song_seconds == song_seconds
            && !memcmp(pl->times, times, (size_t)note_count * sd)
            && !memcmp(pl->prefix, prefix, (size_t)(note_count + 1) * sd)
            && !memcmp(pl->cd, cd, (size_t)nvar * SLOTS * sd)
            && !memcmp(pl->shape, shape, (size_t)nactive * 3 * sd)
            && !memcmp(pl->host_d, host_d, (size_t)nhost * 2 * SLOTS * sd)
            && same_past_heads(pl->fixed_i, fixed_i, nfixed, FI)
            && same_past_heads(pl->active_i, active_i, nactive, AI)
            && !memcmp(pl->rider_host, rider_host, (size_t)nrider * si)
            && !memcmp(pl->host_i, host_i, (size_t)nhost * HI * si)
            && !memcmp(pl->order, order, (size_t)norder * 2 * si)
            && !memcmp(pl->costume, costume, (size_t)ncostume * si)
            && !memcmp(pl->rider_on, on, (size_t)nrider);
    }
    pl->note_count = note_count; pl->nvar = nvar; pl->nfixed = nfixed; pl->nactive = nactive;
    pl->nrider = nrider; pl->nhost = nhost; pl->norder = norder; pl->ncostume = ncostume;
    pl->song_seconds = song_seconds;
    pl->times = (double *)copy_of(times, (size_t)note_count * sd);
    pl->prefix = (double *)copy_of(prefix, (size_t)(note_count + 1) * sd);
    pl->cd = (double *)copy_of(cd, (size_t)nvar * SLOTS * sd);
    pl->shape = (double *)copy_of(shape, (size_t)nactive * 3 * sd);
    pl->host_d = (double *)copy_of(host_d, (size_t)nhost * 2 * SLOTS * sd);
    pl->fixed_i = past_heads(fixed_i, nfixed, FI);
    pl->active_i = past_heads(active_i, nactive, AI);
    pl->rider_host = (int32_t *)copy_of(rider_host, (size_t)nrider * si);
    pl->host_i = (int32_t *)copy_of(host_i, (size_t)nhost * HI * si);
    pl->order = (int32_t *)copy_of(order, (size_t)norder * 2 * si);
    pl->costume = (int32_t *)copy_of(costume, (size_t)ncostume * si);
    pl->rider_on = (uint8_t *)copy_of(on, (size_t)nrider);
    return pl->times && pl->prefix && pl->cd && pl->shape && pl->host_d && pl->fixed_i && pl->active_i
        && pl->rider_host && pl->host_i && pl->order && pl->costume && pl->rider_on;
}

/* `hd_cdvar`'s screen through a plan: recorded (`*plan` NULL in, the new plan out) or replayed
 * (`*plan` given). Returns 0.0, 1.0 with a NAN variant, or -1.0 when it answers nothing: the
 * shared layout does not hold the team (hd_cdvar then takes the per-variant one), the plan cannot
 * be had, or (a replay) the structure is not the plan's. */
double hd_cdvar_planned(int note_count, const double *times, const double *prefix, double song_seconds,
                        double constant, double bias, const double *score_rates, int nrates, double skill_effect_up,
                        int nfixed, const int32_t *fixed_i, const double *fixed_d,
                        int nactive, const int32_t *active_i, const double *active_d,
                        const int32_t *rider_host, const double *rider_q, int nrider,
                        int nhost, const int32_t *host_i, const double *host_d,
                        int norder, const int32_t *order, int ncostume, const int32_t *costume,
                        int nvar, const double *cd, double *out, const uint8_t *allowed, Plan **plan) {
    Plan *pl = *plan;
    int record = pl == NULL;
    if (note_count > MAX_NOTES || nhost > MAX_HOSTS) return -1.0;
    if (!record && !plan_inputs(pl, 1, note_count, times, prefix, song_seconds, nfixed, fixed_i, nactive, active_i,
                                active_d, nrider, rider_host, rider_q, nhost, host_i, host_d, norder, order,
                                ncostume, costume, nvar, cd))
        return -1.0;
    Work *wk = (Work *)malloc(sizeof(Work));
    Layout *ly = wk != NULL ? (Layout *)malloc(sizeof(Layout)) : NULL;
    CdCache *cc = ly != NULL ? (CdCache *)calloc(1, sizeof(CdCache)) : NULL;
    int nt = cc == NULL ? 0
        : shared_layout(cc, ly, note_count, times, song_seconds, fixed_i, fixed_d, active_i, active_d,
                        rider_host, rider_q, nhost, host_i, host_d, norder, order, ncostume, costume, nvar, cd);
    double status = -1.0;
    if (nt <= 0 || (!record && nt != pl->nt)) goto done;
    if (record) {
        pl = (Plan *)calloc(1, sizeof(Plan));
        if (pl == NULL) goto done;
        pl->nt = nt;
        pl->nvar = nvar;
        pl->nan = (uint8_t *)calloc((size_t)(nvar ? nvar : 1), 1);
        pl->seg_at = (int32_t *)calloc((size_t)nvar + 1, sizeof(int32_t));
        pl->pr_at = (int32_t *)calloc((size_t)nvar + 1, sizeof(int32_t));
        pl->dl_lo = (int32_t *)calloc((size_t)(nvar ? nvar : 1) * SLOTS * SLOTS, sizeof(int32_t));
        pl->dl_hi = (int32_t *)calloc((size_t)(nvar ? nvar : 1) * SLOTS * SLOTS, sizeof(int32_t));
        if (!pl->nan || !pl->seg_at || !pl->pr_at || !pl->dl_lo || !pl->dl_hi) goto fail;
        int32_t *rng = wk->rng;
        int32_t slot_bit[MAX_TERMS], slot_member[MAX_TERMS], slot_cover[MAX_TERMS * SLOTS * 2];
        CdEntry *got[MAX_PARTS];
        for (int v = 0; v < nvar; v++) {
            int fits;
            if (!cd_variant(cc, ly, cd + v * SLOTS, got, &fits, note_count, times, song_seconds, active_i, active_d,
                            host_i, host_d))
                goto fail;
            int nr = 0, overflow = 0;
            if (fits)
                for (int r = 0; r < cc->nrec && !overflow; r++)
                    for (int part = 0; part < (cc->rec_split[r] ? 2 : 1) && !overflow; part++) {
                        const CdEntry *e = got[r];
                        int q = cc->rec_first[r] + part;
                        for (int x = 0; x < e->pn[part]; x++) {
                            if (nr >= MAX_RANGES) { overflow = 1; break; }
                            rng[3 * nr] = ly->sp_bit[q];
                            rng[3 * nr + 1] = cc->arena[e->win[part] + 2 * x];
                            rng[3 * nr + 2] = cc->arena[e->win[part] + 2 * x + 1];
                            nr++;
                        }
                    }
            if (!fits || overflow) {
                pl->nan[v] = 1;
                pl->seg_at[v + 1] = pl->nseg;
                for (int d = 0; d < SLOTS * SLOTS; d++) pl->dl_lo[v * SLOTS * SLOTS + d] = pl->dl_hi[v * SLOTS * SLOTS + d] = pl->npc;
                pl->pr_at[v + 1] = pl->npair;
                continue;
            }
            int nslot = 0;
            for (int f = 0; f < ly->nfs; f++, nslot++) {
                slot_bit[nslot] = ly->fs_bit[f]; slot_member[nslot] = ly->fs_member[f];
                memcpy(slot_cover + nslot * 2 * SLOTS, ly->fs_cover + f * 2 * SLOTS, 2 * SLOTS * sizeof(int32_t));
            }
            for (int h = 0; h < nhost; h++) {
                const int32_t *hi_ = host_i + HI * h;
                for (int r = 0; r < cc->nrec; r++)
                    for (int part = 0; part < (cc->rec_split[r] ? 2 : 1); part++) {
                        const CdEntry *e = got[r];
                        int q = cc->rec_first[r] + part;
                        if (ly->q[h][q] < 0.0 || e->pn[part] == 0) continue;
                        int kmax = cc->arena[e->riders[part] + h];
                        int cov = cc->arena[e->riders[part] + nhost + h];
                        for (int k = 0; k < kmax; k++, nslot++) {
                            slot_bit[nslot] = ly->base[h][q] + k; slot_member[nslot] = hi_[0];
                            for (int s = 0; s < SLOTS; s++) {
                                slot_cover[(nslot * SLOTS + s) * 2] = cc->arena[cov + (k * SLOTS + s) * 2];
                                slot_cover[(nslot * SLOTS + s) * 2 + 1] = cc->arena[cov + (k * SLOTS + s) * 2 + 1];
                            }
                        }
                    }
            }
            for (int f = 0; f < ly->ncs; f++, nslot++) {
                slot_bit[nslot] = ly->cs_bit[f]; slot_member[nslot] = ly->cs_member[f];
                memcpy(slot_cover + nslot * 2 * SLOTS, ly->cs_cover + f * 2 * SLOTS, 2 * SLOTS * sizeof(int32_t));
            }
            if (!record_variant(pl, v, wk, note_count, prefix, ly->always, nr, rng, nslot, slot_bit, slot_member,
                                slot_cover))
                goto fail;
        }
        if (!plan_inputs(pl, 0, note_count, times, prefix, song_seconds, nfixed, fixed_i, nactive, active_i, active_d,
                         nrider, rider_host, rider_q, nhost, host_i, host_d, norder, order, ncostume, costume, nvar,
                         cd))
            goto fail;
    }
    {
        Ctx *ctxp = &wk->ctx;
        ctxp->terms = ly->terms; ctxp->nterms = nt;
        ctxp->score_rates = score_rates; ctxp->nrates = nrates;
        ctxp->skill_effect_up = skill_effect_up;
        memset(ctxp->full, 0, sizeof ctxp->full);
        ctxp->used = 0;
        int ok;
        status = plan_eval(pl, ctxp, constant, bias, allowed, out, &ok);
        if (!ok) { status = -1.0; if (record) goto fail; goto done; }
    }
    if (record) *plan = pl;
    goto done;
fail:
    hd_cdvar_plan_free(pl);
    status = -1.0;
done:
    if (cc != NULL) { free(cc->entries); free(cc->arena); }
    free(cc);
    free(ly);
    free(wk);
    return status;
}

/* Consecutive candidates of one character's first-improvement scan. On an
 * unsupported candidate the caller resumes at that exact position. */
typedef int (*FoldScore)(const HbMove *, int32_t, int32_t, double *, uint64_t *, uint64_t *, HbChartResult *);
int hb_refine_prefix(FoldScore fold, const HbMove *moves, int count, int capacity, double threshold, double scale,
                     double *base, uint64_t *extra, uint64_t *bits, double *values) {
    for (int i = 0; i < count; i++) {
        HbChartResult result;
        if (fold(moves + i, 1, capacity, base, extra, bits, &result) || result.status)
            return i;
        values[i] = result.total * scale;
        if (values[i] > threshold) return i + 1;
    }
    return count;
}

/* A chart recipe before its cue ranges, cooldown lattice and slot masks are assembled.
 * The integer and first six double fields follow _chart_kernel_spec in their original order.
 * For an ACTIVE the last two fields carry its raw interval and its manual reduction. */
typedef struct { int32_t i[10]; double d[9]; } LensTerm;
typedef struct {
    const unsigned char *terms;
    int32_t nterms, notes, variants, nrates;
    const double *times, *prefix, *cues, *cooldowns, *rates;
    double before_yellow, yellow[2], cap, skill_up;
    const uint8_t *allowed;
    PlainWalk plain;
    double *out;
    int32_t status;
    int32_t host, gate, combo;
    double duration;
    const double *rider_q;
} LensLeaf;

static int prepare_leaf(LensLeaf *leaf) {
    int32_t fi[MAX_TERMS * FI] = {0}, ai[MAX_TERMS * AI] = {0};
    int32_t order[2 * MAX_TERMS], costume[MAX_TERMS];
    double fd[MAX_TERMS * 2], ad[MAX_TERMS * AD];
    int32_t rh[MAX_TERMS] = {0}, hi[HI] = {leaf->host};
    double rq[MAX_TERMS], hd[2*SLOTS] = {0};
    int nf = 0, na = 0, no = 0, nc = 0;
    if (leaf->nterms > MAX_TERMS || leaf->notes <= 0 || leaf->variants <= 0) return 1;
    int nh = leaf->host >= 0;
    if (leaf->host >= SLOTS) return 1;
    for (int c = 0; nh && c < SLOTS; c++) {
        double cue = leaf->cues[c];
        int combo = lower_bound(leaf->times, leaf->notes, cue);
        hi[1+c] = leaf->gate == 1 || (leaf->gate == 2 && combo >= leaf->combo)
                               || (leaf->gate == 3 && combo <= leaf->combo);
        hd[2*c] = cue;
        hd[2*c+1] = cue + leaf->duration;
    }
    for (int j = 0; j < leaf->nterms; j++) {
        LensTerm row;
        memcpy(&row, leaf->terms + j * sizeof(row), sizeof(row));
        const int32_t *r = row.i;
        const double *v = row.d;
        int kind = r[0], k;
        if (kind == 2) {
            if (!r[9] || r[3] < 0 || r[3] >= SLOTS || !(v[7] > 0.0)) return 1;
            k = na++;
            int32_t *a = ai + k * AI;
            memcpy(a, r + 1, 5 * sizeof(*a));
            a[5] = r[3]; a[6] = r[7]; a[7] = r[8];
            if (nh && leaf->rider_q[j] > 0) {
                a[8] = k; a[9] = 1; rq[k] = leaf->rider_q[j];
            }
            double *d = ad + k * AD;
            d[0] = v[1]; d[1] = v[7]; d[2] = v[3]; d[3] = v[8]; d[7] = v[6];
            d[4] = v[0]; d[5] = v[4]; d[6] = v[5];
        } else if (kind == 3) {
            /* `song._combo_split`: a SPECIAL whose override is combo-gated is two fixed terms
             * of one member, the override's live in the slots whose cue the chart's combo has
             * reached and the base's in the rest, in that order and only when not empty */
            if (r[6] < 0 || r[6] >= SLOTS) return 1;
            int reached[SLOTS], nhit = 0;
            for (int c = 0; c < SLOTS; c++) {
                int32_t combo = lower_bound(leaf->times, leaf->notes, leaf->cues[c]);
                reached[c] = !r[7] || (r[7] == 2 ? combo <= r[8] : combo >= r[8]);
                nhit += reached[c];
            }
            for (int part = 0; part < 2; part++) {
                if (part == 0 ? nhit == 0 : nhit == SLOTS) continue;
                if (nf + na >= MAX_TERMS) return 1;
                k = nf++;
                int32_t *f = fi + k * FI;
                memcpy(f, r + 1, 5 * sizeof(*f));
                f[5] = 2;
                f[6] = r[6];
                for (int c = 0; c < SLOTS; c++) {
                    int live = part == 0 ? reached[c] : !reached[c];
                    f[7 + 2*c] = live ? lower_bound(leaf->times, leaf->notes, leaf->cues[c]) : 0;
                    f[8 + 2*c] = live ? lower_bound(leaf->times, leaf->notes, leaf->cues[c] + v[3]) : 0;
                }
                fd[2*k] = !r[7] ? v[0] : part == 0 ? v[4] : v[5];
                fd[2*k+1] = v[1];
                if (r[9]) {
                    order[2*no] = 0;
                    order[2*no+1] = k;
                    no++;
                } else costume[nc++] = k;
            }
            continue;
        } else {
            if (kind < 0 || kind > 3) return 1;
            k = nf++;
            int32_t *f = fi + k * FI;
            memcpy(f, r + 1, 5 * sizeof(*f));
            f[5] = kind;
            f[6] = r[6];
            fd[2*k] = v[0]; fd[2*k+1] = v[1];
        }
        if (r[9]) {
            order[2*no] = kind == 2;
            order[2*no+1] = k;
            no++;
        } else costume[nc++] = k;
    }
    double yellow = fmin(leaf->cap, leaf->yellow[0] + leaf->yellow[1]);
    hd_cdvar_lens(leaf->notes, leaf->times, leaf->prefix, leaf->times[leaf->notes-1],
        leaf->before_yellow * (1.0 + yellow), 0.5, leaf->rates, leaf->nrates, leaf->skill_up,
        nf, fi, fd, na, ai, ad, rh, rq, nh, hi, hd, no, order, nc, costume,
        leaf->variants, leaf->cooldowns, leaf->out, leaf->allowed, &leaf->plain);
    for (int v = 0; v < leaf->variants; v++) if (!isfinite(leaf->out[v])) return 1;
    return 0;
}

void hb_lens_leaves(LensLeaf *leaves, int32_t count) {
    for (int32_t i = 0; i < count; i++) leaves[i].status = prepare_leaf(&leaves[i]);
}

/* Close the grouping-green bucket on each card. Preserve the running sum
 * across members separately from the five sums used by per-member power-up. */
double hb_lens_board_power(const double rows[5*3*3], const double groups[5], double cap, double shares[5]) {
    double total = 0.0;
    for (int m = 0; m < SLOTS; m++) {
        double share = 0.0;
        for (int s = 0; s < 3; s++) {
            const double *r = rows + (m * 3 + s) * 3;
            double rate = ceil(r[1] * r[2]);
            double flat = r[0] + fmin(groups[m], cap);
            total += flat; total += rate;
            share += flat; share += rate;
        }
        shares[m] = share;
    }
    return total;
}

/* One stat addend of a board. `scope`: 0 every card, 1 the board's own character, 2 every card
 * while that character leads, 3 the cards of one of `groups`. `stat` 3 is the grouping-green sum. */
typedef struct { double value; uint64_t groups; int32_t scope, stat; } BoardAddend;

/* A board's stat effects (`BoardDigest`): the flat ones summed per scope 0-2, those of a group and
 * then the rates one by one, in the board's order. */
typedef struct { double flat[3][4]; const BoardAddend *addends; int32_t grouped, count; } BoardAddends;

/* The boards a base has, summed for one card with nobody leading (`BoardBase.terms`). */
typedef struct { double value; int32_t place, stat; } BaseRate;
typedef struct { double flat[4]; const BaseRate *rates; int64_t count; } BaseCard;

/* A board the model does not share with its base: its place among the boards, the members it is
 * the own board of (a bit each), whether its character leads, and the base's board it replaces
 * (NULL: none). */
typedef struct { int64_t place, own, leads; const BoardAddends *before, *now; } BoardChange;

static int addend_reaches(const BoardAddend *a, int own, int leads, uint64_t groups) {
    return a->scope == 0 || (a->scope == 1 && own) || (a->scope == 2 && leads)
        || (a->scope == 3 && (a->groups & groups));
}

static void add_flat(double flat[4], const BoardAddends *b, int own, int leads, uint64_t groups, double sign) {
    for (int s = 0; s < 4; s++) {
        flat[s] += sign * b->flat[0][s];
        if (own) flat[s] += sign * b->flat[1][s];
        if (leads) flat[s] += sign * b->flat[2][s];
    }
    for (int i = 0; i < b->grouped; i++)
        if (b->addends[i].groups & groups) flat[b->addends[i].stat] += sign * b->addends[i].value;
}

/* `BoardModel._terms_over_base` for the five members, closed into the board's Overall Power
 * (`hb_lens_board_power`). The flat values are whole numbers, so correcting the base's sums is
 * exact; the rates are not, so they are added one by one in the order of the boards: `changes`
 * comes sorted by place. */
double hb_lens_board_sums(const BaseCard *const base[5], const double stats[5*3], const uint64_t groups[5],
                          const BoardChange *changes, int32_t count, double cap, double shares[5]) {
    double rows[5*3*3], grouping[5];
    for (int m = 0; m < SLOTS; m++) {
        double flat[4], rate[3] = {0.0, 0.0, 0.0};
        memcpy(flat, base[m]->flat, sizeof flat);
        const BaseRate *r = base[m]->rates, *end = r + base[m]->count;
        for (int c = 0; c < count; c++) {
            const BoardChange *k = changes + c;
            int own = (int)(k->own >> m) & 1, leads = (int)k->leads;
            for (; r < end && r->place < k->place; r++) rate[r->stat] += r->value;
            while (r < end && r->place == k->place) r++;
            if (k->before != NULL) add_flat(flat, k->before, own, 0, groups[m], -1.0);
            add_flat(flat, k->now, own, leads, groups[m], 1.0);
            for (int i = k->now->grouped; i < k->now->count; i++) {
                const BoardAddend *a = k->now->addends + i;
                if (addend_reaches(a, own, leads, groups[m])) rate[a->stat] += a->value;
            }
        }
        for (; r < end; r++) rate[r->stat] += r->value;
        for (int s = 0; s < 3; s++) {
            double *row = rows + (m * 3 + s) * 3;
            row[0] = flat[s]; row[1] = rate[s]; row[2] = stats[m * 3 + s];
        }
        grouping[m] = flat[3];
    }
    return hb_lens_board_power(rows, grouping, cap, shares);
}

/* For each slot permutation, the first 'places' qualifying members at the tied cut. */
void hb_lens_recipients(const uint8_t orders[120*5], int group, int places, uint8_t out[120]) {
    for (int p = 0; p < 120; p++) {
        int left = places, mask = 0;
        for (int slot = 0; slot < SLOTS && left > 0; slot++) {
            int bit = 1 << orders[p*SLOTS + slot];
            if (group & bit) { mask |= bit; left--; }
        }
        out[p] = (uint8_t)mask;
    }
}
