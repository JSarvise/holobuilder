#ifndef HB_BOARD_POWER_H
#define HB_BOARD_POWER_H
#include <stdint.h>
/* Board contributions in physical board order for a fixed team and cast.
 * kind 0 flat, 1 grouping-all flat, 2 rate, 3 cast flat, 4 cast rate.
 * member_mask addresses the five members, stat_mask the three catalogue stats.
 * In absolute valuation bases are the five non-board power-up subtotals;
 * fixed is their canonical sum and memory is the resolved memory bonus.
 * In modelled valuation fixed is the resolved effective stat sum. */
typedef struct { int32_t node, kind, member_mask, stat_mask; double value; } HbStatOp;
typedef struct {
    double stats[5][3], bases[5], fixed, memory, grouping_cap;
    int32_t absolute, permyriad;
} HbPowerBasis;
int hb_board_power(const HbStatOp *, int32_t count, const double *multiplier, int32_t nodes,
                   const HbPowerBasis *, double *song_power);
#endif
