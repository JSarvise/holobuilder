#ifndef HB_SCORE_TRIAL_H
#define HB_SCORE_TRIAL_H
#include <stdint.h>
#include "board_power.h"
#include "score_batch.h"

/* Incremental exact scoring of one board program: a handle holds a scored state (the cards in
 * the Connect sockets and the nodes bought) and scores a trial of a few changes against it,
 * bit-identical to `hb_fold_score_batch` on the same move. A trial that leaves every node's
 * multiplier as it is takes the state's result; one that moves only the score constant (stats,
 * yellow) replays the state's cached note factors; any other is walked in full. Each handle
 * owns its memory and holds no global state, so handles may run in parallel threads; one handle
 * is used by one thread at a time.
 *
 * The program is borrowed for the handle's life. It is the batch move of a board program
 * (`board_score_input.BoardProgram.move`) with what that move derives from the node
 * multipliers left as recipes:
 *   - move: outcomes, effects, singer spans, cap, ACTIVE rows (their team_rate WITHOUT the
 *     leader's rate), all_fire, host_rates and power (coefficient, music, perfect, base_yellow;
 *     its power field is not read). Its multiplier is not read; nodes counts the template's
 *     nodes plus one when passive.
 *   - ops, basis: the song's power (`hb_board_power`).
 *   - leader: the leader's unconditional activation-rate effects, folded and added to every
 *     ACTIVE row's team_rate. skill: the skill-effect-up effects, nskill0 then nskill1, each
 *     folded and the two folds added: every outcome's skill_up.
 *   - uncertain: nodes the batch cannot score (a bought one declines the trial).
 *   - passive: the last node (index nodes - 1) is the passive activation rate's, always at 1.
 *   - layout: the Connect reach of the template's nodes (its node count is the template's).
 * A node not bought has multiplier zero, a bought one its Connect multiplier (`hb_place`). */
typedef struct {
    HbMove move;
    const HbStatOp *ops; int32_t nops;
    const HbPowerBasis *basis;
    const HbEffect *leader; int32_t nleader;
    const HbEffect *skill; int32_t nskill0, nskill1;
    const int32_t *uncertain; int32_t nuncertain;
    int32_t passive;
    const HbLayout *layout;
} HbTrialProgram;

typedef struct HbTrial HbTrial;

/* A handle on the state `occupants[layout->sockets]` (a card or -1 each), `bought[nodes]`
 * (NULL: every node), scored into *out as the batch scores it. NULL with *error set (-1 invalid
 * input, -2 no memory). */
HbTrial *hb_trial_open(const HbTrialProgram *, const int32_t *occupants, const uint8_t *bought,
                       HbChartResult *out, int32_t *error);

/* The state with `nsockets` socket changes (socket, card or -1) and `nnodes` node changes
 * (node, bought 0/1), applied in order. Returns 0 with the exact result in *out (a nonzero
 * out->status declines the trial, as in the batch); with `bound` nonzero it may instead return
 * 1: the trial's total is proven not above `floor` and is not computed. -1: invalid input (a
 * card in two sockets, an index out of range, more socket changes than sockets or more node
 * changes than nodes, repeated ones included). The state does not change. */
int hb_trial_try(HbTrial *, int32_t nsockets, const int32_t *socket, const int32_t *card,
                 int32_t nnodes, const int32_t *node, const uint8_t *bought,
                 int32_t bound, double floor, HbChartResult *out);

/* What the state with these changes is worth, for valuing a change rather than for accepting it.
 * Each note's value is rounded up, so the exact total is a staircase in the team's power and the
 * step one small node lands on says little of its worth: a change that moves only the score
 * constant gets the state's total in proportion to the constant, and no note is scored; any other
 * change gets its exact total. 0 with *total, 1 when the trial is declined, <0 as `hb_trial_try`.
 * It is no trial to keep. */
int hb_trial_measure(HbTrial *, int32_t nsockets, const int32_t *socket, const int32_t *card,
                     int32_t nnodes, const int32_t *node, const uint8_t *bought, double *total);

/* With `on`, a bounded trial that moves only the score constant, and not up, is answered as not
 * above the floor without the proof that no note's weight or factor is negative (which needs the
 * walk's factors, and a coupled rider or support has none cached): for a search whose answer is
 * scored again, never for a served number. With a `memo` (NULL: none), kept between the handles
 * of ONE program whatever their states, a bounded trial whose ACTIVE terms and skill_up some
 * earlier walk had is answered so too when that walk's total, in proportion to the constant, is
 * clearly below the floor. A memo is used by one thread at a time and outlives its handles. */
typedef struct HbTrialMemo HbTrialMemo;
HbTrialMemo *hb_trial_memo_new(void); /* NULL: no memory */
void hb_trial_memo_free(HbTrialMemo *);
void hb_trial_trust(HbTrial *, int32_t on, HbTrialMemo *memo);

/* The last trial becomes the state. 0, or -1 when the last call was not an exact trial: after a
 * bounded or an invalid one, after another keep, and after `hb_trial_deal`. */
int hb_trial_keep(HbTrial *);

/* The state's cards (`occupants[layout->sockets]`) and result. */
void hb_trial_state(const HbTrial *, int32_t *occupants, HbChartResult *out);

/* How the handle's trials were answered: [same multipliers, replayed, walked, bounded,
 * declined]. */
void hb_trial_counts(const HbTrial *, int64_t *counts);

void hb_trial_close(HbTrial *);

/* The exact Connect deal's search (`connect_exact.deal`) on a handle whose state is the leaf's
 * deal. Each pass tries, for every team socket in order and every card class strongest first,
 * one card of the class there: a card no socket holds, else one a socket off the team holds,
 * else one another socket holds; the card's holder gets the socket's card (or none). A trial
 * whose score is above the deal's is kept. The passes stop after one that keeps nothing.
 * A final deal supplies all open sockets in restore. It goes on to try individual donors,
 * bench swaps and three-socket cycles, then returns cards and empties singly, in pairs and
 * as a whole, keeping ties on returns. At a fixed point try chains through the reserve.
 * Improving the score restarts the search. Repeated, equivalent losses in a fixed state
 * count as bounded trials; a return can win on a tie and always gets its own trial.
 *   team[nteam]: the team's sockets in search order; is_team[sockets]: a team socket.
 *   kind_start[nkinds + 1], kind_cards: each class's cards, ascending; card_kind[cards].
 *   restore[nrestore], restore_card[nrestore]: sockets in order and the account's card there
 *   (-1: none, or not a card of the layout). */
typedef struct {
    int32_t nteam; const int32_t *team; const uint8_t *is_team;
    int32_t nkinds; const int32_t *kind_start, *kind_cards, *card_kind;
    int32_t passes;
    int32_t nrestore; const int32_t *restore, *restore_card;
} HbDeal;
/* scored: the deals scored (the leaf's included); restored: accepted return trials;
 * start, value: the leaf's deal's score and the answer's. */
typedef struct { int32_t scored, restored; double start, value; } HbDealResult;
/* 0: the handle's state is the answer (`hb_trial_state`); 1: the leaf's deal is declined (no
 * answer, the state is the leaf's deal); -1 invalid input; -2 no memory. No trial waits for
 * `hb_trial_keep` afterwards. */
int hb_trial_deal(HbTrial *, const HbDeal *, HbDealResult *);

/* `n` moves tried on the state in order, move i the socket changes socket[start[i]..start[i+1])
 * to card[...] (start[n + 1], start[0] = 0). first -1: every move scored exactly, totals[i] its
 * total (NaN: declined). first 0: the moves until one scores above `floor`, first 1: at least
 * `floor`; that move becomes the state and its index is returned. -1: no move did (or first -1);
 * -2: invalid input, a card in two sockets included. *tried: the moves scored. No trial waits for
 * `hb_trial_keep` afterwards. */
int hb_trial_many(HbTrial *, int32_t n, const int32_t *start, const int32_t *socket, const int32_t *card,
                  int32_t first, double floor, double *totals, int32_t *tried);

/* One plan on several charts (`pool_climb.PoolExact`), its nodes and sockets those of `layout`.
 *   first[charts + 1]: chart c's handles are first[c] to first[c + 1] of a plan's (several: the
 *   parts of a program whose answer is the best of theirs); share[charts]: its weight.
 *   at[charts]: the chart's index of each node, -1 for one that is no term of it (NULL: the
 *   layout's own).
 *   The song bonus's terms: term t pays slope[t] per permil of what its nodes give, up to cap[t],
 *   and amount_node/amount[amount_at[t]..amount_at[t + 1]) are the nodes and what each gives
 *   without its card. of_term/of_amount[of_at[n]..of_at[n + 1]): the same by node. */
typedef struct {
    const HbLayout *layout;
    int32_t charts; const int32_t *first; const double *share; const int32_t *const *at;
    int32_t terms; const double *slope, *cap;
    const int32_t *amount_at, *amount_node; const double *amount;
    const int32_t *of_at, *of_term; const double *of_amount;
} HbPool;
/* A plan: its handles, chart by chart, its cards and nodes, and what `hb_pool_state` says of them:
 * each node's Connect multiplier, each term's supply and the bonus of all of them. */
typedef struct {
    HbTrial *const *handles;
    const int32_t *occupants; const uint8_t *bought;
    double *multiplier, *supply, bonus;
} HbPoolPlan;
/* 0, or -1: an invalid placement or layout; -2: no memory. */
int hb_pool_state(const HbPool *, HbPoolPlan *);
/* `hb_trial_measure` of one change on every chart, each by its share, in their order, plus the
 * song bonus the plan has after it. 0 with *total, 1 when a chart declines it, <0 as there. */
int hb_pool_measure(const HbPool *, const HbPoolPlan *, int32_t nsockets, const int32_t *socket,
                    const int32_t *card, int32_t nnodes, const int32_t *node, const uint8_t *bought,
                    double *total);
#endif
