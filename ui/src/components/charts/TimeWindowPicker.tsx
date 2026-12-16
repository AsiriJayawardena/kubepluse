import { ContentSwitcher, Switch } from '@carbon/react';

import { TIME_WINDOWS, timeWindowById, type TimeWindow } from '../../lib/timeWindow';

export interface TimeWindowPickerProps {
  value: TimeWindow;
  onChange: (window: TimeWindow) => void;
}

/**
 * 15 m, 1 h, 6 h, 24 h, 7 d. A page keeps one picker and passes the choice to every chart on it,
 * so changing it refetches them all (the window is part of each chart's query key).
 */
export function TimeWindowPicker({ value, onChange }: TimeWindowPickerProps) {
  return (
    <div className="kp-window-picker" role="group" aria-label="Time window">
      <ContentSwitcher
        size="sm"
        selectedIndex={Math.max(0, TIME_WINDOWS.findIndex((w) => w.id === value.id))}
        onChange={({ name }) => onChange(timeWindowById(String(name)))}
      >
        {TIME_WINDOWS.map((w) => (
          <Switch key={w.id} name={w.id} text={w.label} title={w.description} aria-label={w.description} />
        ))}
      </ContentSwitcher>
    </div>
  );
}
