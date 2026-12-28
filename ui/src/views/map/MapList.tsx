import { Accordion, AccordionItem } from '@carbon/react';
import type { MouseEvent, ReactNode } from 'react';

import { StateLabel } from '../../components/status/StateLabel';
import { count } from '../../lib/format';
import { Blocks, BoxHead, GuardCard, NeedCard, SettingCard, WayCard } from './MapParts';
import type { Box, MapIndex, PartId, Picture } from './mapModel';
import { needOf } from './needOf';
import { needWords, needyPods, nodeLabel } from './mapWords';
import { PartTabIndex } from './partContext';

function Row({ title, note, children }: { title: string; note?: ReactNode; children: ReactNode }) {
  return (
    <AccordionItem
      title={
        <span className="kp-map__row">
          <span>{title}</span>
          {note}
        </span>
      }
    >
      {children}
    </AccordionItem>
  );
}

function noteOf(box: Box): ReactNode {
  const label = box.node ? nodeLabel(box.node) : null;
  const needy = box.node ? needyPods(box.node.pods) : 0;
  if (label && label.state !== 'ok') return <StateLabel {...label} />;
  if (needy > 0) return <StateLabel state="investigate" label={needWords(needy, 'pod')} />;
  if (box.group && box.group.attention_nodes > 0) return <StateLabel state="investigate" label={needWords(box.group.attention_nodes)} />;
  if (label) return <StateLabel {...label} />;
  return null;
}

/**
 * The map below `md`: the same parts as a list, problems first, then one row per node or namespace,
 * and one for each part of the left lane.
 */
export function MapList({ picture, index, onPick }: { picture: Picture; index: MapIndex; onPick: (part: PartId, from: HTMLElement) => void }) {
  const { lane, boxes } = picture;
  const guards = lane.guards.filter((g) => g.attention === 'next_upgrade');
  const settings = lane.settings.filter((s) => s.attention !== null);
  const onClick = (event: MouseEvent<HTMLDivElement>) => {
    const part = event.target instanceof Element ? event.target.closest<HTMLElement>('[data-part]') : null;
    if (part) onPick(part.dataset.part as PartId, part);
  };
  return (
    <PartTabIndex.Provider value={0}>
      <div className="kp-map__list" role="group" aria-label="Cluster map" onClick={onClick}>
        {lane.needs.length > 0 ? (
          <section>
            <h2 className="kp-map__heading">Needs attention</h2>
            {lane.needs.map((id) => {
              const need = needOf(index, id);
              return need ? <NeedCard key={id} id={id} {...need} /> : null;
            })}
          </section>
        ) : null}
        {guards.length + settings.length > 0 ? (
          <section>
            <h2 className="kp-map__heading">Before the next upgrade</h2>
            {settings.map((s) => (
              <SettingCard key={`${s.object}#${s.field ?? ''}`} setting={s} />
            ))}
            {guards.map((g) => (
              <GuardCard key={g.key} guard={g} />
            ))}
          </section>
        ) : null}
        <section>
          <h2 className="kp-map__heading">{picture.by === 'node' ? 'Nodes' : 'Namespaces'}</h2>
          <Accordion size="lg">
            {boxes.map((box) => (
              <Row key={box.id} title={box.title} note={noteOf(box)}>
                {box.node || box.group ? <BoxHead box={box} /> : null}
                <Blocks box={box} />
              </Row>
            ))}
          </Accordion>
        </section>
        <section>
          <h2 className="kp-map__heading">What leads to the apps, and what guards them</h2>
          <Accordion size="lg">
            {lane.outside.length > 0 ? (
              <Row title="From outside" note={<span className="kp-map__second">{count(lane.outside.length, 'address', 'addresses')}</span>}>
                {lane.outside.map((w) => (
                  <WayCard key={w.key} way={w} />
                ))}
              </Row>
            ) : null}
            {lane.services.length > 0 ? (
              <Row title="Services" note={<span className="kp-map__second">{lane.services.length}</span>}>
                {lane.services.map((w) => (
                  <WayCard key={w.key} way={w} />
                ))}
              </Row>
            ) : null}
            {lane.guards.length > 0 ? (
              <Row title="Guards" note={<span className="kp-map__second">{lane.guards.length}</span>}>
                {lane.guards.map((g) => (
                  <GuardCard key={g.key} guard={g} />
                ))}
              </Row>
            ) : null}
            {lane.settings.length > 0 ? (
              <Row title="Settings that pick nodes" note={<span className="kp-map__second">{lane.settings.length}</span>}>
                {lane.settings.map((s) => (
                  <SettingCard key={`${s.object}#${s.field ?? ''}`} setting={s} />
                ))}
              </Row>
            ) : null}
          </Accordion>
        </section>
      </div>
    </PartTabIndex.Provider>
  );
}
