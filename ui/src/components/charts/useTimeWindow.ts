import { useState } from 'react';

import { DEFAULT_TIME_WINDOW, type TimeWindow } from '../../lib/timeWindow';

/** Window state for a page: every chart on the page shares it. */
export function useTimeWindow(initial: TimeWindow = DEFAULT_TIME_WINDOW) {
  return useState<TimeWindow>(initial);
}
