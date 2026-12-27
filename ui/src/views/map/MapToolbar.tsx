import { Button, Checkbox, ContentSwitcher, Search, Select, SelectItem, Switch } from '@carbon/react';
import { ZoomIn, ZoomOut } from '@carbon/icons-react';
import type { RefObject } from 'react';

import { ResponsiveFilters } from '../../components/data/ResponsiveFilters';
import { filtersSet, type MapChoices } from './mapModel';
import type { MapCanvasHandle } from './MapCanvas';

export interface MapToolbarProps {
  choices: MapChoices;
  namespaces: readonly string[];
  onChange: (change: Partial<MapChoices>) => void;
  text: string;
  onText: (text: string) => void;
  /** Enter in the search: opens the first part found. */
  onFind: () => void;
  /** Null on small screens, where the list has nothing to zoom. */
  canvas: RefObject<MapCanvasHandle | null> | null;
}

const VIEWS = ['node', 'app'] as const;

export function MapToolbar({ choices, namespaces, onChange, text, onText, onFind, canvas }: MapToolbarProps) {
  return (
    <div className="kp-map__toolbar">
      <ContentSwitcher
        size="md"
        className="kp-map__switch"
        aria-label="Arrange"
        selectedIndex={VIEWS.indexOf(choices.by)}
        onChange={({ index }) => onChange({ by: VIEWS[index ?? 0] ?? 'node' })}
      >
        <Switch name="node" text="By node" />
        <Switch name="app" text="By app" />
      </ContentSwitcher>
      <ResponsiveFilters label="Map filters" active={filtersSet(choices)} className="kp-map__filters">
        <Select id="map-namespace" size="md" labelText="Namespace" hideLabel value={choices.namespace} onChange={(event) => onChange({ namespace: event.target.value })}>
          <SelectItem value="" text="All namespaces" />
          {/* An address can name one that the map no longer has. */}
          {[...new Set([...(choices.namespace ? [choices.namespace] : []), ...namespaces])].map((namespace) => (
            <SelectItem key={namespace} value={namespace} text={namespace} />
          ))}
        </Select>
        <Checkbox id="map-system" labelText="System parts" checked={choices.system} onChange={(_, { checked }) => onChange({ system: checked })} />
        <Checkbox id="map-problems" labelText="Only problems" checked={choices.problems} onChange={(_, { checked }) => onChange({ problems: checked })} />
        {canvas ? <Checkbox id="map-connections" labelText="All connections" checked={choices.connections} onChange={(_, { checked }) => onChange({ connections: checked })} /> : null}
      </ResponsiveFilters>
      <div className="kp-map__find">
        <Search
          size="md"
          className="kp-map__search"
          labelText="Find an app, service or node"
          placeholder="Find an app, service or node"
          value={text}
          onChange={(event) => onText(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') onFind();
          }}
        />
        {canvas ? (
          <div className="kp-map__zoom" role="group" aria-label="Zoom">
            <Button kind="ghost" size="md" hasIconOnly renderIcon={ZoomOut} iconDescription="Zoom out" onClick={() => canvas.current?.zoomOut()} />
            <Button kind="ghost" size="md" onClick={() => canvas.current?.fit()}>
              Fit
            </Button>
            <Button kind="ghost" size="md" hasIconOnly renderIcon={ZoomIn} iconDescription="Zoom in" tooltipAlignment="end" onClick={() => canvas.current?.zoomIn()} />
          </div>
        ) : null}
      </div>
    </div>
  );
}
