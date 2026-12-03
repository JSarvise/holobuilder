#ifndef HB_SCORE_BATCH_H
#define HB_SCORE_BATCH_H
#include <stdint.h>

#define HB_SCORE_BATCH_ABI 1
/* In-process ABI. All pointers are borrowed for the synchronous call. Arrays
 * are immutable except for explicitly named outputs and the three scratch
 * arrays, each private to the call and holding capacity elements. Counts and
 * indices are int32. A nonzero function return invalidates the entire output.
 * A nonzero candidate status declines that whole candidate for exact fallback.
 * No dependency between candidates: score Expected first when Max must use
 * its winning order. All indices refer to the caller's own ordered arrays. */
typedef struct {
    int32_t nt; const int32_t *ti; const double *td, *rq;
    int32_t nh; const int32_t *hi; const double *hd;
    int32_t notes; const double *times, *weights, *cues;
    double seconds, constant; const double *rates; int32_t nrates; double skill_up;
    const uint8_t *allowed;
    const uint8_t *fever; double fever_scale, fever_coef;
} HbChartJob;
/* Chart arrays match notewalk._packed_spec: ti[nt][11], td[nt][6],
 * rq[nt][nh], hi[nh][3], hd[nh], times/weights[notes], cues[5],
 * rates[nrates]. allowed is NULL or nonempty flags[120] in lexicographic
 * permutation order. fever is NULL or flags[notes]. */
typedef struct { double total; int32_t order[5], status; } HbChartResult;

/* Dense card IDs index shape and permil. Each socket holds -1 or one card.
 * Each node references edges into the socket list and a shape that covers
 * that node from that socket. Each (node,socket,shape) appears once. Offsets
 * has nodes+1 entries. Node and socket IDs are global across the bench and
 * team. Legal purchase and unlock rules are checked by the producer. */
typedef struct { int32_t socket, shape; } HbReach;
typedef struct {
    int32_t nodes, sockets, cards, edges;
    const int32_t *offsets, *shape, *permil;
    const HbReach *reach;
} HbLayout;
int hb_place(const HbLayout *, const int32_t *occupants, double *node_multiplier);

/* Each span is a contiguous run of effects in physical board iteration
 * order. multiplier[node] is zero for an unbought node, otherwise its
 * physical multiplier. Each singer has one span, already scoped to the song.
 * Each ACTIVE row is an applied term in every outcome at the same index.
 * host_rates[nh] are resolved rider magnitudes in host order. Act.Prob uses
 * the multiplicative client model. team_rate includes non-member modifiers.
 * Use a freshly resolved outcome when a gate, target mask or magnitude moves. */
typedef struct { int32_t start, count; } HbSpan;
typedef struct { int32_t node; double value; } HbEffect;
typedef struct {
    int32_t term; HbSpan cd, prob;
    double interval, manual_cd, base_probability, team_rate;
} HbActive;
/* A power override receives the song's resolved deck power in the selected
 * valuation, including per-card and cast ceilings. Its expression is
 * power * coefficient * music / perfect * (1 + yellow). When no override
 * is supplied, constant is already final unless singers is nonzero, in
 * which case it must be the pre-yellow constant. A non-NULL power uses
 * base_yellow when no singer spans are supplied. */
typedef struct { double power, coefficient, music, perfect, base_yellow; } HbPower;
typedef struct {
    const HbChartJob *outcomes; int32_t noutcomes;
    const double *multiplier; int32_t nodes;
    const HbEffect *effects; int32_t neffects;
    const HbSpan *singer; int32_t singers; double cap;
    const HbActive *active; int32_t nactive, all_fire;
    const double *host_rates;
    const HbPower *power;
} HbMove;
/* Resolve every support outcome and keep the highest score, breaking ties
 * by the earliest permutation. One result per move, in input order. */
int hb_fold_score_batch(const HbMove *, int32_t count, int32_t capacity,
                        double *base, uint64_t *extra, uint64_t *bits, HbChartResult *);
int hb_score_batch_abi(void);
#endif
